"""Clients IA SIMULÉS (aucun crédit dépensé).

* ``ScriptedLLM`` : réponses prédéfinies (tests déterministes).
* ``DemoLLM`` : comportement heuristique par rôle, pour les démonstrations en
  environnement ``simulation``. Ses sorties sont marquées « [DÉMO SIMULÉE] ».

Les deux produisent des compteurs de tokens plausibles afin d'exercer la
chaîne complète de contrôle budgétaire et de comptabilisation.
"""
from __future__ import annotations

import json
import re
import secrets
from typing import Any, Callable

from ..errors import LLMUnavailable
from .base import LLMResponse


def _estimate_tokens(obj: Any) -> int:
    return max(1, len(json.dumps(obj, ensure_ascii=False, default=str)) // 4)


def text_block(text: str) -> dict:
    return {"type": "text", "text": text}


def tool_use_block(name: str, input: Any, id: str | None = None) -> dict:
    return {"type": "tool_use", "id": id or f"toolu_{secrets.token_hex(6)}", "name": name, "input": input}


def make_response(blocks: list[dict], stop_reason: str | None = None, model: str = "claude-opus-5-5",
                  input_tokens: int | None = None, output_tokens: int | None = None, **kw) -> LLMResponse:
    if stop_reason is None:
        stop_reason = "tool_use" if any(b.get("type") == "tool_use" for b in blocks) else "end_turn"
    return LLMResponse(
        blocks=blocks, raw_content=blocks, stop_reason=stop_reason, model=model,
        input_tokens=input_tokens if input_tokens is not None else 0,
        output_tokens=output_tokens if output_tokens is not None else _estimate_tokens(blocks),
        simulated=True, request_id=f"sim_{secrets.token_hex(6)}", **kw)


class ScriptedLLM:
    """Rejoue une liste de réponses (ou de fonctions ``f(call) -> LLMResponse``).

    Un élément peut aussi être une exception à lever (API indisponible, etc.).
    ``by_agent`` permet un script par rôle (clé = rôle trouvé dans le prompt système)."""

    simulated = True
    name = "scripted"

    def __init__(self, script: list | None = None, by_role: dict[str, list] | None = None):
        self.script = list(script or [])
        self.by_role = {k: list(v) for k, v in (by_role or {}).items()}
        self.calls: list[dict] = []

    def _role(self, system: str) -> str | None:
        m = re.search(r"^ROLE:\s*(\S+)", system, re.MULTILINE)
        return m.group(1) if m else None

    def create(self, *, model, system, messages, tools, max_tokens, effort) -> LLMResponse:
        call = {"model": model, "system": system, "messages": list(messages), "tools": tools,
                "max_tokens": max_tokens, "effort": effort, "role": self._role(system)}
        self.calls.append(call)
        queue = self.by_role.get(call["role"]) if call["role"] in self.by_role else self.script
        if not queue:
            raise LLMUnavailable("ScriptedLLM: script épuisé")
        item = queue.pop(0)
        if isinstance(item, BaseException):
            raise item
        if callable(item):
            item = item(call)
        if isinstance(item, LLMResponse):
            if not item.input_tokens:
                item.input_tokens = _estimate_tokens([system, messages, tools])
            return item
        raise TypeError("Élément de script invalide")

    def count_input_tokens(self, **kw) -> int | None:
        return None


class DemoLLM:
    """Comportement de démonstration déterministe, par rôle. AUCUN appel réseau."""

    simulated = True
    name = "demo"

    def __init__(self):
        self.calls = 0

    @staticmethod
    def _role(system: str) -> str:
        m = re.search(r"^ROLE:\s*(\S+)", system, re.MULTILINE)
        return m.group(1) if m else "specialist"

    @staticmethod
    def _tool_names(messages: list) -> list[str]:
        names = []
        for m in messages:
            if m["role"] == "assistant" and isinstance(m["content"], list):
                names += [b["name"] for b in m["content"] if isinstance(b, dict) and b.get("type") == "tool_use"]
        return names

    def create(self, *, model, system, messages, tools, max_tokens, effort) -> LLMResponse:
        self.calls += 1
        role = self._role(system)
        done = self._tool_names(messages)
        available = {t.get("name") for t in tools}
        tag = "[DÉMO SIMULÉE]"

        def finish(summary: str, metrics=None, deliverables=None):
            return make_response([text_block(f"{tag} Mission terminée."), tool_use_block("submit_result", {
                "status": "success", "summary": f"{tag} {summary}", "deliverables": deliverables or [],
                "metrics": metrics or [], "next_steps": ["Valider avec des données réelles (clé API requise)"]})],
                model=model, input_tokens=_estimate_tokens([system, messages]))

        if role == "ceo":
            if "get_holding_state" not in done and "get_holding_state" in available:
                return make_response([tool_use_block("get_holding_state", {})], model=model,
                                     input_tokens=_estimate_tokens([system, messages]))
            if "delegate_mission" not in done and "delegate_mission" in available:
                return make_response([tool_use_block("delegate_mission", {
                    "agent_role": "market_analyst",
                    "title": "Repérage d'opportunités",
                    "instructions": "Identifie une opportunité de micro-produit numérique lançable avec moins de 5 USD. "
                                    "Enregistre-la avec un score et des sources."})], model=model,
                    input_tokens=_estimate_tokens([system, messages]))
            if "record_decision" not in done and "record_decision" in available:
                return make_response([tool_use_block("record_decision", {
                    "decision_type": "cycle_plan", "summary": f"{tag} Poursuivre l'exploration avant tout investissement",
                    "justification": "Aucun revenu encaissé : priorité à la validation d'une opportunité à coût minimal."})],
                    model=model, input_tokens=_estimate_tokens([system, messages]))
            return finish("Cycle de direction exécuté : état lu, analyse déléguée, décision enregistrée.",
                          metrics=[{"name": "delegations", "value": 1, "unit": "missions"}])
        if role == "market_analyst":
            if "record_opportunity" not in done and "record_opportunity" in available:
                return make_response([tool_use_block("record_opportunity", {
                    "title": f"{tag} Modèles de factures pour micro-entrepreneurs",
                    "description": "Pack de modèles téléchargeables (exemple fictif de démonstration).",
                    "market": "Micro-entrepreneurs francophones", "target_customer": "Indépendants",
                    "score": 42, "estimated_revenue_cents": 0, "estimated_cost_cents": 300,
                    "sources": ["démonstration — aucune source réelle consultée"],
                    "evidence": ["Hypothèse non vérifiée (mode démo)"]})], model=model,
                    input_tokens=_estimate_tokens([system, messages]))
            return finish("Une opportunité hypothétique enregistrée (aucune recherche réelle en mode démo).",
                          metrics=[{"name": "opportunites", "value": 1, "unit": "fiches"}])
        return finish(f"Mission du rôle {role} simulée sans action.")

    def count_input_tokens(self, **kw) -> int | None:
        return None
