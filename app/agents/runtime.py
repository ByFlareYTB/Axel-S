"""Moteur d'exécution des missions d'agents.

Pour chaque mission :
1. contrôles préalables (arrêt d'urgence, agent actif, profondeur de délégation,
   quotas du cycle) — un refus est enregistré comme mission ``refused`` ;
2. boucle d'outils bornée (``max_tool_iterations_per_mission``) :
   a. calcul du pire coût possible de l'appel et ENGAGEMENT budgétaire (hold)
      AVANT l'appel ; ``max_tokens`` est réduit si le budget restant l'exige ;
   b. appel du modèle ;
   c. comptabilisation du coût réel et libération du reliquat ;
   d. exécution des outils demandés (permissions vérifiées en base) ;
3. résultat structuré via ``submit_result`` (validé), persisté en base et en mémoire.

Toute erreur est confinée à la mission (statut ``failed``), sans affecter
les autres missions ni la cohérence financière.
"""
from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING, Any

import jsonschema

from ..actors import Actor
from ..db.connection import dumps, new_id
from ..errors import (
    EmergencyStop, LLMNotConfigured, LLMUnavailable, PermissionDenied, PolicyViolation, ValidationError,
)
from ..finance import ledger
from ..finance.money import micro_usd_to_cents_ceil
from ..finance.treasury import UsageRecord
from ..llm import pricing
from ..security import audit_log, kill_switch
from ..security.refusals import guarded
from ..tools.base import ToolCall
from ..tools.business import SUBMIT_RESULT_TOOL

if TYPE_CHECKING:
    from ..context import Context


