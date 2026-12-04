"""Données du tableau de bord : lectures SEULES, calculées depuis la base réelle.

Aucune fonction de ce module n'écrit en base. Chaque vue renvoie un dict
directement rendu par les gabarits Jinja2 (échappement automatique)."""
from __future__ import annotations

import json
from pathlib import Path

from ..audit import common as audit_common
from ..config import Limits
from ..db.connection import Database
from ..finance import ledger
from ..finance.guard import Guard
from ..finance.treasury import Treasury
from ..projects.service import ProjectService
from ..reinvestment.service import ReinvestmentService
from ..security import audit_log, kill_switch



def _rows(db: Database, sql: str, params: tuple = ()) -> list[dict]:
    return [dict(r) for r in db.all(sql, params)]


def _json(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _same_file(a: str | Path, b: str | Path) -> bool:
    try:
        return Path(a).resolve() == Path(b).resolve()
    except (OSError, TypeError, ValueError):
        return False


def _report_for_db(path: Path, db: Database) -> tuple[dict | None, str | None]:
    """Rapport d'audit seulement s'il porte sur CETTE base ; sinon (None, base auditée).

    Les rapports sont écrits par environnement : sans ce contrôle, la page d'une
    base afficherait le résultat d'un audit exécuté sur une autre base."""
    rep = _json(path)
    if rep is None:
        return None, None
    if _same_file(rep.get("db_path", ""), db.path):
        return rep, None
    return None, str(rep.get("db_path") or "inconnue")


def overview(db: Database, limits: Limits) -> dict:
    t = Treasury(db, limits)
    s = t.summary()
    s.pop("balances", None)
    projects = {r["status"]: r["n"] for r in db.all("SELECT status, COUNT(*) n FROM projects GROUP BY status")}
    agents = {r["status"]: r["n"] for r in db.all("SELECT status, COUNT(*) n FROM agents GROUP BY status")}
    return {
        "summary": s,
        "projects_total": sum(projects.values()), "projects_by_status": projects,
        "agents_total": sum(agents.values()), "agents_by_status": agents,
        "kill_switch": kill_switch.is_stopped(db),
        "pending_approvals": _rows(db, "SELECT * FROM approvals WHERE status='pending' ORDER BY created_at"),
        "last_run": db.one("SELECT * FROM runs ORDER BY started_at DESC LIMIT 1"),
        "api_total": db.one("SELECT COUNT(*) n, COALESCE(SUM(cost_micro_usd),0) c, COALESCE(SUM(simulated),0) sim "
                            "FROM api_usage"),
    }


def portfolio(db: Database, limits: Limits) -> dict:
    ps = ProjectService(db, limits)
    out = []
    for p in ps.list():
        perf = ps.performance(p["id"])
        lead = db.one("SELECT name FROM agents WHERE id=?", (p["lead_agent_id"],)) if p["lead_agent_id"] else None
        out.append({**dict(p), **perf, "lead_name": lead["name"] if lead else None})
    decisions = _rows(db, "SELECT * FROM decisions WHERE subject_type='project' ORDER BY created_at DESC LIMIT 50")
    offers = _rows(db, "SELECT * FROM offers ORDER BY created_at DESC LIMIT 50")
    return {"projects": out, "decisions": decisions, "offers": offers,
            "opportunities": _rows(db, "SELECT * FROM opportunities ORDER BY score DESC, created_at DESC LIMIT 30")}


def agents(db: Database, limits: Limits) -> dict:
    g = Guard(db, limits)
    out = []
    for a in db.all("SELECT * FROM agents ORDER BY created_at"):
        m = db.one("""SELECT COUNT(*) n, SUM(status='completed') ok, SUM(status='failed') ko,
                             SUM(status='refused') refused, COALESCE(SUM(cost_micro_usd),0) cost
                      FROM missions WHERE agent_id=?""", (a["id"],))
        perms = [r["permission"] for r in db.all("SELECT permission FROM agent_permissions WHERE agent_id=? "
                                                 "ORDER BY permission", (a["id"],))]
        spent = g.agent_spent_cents(a["id"])
        held = g.agent_held_cents(a["id"])
        out.append({**dict(a), "missions": m["n"], "completed": m["ok"] or 0, "failed": m["ko"] or 0,
                    "refused": m["refused"] or 0, "cost_micro_usd": m["cost"], "spent_cents": spent,
                    "held_cents": held, "remaining_cents": a["budget_cap_cents"] - spent - held,
                    "permissions": perms, "objectives_list": json.loads(a["objectives"])})
    missions = _rows(db, """SELECT m.*, a.name agent_name FROM missions m JOIN agents a ON a.id=m.agent_id
                            ORDER BY m.created_at DESC LIMIT 100""")
    for m in missions:
        try:
            m["result"] = json.loads(m["result_json"]) if m["result_json"] else None
        except ValueError:
            m["result"] = None
    return {
        "agents": out, "missions": missions,
        "usage": _rows(db, """SELECT u.*, a.name agent_name FROM api_usage u LEFT JOIN agents a ON a.id=u.agent_id
                              ORDER BY u.created_at DESC LIMIT 100"""),
        "events": _rows(db, """SELECT e.*, a.name agent_name FROM agent_events e LEFT JOIN agents a ON a.id=e.agent_id
                               ORDER BY e.created_at DESC LIMIT 100"""),
        "tool_calls": _rows(db, """SELECT t.tool_name, t.status, COUNT(*) n FROM tool_calls t
                                   GROUP BY t.tool_name, t.status ORDER BY n DESC"""),
    }


def treasury(db: Database, limits: Limits) -> dict:
    t = Treasury(db, limits)
    s = t.summary()
    accounts = _rows(db, """SELECT a.code, a.name, a.type, a.protected, COALESCE(SUM(l.amount_cents),0) balance
                            FROM accounts a LEFT JOIN ledger_lines l ON l.account_code=a.code
                            GROUP BY a.code ORDER BY a.type, a.code""")
    for a in accounts:
        a["held"] = ledger.holds_total(db, a["code"])
    journal = _rows(db, "SELECT * FROM journal_entries ORDER BY seq DESC LIMIT 200")
    for e in journal:
        e["lines"] = [{"account": l.account, "amount_cents": l.amount_cents} for l in ledger.entry_lines(db, e["id"])]
    return {
        "summary": s, "accounts": accounts, "journal": journal,
        "expenses_by_category": _rows(db, """SELECT a.code, COALESCE(SUM(l.amount_cents),0) total FROM accounts a
                                            LEFT JOIN ledger_lines l ON l.account_code=a.code
                                            WHERE a.type='expense' GROUP BY a.code"""),
        "revenue_by_project": _rows(db, """SELECT e.project_id, p.name, SUM(e.amount_cents) total FROM journal_entries e
                                          LEFT JOIN projects p ON p.id=e.project_id WHERE e.kind='revenue'
                                          GROUP BY e.project_id"""),
        "investment_entries": _rows(db, "SELECT * FROM journal_entries WHERE kind IN ('investment','profit_allocation') "
                                        "ORDER BY seq DESC"),
        "holds": _rows(db, "SELECT * FROM budget_holds WHERE status IN ('active','unreconciled') ORDER BY created_at"),
        "invoices": _rows(db, "SELECT * FROM invoices ORDER BY created_at DESC LIMIT 50"),
        "chain_ok": ledger.verify_journal_chain(db)[0],
    }


def reinvestments(db: Database, limits: Limits) -> dict:
    svc = ReinvestmentService(db, limits)
    invs = _rows(db, "SELECT * FROM investments ORDER BY created_at DESC")
    for i in invs:
        i["scenarios"] = json.loads(i["scenarios_detail"])
        i["measured"] = json.loads(i["measured_result_json"]) if i["measured_result_json"] else None
        i["details_obj"] = json.loads(i["details"])
    return {
        "investments": invs, "distributable": svc.distributable(),
        "distributions": _rows(db, "SELECT * FROM profit_distributions ORDER BY created_at DESC"),
        "policies": _rows(db, "SELECT * FROM reinvestment_policies ORDER BY version DESC"),
        "policy_requests": _rows(db, "SELECT * FROM approvals WHERE kind='policy_change' ORDER BY created_at DESC"),
        "decisions": _rows(db, "SELECT * FROM decisions WHERE decision_type LIKE 'investment%' "
                               "OR decision_type='profit_distribution' ORDER BY created_at DESC LIMIT 50"),
        "funds": {k: ledger.balance(db, v) for k, v in (("growth", ledger.FUND_GROWTH),
                                                       ("new_ventures", ledger.FUND_NEW_VENTURES),
                                                       ("agents", ledger.FUND_AGENTS),
                                                       ("reserve_profit", ledger.RESERVE_PROFIT))},
    }


def audit(db: Database, limits: Limits) -> dict:
    chain_ok, problems = audit_log.verify_chain(db)
    env = db.environment
    reports_dir = audit_common.REPORTS_DIR
    full = _report_for_db(reports_dir / f"full-{env}.json", db)
    reports = {name: _report_for_db(reports_dir / f"{name}-{env}.json", db)
               for name in ("system", "finance", "agents", "reinvestment", "security")}
    return {
        "decisions": _rows(db, "SELECT * FROM decisions ORDER BY created_at DESC LIMIT 100"),
        "refused": _rows(db, "SELECT * FROM audit_log WHERE event_type='operation_refused' ORDER BY seq DESC LIMIT 100"),
        "errors": _rows(db, """SELECT * FROM audit_log WHERE event_type IN ('error','tool_error','api_cost_unposted')
                               ORDER BY seq DESC LIMIT 100"""),
        "failed_missions": _rows(db, """SELECT m.id, m.title, m.error, m.created_at, a.name agent_name FROM missions m
                                        JOIN agents a ON a.id=m.agent_id WHERE m.status IN ('failed','interrupted')
                                        ORDER BY m.created_at DESC LIMIT 50"""),
        "alerts": _rows(db, "SELECT * FROM audit_log WHERE severity IN ('alert','critical') ORDER BY seq DESC LIMIT 100"),
        "config_changes": _rows(db, "SELECT id, file, sha256, detected_at, changed_by FROM config_snapshots "
                                    "ORDER BY detected_at DESC"),
        "approvals": _rows(db, "SELECT * FROM approvals ORDER BY created_at DESC LIMIT 100"),
        "chain_ok": chain_ok, "chain_problems": problems[:10],
        "events_total": db.scalar("SELECT COUNT(*) FROM audit_log", (), 0),
        "tests": _json(reports_dir / "tests.json"),
        "full_report": full[0], "full_report_other_db": full[1],
        "reports": {name: rep for name, (rep, _) in reports.items()},
        "reports_other_db": {name: other for name, (_, other) in reports.items() if other},
    }


VIEWS = {"overview": overview, "portfolio": portfolio, "agents": agents, "treasury": treasury,
         "reinvestments": reinvestments, "audit": audit}
