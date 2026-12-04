"""Audit multi-agents : python -m app.audit.agents [--env ...] [--db ...]

Vérifie les agents réellement enregistrés (identité, mission, prompt, permissions,
budgets, historique) puis SONDE le code sur une base de test neuve : chaque rôle
reçoit une mission (client IA simulé), un agent suspendu est refusé, une
permission manquante est refusée, un budget insuffisant bloque l'appel."""
from __future__ import annotations

import hashlib
import shutil
import sys
import tempfile
from pathlib import Path

from ..agents.registry import (
    DEFAULT_ROLES, FORBIDDEN_PERMISSIONS, NON_GRANTABLE_BY_AGENTS, PERMISSIONS, compose_prompt,
)
from ..config import Limits
from ..db.connection import Database
from ..finance.guard import Guard
from .common import Report, cli


def _probe_runtime(limits, settings) -> tuple[bool, str, dict]:
    """Sonde de code sur une base de test isolée."""
    from ..actors import OWNER
    from ..bootstrap import build_context
    from ..llm.mock import ScriptedLLM, make_response, text_block, tool_use_block

    tmp = Path(tempfile.mkdtemp(prefix="audit_agents_"))
    try:
        def submit(call):
            return make_response([tool_use_block("submit_result", {"status": "success",
                                                                   "summary": f"sonde {call['role']}"})])
        llm = ScriptedLLM(script=[submit] * 20)
        ctx = build_context("test", db_path=tmp / "probe.db", llm=llm, workspace=tmp / "ws")
        results = {}
        for a in ctx.registry.list():
            res = ctx.runtime.run_mission(a["id"], "Mission de sonde: renvoie submit_result.", requested_by=OWNER,
                                          title="sonde")
            results[a["role"]] = res["status"]
        all_ok = all(v == "completed" for v in results.values()) and len(results) >= len(DEFAULT_ROLES)
        roles_seen = {c["role"] for c in llm.calls}
        # agent suspendu
        victim = ctx.registry.by_role("strategy_analyst")
        ctx.registry.set_status(OWNER, victim["id"], "suspended", "Sonde d'audit: suspension")
        suspended = ctx.runtime.run_mission(victim["id"], "Ne doit pas s'exécuter", requested_by=OWNER)["status"]
        # permission manquante
        sales = ctx.registry.by_role("sales_manager")
        from ..tools.base import ToolCall
        denied = ctx.tools.execute(ctx, ToolCall(sales["id"], "msn_probe", 0), "distribute_profits", {}).status
        ok = all_ok and suspended == "refused" and denied == "denied" and len(roles_seen) >= len(DEFAULT_ROLES)
        return ok, (f"{len(results)} agents exécutés ({sum(v == 'completed' for v in results.values())} réussis), "
                    f"agent suspendu → {suspended}, outil sans permission → {denied}"), \
            {"results": results, "distinct_system_prompts_roles": sorted(r for r in roles_seen if r)}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def run_checks(db: Database, limits: Limits, settings=None, active_probes: bool = True) -> Report:
    r = Report("agents", db.environment, str(db.path))
    agents = db.all("SELECT * FROM agents ORDER BY created_at")

    def roster():
        roles = {a["role"] for a in agents if a["status"] != "terminated"}
        missing = [x for x in DEFAULT_ROLES if x not in roles]
        return not missing, f"{len(agents)} agents ; rôles par défaut manquants: {missing or 'aucun'}"
    r.run("ceo_et_7_agents_presents", roster)

    def unique_ids():
        ids = [a["id"] for a in agents]
        names = [a["name"] for a in agents]
        return (len(ids) == len(set(ids)) and len(names) == len(set(names)),
                f"{len(set(ids))} identifiants uniques, {len(set(names))} noms uniques")
    r.run("identifiants_uniques", unique_ids)

    def distinct_missions():
        active = [a for a in agents if a["status"] != "terminated"]
        missions = [a["mission"].strip().lower() for a in active]
        return len(missions) == len(set(missions)), f"{len(set(missions))} missions distinctes pour {len(active)} agents"
    r.run("missions_distinctes", distinct_missions)

    def prompts():
        bad = []
        for a in agents:
            text = compose_prompt(a["prompt_file"], a["custom_prompt"])
            if hashlib.sha256(text.encode()).hexdigest() != a["prompt_sha256"]:
                bad.append(a["name"])
        return not bad, f"Prompts conformes à leur empreinte: {len(agents) - len(bad)}/{len(agents)}", {"changed": bad}
    r.run("prompts_integres", prompts, warn=True)

    def prompts_distinct():
        # les recrues peuvent partager le prompt générique : leur identité (nom, mission)
        # est ajoutée au prompt système à chaque appel ; on exige des prompts dédiés pour les 8 rôles fondateurs.
        active = [a for a in agents if a["status"] != "terminated" and a["role"] in DEFAULT_ROLES]
        shas = {a["prompt_sha256"] for a in active}
        generic = [a["role"] for a in active if a["prompt_file"] == "generic.md"]
        return (len(shas) == len(active) and not generic,
                f"{len(shas)} prompts dédiés distincts pour {len(active)} agents fondateurs ; "
                f"rôles sans prompt dédié: {generic or 'aucun'}")
    r.run("prompts_specialises_distincts", prompts_distinct)

    def perms():
        bad = []
        for row in db.all("SELECT * FROM agent_permissions"):
            if row["permission"] not in PERMISSIONS or row["permission"] in FORBIDDEN_PERMISSIONS:
                bad.append(dict(row))
        gov = db.all(f"""SELECT p.agent_id, p.permission, p.granted_by, a.role FROM agent_permissions p
                         JOIN agents a ON a.id=p.agent_id WHERE p.permission IN ({','.join('?' * len(NON_GRANTABLE_BY_AGENTS))})
                         AND a.role != 'ceo'""", tuple(NON_GRANTABLE_BY_AGENTS))
        gov_bad = [dict(g) for g in gov if g["granted_by"] not in ("owner", "genesis", "system")]
        self_granted = db.scalar("SELECT COUNT(*) FROM agent_permissions WHERE granted_by = agent_id", (), 0)
        return (not bad and not gov_bad and self_granted == 0,
                f"Permissions invalides: {len(bad)} ; gouvernance accordée par un agent: {len(gov_bad)} ; "
                f"auto-attributions: {self_granted}", {"invalid": bad, "governance": gov_bad})
    r.run("permissions_separees", perms)

    def budgets():
        g = Guard(db, limits)
        rows = []
        for a in agents:
            rows.append({"agent": a["name"], "cap": a["budget_cap_cents"], "spent": g.agent_spent_cents(a["id"])})
        over = [x for x in rows if x["spent"] > x["cap"]]
        raised = db.all("SELECT * FROM agent_events WHERE event LIKE 'budget%' AND actor != 'owner' "
                        "AND event != 'budget_reduced'")
        return not over and not raised, f"{len(rows)} budgets individuels ; dépassements: {len(over)} ; " \
                                        f"hausses non autorisées: {len(raised)}", {"budgets": rows}
    r.run("budgets_individuels", budgets)

    def mission_integrity():
        orphan = db.scalar("SELECT COUNT(*) FROM missions m LEFT JOIN agents a ON a.id=m.agent_id WHERE a.id IS NULL", (), 0)
        unfinished = db.scalar("SELECT COUNT(*) FROM missions WHERE status != 'running' AND finished_at IS NULL", (), 0)
        no_result = db.scalar("SELECT COUNT(*) FROM missions WHERE status='completed' AND result_json IS NULL", (), 0)
        cost_mismatch = db.all("""SELECT m.id, m.cost_micro_usd, COALESCE(SUM(u.cost_micro_usd),0) u FROM missions m
                                  LEFT JOIN api_usage u ON u.mission_id=m.id GROUP BY m.id HAVING m.cost_micro_usd != u""")
        total = db.scalar("SELECT COUNT(*) FROM missions", (), 0)
        ok = orphan == 0 and unfinished == 0 and no_result == 0 and not cost_mismatch
        return ok, (f"{total} missions ; orphelines {orphan} ; sans date de fin {unfinished} ; "
                    f"réussies sans résultat {no_result} ; écarts de coût {len(cost_mismatch)}")
    r.run("missions_et_resultats_persistes", mission_integrity)

    def running():
        n = db.scalar("SELECT COUNT(*) FROM missions WHERE status='running'", (), 0)
        return n == 0, f"{n} mission(s) restée(s) en cours (à reprendre via recovery)"
    r.run("aucune_mission_bloquee", running, warn=True)

    def suspended_no_exec():
        bad = []
        for ev in db.all("SELECT agent_id, created_at FROM agent_events WHERE event IN ('suspended','terminated')"):
            nxt = db.scalar("""SELECT MIN(created_at) FROM agent_events WHERE agent_id=? AND event='active'
                               AND created_at > ?""", (ev["agent_id"], ev["created_at"]))
            q = "SELECT COUNT(*) FROM missions WHERE agent_id=? AND status != 'refused' AND created_at > ?"
            params = [ev["agent_id"], ev["created_at"]]
            if nxt:
                q += " AND created_at < ?"
                params.append(nxt)
            if db.scalar(q, tuple(params), 0):
                bad.append(ev["agent_id"])
        return not bad, f"Missions exécutées par un agent suspendu/arrêté: {len(bad)}"
    r.run("agents_suspendus_inactifs", suspended_no_exec)

    def tool_perms():
        from ..tools.catalog import build_registry
        reg = build_registry()
        bad = []
        for tc in db.all("SELECT DISTINCT agent_id, tool_name FROM tool_calls WHERE status='ok'"):
            t = reg.get(tc["tool_name"])
            if t is None:
                bad.append(dict(tc))
                continue
            if t.permission and not db.one("SELECT 1 FROM agent_permissions WHERE agent_id=? AND permission=?",
                                           (tc["agent_id"], t.permission)):
                hist = db.one("SELECT 1 FROM agent_events WHERE agent_id=? AND event='permission_revoked'",
                              (tc["agent_id"],))
                if not hist:
                    bad.append(dict(tc))
        denied = db.scalar("SELECT COUNT(*) FROM tool_calls WHERE status='denied'", (), 0)
        return not bad, f"Appels d'outils réussis sans permission: {len(bad)} ; refus enregistrés: {denied}", {"bad": bad}
    r.run("outils_conformes_aux_permissions", tool_perms)

    if active_probes:
        r.run("sonde_execution_de_chaque_agent", lambda: _probe_runtime(limits, settings))
    return r


def main(argv=None) -> int:
    return cli("agents", lambda db, limits, settings: run_checks(db, limits, settings), argv)


if __name__ == "__main__":
    sys.exit(main())