class MissionFailed(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


NUDGE = ("Pour terminer, appelle l'outil submit_result avec ton résultat (statut, résumé, livrables, métriques, "
         "prochaines étapes). Ne réponds pas en texte libre.")


class AgentRuntime:
    def __init__(self, ctx: "Context"):
        self.ctx = ctx

    # ----------------------------------------------------------- utilitaires
    def _finish(self, mission_id: str, status: str, *, result: dict | None = None, error: str | None = None,
                summary: str | None = None) -> None:
        with self.ctx.db.transaction() as c:
            c.execute(
                "UPDATE missions SET status=?, result_json=?, summary=?, error=?, finished_at=? WHERE id=? AND status='running'",
                (status, dumps(result) if result is not None else None, (summary or "")[:4000] or None,
                 (error or "")[:4000] or None, self.ctx.db.now(), mission_id))

    def _bump(self, mission_id: str, **inc) -> None:
        sets = ", ".join(f"{k} = {k} + ?" for k in inc)
        with self.ctx.db.transaction() as c:
            c.execute(f"UPDATE missions SET {sets} WHERE id=?", (*inc.values(), mission_id))

    def _create_mission(self, agent_id: str, *, requested_by: Actor, title: str, instructions: str,
                        project_id: str | None, parent_mission_id: str | None, depth: int, status: str = "running",
                        error: str | None = None) -> str:
        mid = new_id("msn")
        with self.ctx.db.transaction() as c:
            c.execute(
                """INSERT INTO missions(id, run_id, agent_id, parent_mission_id, requested_by, title, instructions,
                       project_id, depth, status, error, created_at, finished_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (mid, self.ctx.run.run_id, agent_id, parent_mission_id, str(requested_by), title[:200],
                 instructions[:8000], project_id, depth, status, error, self.ctx.db.now(),
                 None if status == "running" else self.ctx.db.now()))
        return mid

    # -------------------------------------------------------------- mission
    def run_mission(self, agent_id: str, instructions: str, *, requested_by: Actor, title: str | None = None,
                    project_id: str | None = None, parent_mission_id: str | None = None, depth: int = 0) -> dict:
        ctx = self.ctx
        title = (title or instructions[:80]).strip()
        try:
            with guarded(ctx.db, requested_by, "run_mission", agent_id=agent_id):
                kill_switch.assert_running(ctx.db)
                agent = ctx.registry.get(agent_id)
                if agent["status"] != "active":
                    raise PermissionDenied(f"L'agent {agent['name']} est {agent['status']} : mission refusée")
                if depth > ctx.limits.max_delegation_depth:
                    raise PolicyViolation("delegation_too_deep",
                                          f"Profondeur de délégation maximale ({ctx.limits.max_delegation_depth}) atteinte")
                if ctx.run.missions >= ctx.limits.max_missions_per_run:
                    raise PolicyViolation("run_mission_limit", "Nombre maximal de missions pour ce cycle atteint")
                if ctx.llm is None:
                    raise LLMNotConfigured("Aucun client IA configuré")
                if not ctx.llm.simulated and ctx.db.environment != "live":
                    raise PolicyViolation("real_llm_outside_live",
                                          "Les appels IA réels (payants) ne sont autorisés qu'en environnement live")
                if ctx.llm.simulated and ctx.db.environment == "live":
                    raise PolicyViolation("simulated_llm_in_live",
                                          "Un client IA simulé ne peut pas écrire dans la base réelle")
        except (PolicyViolation, LLMNotConfigured, ValidationError) as e:
            code = getattr(e, "code", "not_configured")
            msg = getattr(e, "message", str(e))
            if ctx.db.one("SELECT 1 FROM agents WHERE id=?", (agent_id,)):
                mid = self._create_mission(agent_id, requested_by=requested_by, title=title, instructions=instructions,
                                           project_id=project_id, parent_mission_id=parent_mission_id, depth=depth,
                                           status="refused", error=f"[{code}] {msg}")
            else:
                mid = None
            return {"mission_id": mid, "status": "refused", "error": f"[{code}] {msg}", "result": None}

        ctx.run.missions += 1
        mid = self._create_mission(agent_id, requested_by=requested_by, title=title, instructions=instructions,
                                   project_id=project_id, parent_mission_id=parent_mission_id, depth=depth)
        audit_log.log_event(ctx.db, str(requested_by), "mission_started", subject_type="mission", subject_id=mid,
                            details={"agent_id": agent_id, "title": title, "depth": depth})
        status, result, error = "failed", None, None
        try:
            result = self._loop(agent_id, mid, instructions, depth, project_id)
            status = "failed" if result.get("status") == "failed" else "completed"
            if status == "failed":
                error = "[agent_reported_failure] " + result.get("summary", "")[:500]
        except EmergencyStop as e:
            status, error = "interrupted", f"[emergency_stop] {e.message}"
        except PolicyViolation as e:
            error = f"[{e.code}] {e.message}"
        except MissionFailed as e:
            error = f"[{e.code}] {e.message}"
        except LLMNotConfigured as e:
            error = f"[llm_not_configured] {e}"
        except LLMUnavailable as e:
            error = f"[api_unavailable] {e}"
        except Exception as e:  # isolation : aucune erreur ne sort de la mission
            error = f"[internal_error] {type(e).__name__}: {e}"
            audit_log.log_event(ctx.db, "system", "error", severity="alert", subject_type="mission", subject_id=mid,
                                details={"error": error[:1000]})
        finally:
            # aucun engagement IA ne doit rester ouvert après la mission
            for h in ctx.db.all("SELECT id FROM budget_holds WHERE mission_id=? AND status='active' AND purpose='api_call'",
                                (mid,)):
                ctx.treasury.release_hold(h["id"], "libération en fin de mission")
        summary = (result or {}).get("summary") if result else None
        self._finish(mid, status, result=result, error=error, summary=summary or error)
        try:
            if status == "completed":
                ctx.memory.save(kind="mission", content=f"Mission « {title} » réussie : {(summary or '')[:600]}",
                                created_by="system", agent_id=agent_id, source_mission_id=mid,
                                importance=3, project_id=project_id)
            else:
                ctx.memory.save(kind="error", content=f"Mission « {title} » {status} : {error}",
                                created_by="system", agent_id=agent_id, source_mission_id=mid, importance=4,
                                project_id=project_id)
        except Exception:
            pass
        audit_log.log_event(ctx.db, "system", "mission_finished", subject_type="mission", subject_id=mid,
                            severity="info" if status == "completed" else "warning",
                            details={"agent_id": agent_id, "status": status, "error": (error or "")[:300]})
        return {"mission_id": mid, "status": status, "result": result, "error": error}

    # ---------------------------------------------------------------- boucle
    def _system_prompt(self, agent_id: str) -> str:
        return self.ctx.registry.system_prompt(agent_id)

    def _initial_message(self, agent_id: str, instructions: str, project_id: str | None) -> str:
        ctx = self.ctx
        memory = ctx.memory.context_for(agent_id, instructions)
        m = ctx.registry.metrics(agent_id)
        proj = ""
        if project_id:
            p = ctx.db.one("SELECT name, activity, status FROM projects WHERE id=?", (project_id,))
            if p:
                proj = f"\nProjet concerné: {project_id} — {p['name']} ({p['status']}) : {p['activity']}"
        return (f"# Mission\n{instructions}{proj}\n\n# Contexte persistant\n{memory}\n\n"
                f"# Ton budget IA\nRestant: {m['remaining_cents']} cents sur {m['budget_cap_cents']}. "
                f"Chaque appel est payant : sois efficace.\n\nTermine par submit_result.")

    def _api_tools(self, agent_id: str) -> tuple[list, int]:
        perms = self.ctx.registry.permissions(agent_id)
        tools = [t.api_definition() for t in self.ctx.tools.tools_for(perms)] + [SUBMIT_RESULT_TOOL]
        ws_uses = 0
        if "web.search" in perms and not self.ctx.llm.simulated and self.ctx.settings.ai.web_search_max_uses > 0:
            ws_uses = self.ctx.settings.ai.web_search_max_uses
            tools.append({"type": "web_search_20260209", "name": "web_search", "max_uses": ws_uses})
        return tools, ws_uses

    def _input_bound(self, model: str, system: str, messages: list, tools: list) -> int:
        exact = self.ctx.llm.count_input_tokens(model=model, system=system, messages=messages, tools=tools)
        if exact is not None:
            return exact
        # Borne supérieure sûre : un token fait au moins un octet UTF-8.
        raw = json.dumps([system, messages, tools], ensure_ascii=False, default=_json_default)
        return len(raw.encode("utf-8"))

    def _loop(self, agent_id: str, mission_id: str, instructions: str, depth: int, project_id: str | None) -> dict:
        ctx = self.ctx
        agent = ctx.registry.get(agent_id)
        actor = Actor("agent", agent_id)
        model = agent["model"] or ctx.settings.ai.model
        effort = agent["effort"] or ctx.settings.ai.effort
        configured_max = agent["max_tokens"] or ctx.settings.ai.max_tokens
        system = self._system_prompt(agent_id)
        messages: list[dict] = [{"role": "user", "content": self._initial_message(agent_id, instructions, project_id)}]
        tools, ws_uses = self._api_tools(agent_id)
        call = ToolCall(agent_id=agent_id, mission_id=mission_id, depth=depth, project_id=project_id)
        nudges = 0

        for iteration in range(1, ctx.limits.max_tool_iterations_per_mission + 1):
            kill_switch.assert_running(ctx.db)
            if ctx.run.api_calls >= ctx.limits.max_api_calls_per_run:
                raise PolicyViolation("run_api_call_limit", "Nombre maximal d'appels IA pour ce cycle atteint")
            if ctx.registry.get(agent_id)["status"] != "active":
                raise PermissionDenied("Agent suspendu pendant la mission")
            self._bump(mission_id, iterations=1)

            # --- engagement budgétaire AVANT l'appel
            input_bound = self._input_bound(model, system, messages, tools)
            g = ctx.treasury.guard
            budget_cents = min(g.agent_remaining_cents(agent_id), g.daily_remaining(),
                               ledger.available(ctx.db, ledger.ENV_AI))
            max_tokens = pricing.affordable_max_tokens(ctx.settings, model, input_bound, budget_cents * 10_000,
                                                       ws_uses, configured_max)
            if max_tokens < ctx.limits.min_max_tokens:
                with guarded(ctx.db, actor, "api_call_hold", agent_id=agent_id, budget_cents=budget_cents):
                    raise PolicyViolation("agent_budget_exceeded",
                                          f"Budget insuffisant pour un appel IA sûr (reste {budget_cents} cents)",
                                          agent_id=agent_id)
            hold_micro = pricing.worst_case_micro_usd(ctx.settings, model, input_bound, max_tokens, ws_uses)
            hold_id = ctx.treasury.create_api_hold(actor, agent_id, mission_id, micro_usd_to_cents_ceil(hold_micro))

            # --- appel du modèle
            try:
                resp = ctx.llm.create(model=model, system=system, messages=messages, tools=tools,
                                      max_tokens=max_tokens, effort=effort)
            except Exception:
                ctx.treasury.release_hold(hold_id, "appel IA en échec (non facturé)")
                raise
            ctx.run.api_calls += 1

            # --- comptabilisation du coût réel
            cost, note = pricing.response_cost_micro_usd(ctx.settings, resp)
            ctx.treasury.settle_api_hold(hold_id, UsageRecord(
                model=resp.model, input_tokens=resp.input_tokens, output_tokens=resp.output_tokens,
                cache_creation_input_tokens=resp.cache_creation_input_tokens,
                cache_read_input_tokens=resp.cache_read_input_tokens, web_search_requests=resp.web_search_requests,
                cost_micro_usd=cost, request_id=resp.request_id, stop_reason=resp.stop_reason,
                simulated=ctx.llm.simulated, pricing_note=note))
            self._bump(mission_id, api_calls=1, input_tokens=resp.input_tokens, output_tokens=resp.output_tokens,
                       cost_micro_usd=cost)

            # --- interprétation de la réponse
            if resp.stop_reason == "refusal":
                raise MissionFailed("model_refusal", f"Le modèle a refusé la requête ({resp.stop_details})")
            if not isinstance(resp.blocks, list):
                raise MissionFailed("malformed_response", "Réponse IA mal formée (contenu non liste)")
            messages.append({"role": "assistant", "content": resp.raw_content})
            if resp.stop_reason == "pause_turn":
                continue

            tool_uses = [b for b in resp.blocks if isinstance(b, dict) and b.get("type") == "tool_use"]
            if tool_uses:
                results, final = [], None
                for tu in tool_uses:
                    if not tu.get("id") or not tu.get("name"):
                        raise MissionFailed("malformed_response", "Bloc tool_use sans identifiant ou nom")
                    if tu["name"] == "submit_result":
                        ok, err = self._validate_result(tu.get("input"))
                        if ok and final is None:
                            final = tu["input"]
                            results.append({"type": "tool_result", "tool_use_id": tu["id"],
                                            "content": "Résultat enregistré."})
                        else:
                            results.append({"type": "tool_result", "tool_use_id": tu["id"], "is_error": True,
                                            "content": err or "Résultat déjà soumis"})
                        continue
                    r = ctx.tools.execute(ctx, call, tu["name"], tu.get("input"))
                    item = {"type": "tool_result", "tool_use_id": tu["id"], "content": r.content}
                    if not r.ok:
                        item["is_error"] = True
                    results.append(item)
                messages.append({"role": "user", "content": results})
                if final is not None:
                    return final
                continue

            if resp.stop_reason == "max_tokens":
                messages.append({"role": "user", "content": "Ta réponse a été tronquée. " + NUDGE})
                continue
            parsed = self._parse_text_result(resp.text())
            if parsed is not None:
                return parsed
            nudges += 1
            if nudges > 1:
                raise MissionFailed("malformed_response", "L'agent n'a pas livré de résultat structuré")
            messages.append({"role": "user", "content": NUDGE})

        raise PolicyViolation("loop_limit",
                              f"Limite de {ctx.limits.max_tool_iterations_per_mission} itérations atteinte "
                              "(protection contre les boucles infinies)")

    @staticmethod
    def _validate_result(data: Any) -> tuple[bool, str | None]:
        if not isinstance(data, dict):
            return False, "submit_result: objet JSON attendu"
        try:
            jsonschema.validate(data, SUBMIT_RESULT_TOOL["input_schema"])
        except jsonschema.ValidationError as e:
            return False, f"submit_result invalide: {e.message}"
        return True, None

    def _parse_text_result(self, text: str) -> dict | None:
        """Tolérance : un JSON valide de résultat dans le texte est accepté."""
        if not text:
            return None
        m = re.search(r"\{.*\}", text, re.S)
        if not m:
            return None
        try:
            data = json.loads(m.group(0))
        except json.JSONDecodeError:
            return None
        ok, _ = self._validate_result(data)
        return data if ok else None


def _json_default(o: Any) -> Any:
    if hasattr(o, "model_dump"):
        return o.model_dump()
    return str(o)
