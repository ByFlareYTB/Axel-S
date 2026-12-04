"""Outils de gouvernance : état, mémoire, autorisations, finance, projets,
agents, réinvestissement, décisions. Chaque outil déclare sa permission."""
from __future__ import annotations

import json

from ..decisions import record as record_decision
from ..errors import PermissionDenied, PolicyViolation, ValidationError
from ..finance import ledger
from ..finance.money import fmt
from ..security import approvals, audit_log
from .base import Tool, ToolCall, schema

STR = {"type": "string"}
INT = {"type": "integer"}


def _s(max_len: int = 2000, min_len: int = 0) -> dict:
    return {"type": "string", "maxLength": max_len, "minLength": min_len}


def _cents(minimum: int = 1, maximum: int = 10_000_000) -> dict:
    return {"type": "integer", "minimum": minimum, "maximum": maximum}


# ------------------------------------------------------------------ état
def holding_state(ctx, call: ToolCall | None = None) -> dict:
    s = ctx.treasury.summary()
    s.pop("balances", None)
    projects = []
    for p in ctx.projects.list():
        perf = ctx.projects.performance(p["id"])
        projects.append({"id": p["id"], "name": p["name"], "status": p["status"], "stage": p["stage"],
                         "activity": p["activity"], "revenue_cents": perf["revenue_cents"],
                         "expenses_cents": perf["expenses_cents"], "net_profit_cents": perf["net_profit_cents"],
                         "cash_cents": perf["cash_cents"]})
    agents = []
    for a in ctx.registry.list():
        m = ctx.registry.metrics(a["id"])
        agents.append({"id": a["id"], "name": a["name"], "role": a["role"], "status": a["status"],
                       "budget_remaining_cents": m["remaining_cents"], "missions": m["missions"]})
    dist = ctx.reinvestment.distributable()
    return {
        "treasury": s, "projects": projects, "agents": agents,
        "distributable_profit_cents": dist["distributable_cents"],
        "pending_human_approvals": len(approvals.pending(ctx.db)),
        "reinvestment_policy_bp": ctx.reinvestment.current_policy(),
        "limits": {"daily_spend_limit_cents": ctx.limits.daily_spend_limit_cents,
                   "max_per_experiment_cents": ctx.limits.max_per_experiment_cents,
                   "max_single_investment_cents": ctx.limits.max_single_investment_cents},
        "recent_decisions": [dict(r) for r in ctx.db.all(
            "SELECT actor, decision_type, summary, created_at FROM decisions ORDER BY created_at DESC LIMIT 5")],
    }


def t_get_holding_state(ctx, call, args):
    return holding_state(ctx, call)


# ------------------------------------------------------------------ mémoire
def t_memory_save(ctx, call, args):
    mid = ctx.memory.save(kind=args["kind"], content=args["content"], created_by=f"agent:{call.agent_id}",
                          agent_id=None if args.get("shared") else call.agent_id,
                          project_id=args.get("project_id"), tags=args.get("tags", []),
                          importance=args.get("importance", 3), source_mission_id=call.mission_id)
    return {"memory_id": mid}


def t_memory_search(ctx, call, args):
    return {"results": [{"kind": m["kind"], "content": m["content"], "importance": m["importance"],
                         "created_at": m["created_at"], "shared": m["agent_id"] is None}
                        for m in ctx.memory.search(call.agent_id, args.get("query", ""), args.get("kind"),
                                                   args.get("limit", 10))]}


# ------------------------------------------------------------ autorisations
AGENT_REQUESTABLE = ["contract", "legal_commitment", "ownership_change", "outreach_send", "product_publication",
                     "proposal_send", "exceptional_spend", "other"]


def t_request_human_approval(ctx, call, args):
    aid = approvals.request(ctx.db, call.actor, args["kind"], args["reason"], payload=args.get("details", {}),
                            amount_cents=args.get("amount_cents"), project_id=args.get("project_id"))
    return {"approval_id": aid, "status": "pending",
            "note": "Le propriétaire doit décider ; aucune action n'est engagée en attendant."}


# ----------------------------------------------------------------- finance
def t_get_balances(ctx, call, args):
    bal = ledger.all_balances(ctx.db)
    return {"balances_cents": {k: v for k, v in bal.items() if v != 0},
            "holds_cents": int(ctx.db.scalar(
                "SELECT SUM(amount_cents) FROM budget_holds WHERE status IN ('active','unreconciled')", (), 0))}


def t_get_journal(ctx, call, args):
    rows = ctx.db.all(
        """SELECT seq, effective_date, kind, category, description, amount_cents, project_id, agent_id, origin, status,
                  external_ref FROM journal_entries ORDER BY seq DESC LIMIT ?""", (args.get("limit", 20),))
    return {"entries": [dict(r) for r in rows]}


def t_get_budget_status(ctx, call, args):
    g = ctx.treasury.guard
    return {"daily_limit_cents": ctx.limits.daily_spend_limit_cents, "spent_today_cents": g.spent_today(),
            "holds_today_cents": g.holds_today(), "daily_remaining_cents": g.daily_remaining(),
            "my_budget": ctx.registry.metrics(call.agent_id),
            "ai_envelope_spare_cents": g.ai_envelope_spare_cents()}


def t_request_expense(ctx, call, args):
    res = ctx.treasury.request_expense(call.actor, amount_cents=args["amount_cents"], category=args["category"],
                                       description=args["description"], project_id=args.get("project_id"),
                                       mission_id=call.mission_id, vendor=args.get("vendor"))
    return res


def t_run_finance_checks(ctx, call, args):
    from ..audit.finance import run_checks
    report = run_checks(ctx.db, ctx.limits, active_probes=False)
    return {"status": report.status, "checks": [{"name": c.name, "status": c.status, "detail": c.detail}
                                                for c in report.checks]}


def t_flag_anomaly(ctx, call, args):
    eid = audit_log.log_event(ctx.db, f"agent:{call.agent_id}", "anomaly_flagged", severity="alert",
                              subject_type=args.get("subject_type"), subject_id=args.get("subject_id"),
                              details={"description": args["description"], "evidence": args.get("evidence", [])})
    ctx.memory.save(kind="error", content=f"Anomalie signalée: {args['description']}", created_by=f"agent:{call.agent_id}",
                    importance=5, source_mission_id=call.mission_id)
    return {"event_id": eid}


# ----------------------------------------------------------------- projets
def t_list_projects(ctx, call, args):
    out = []
    for p in ctx.projects.list(args.get("status")):
        out.append({**{k: p[k] for k in ("id", "name", "activity", "stage", "status", "lead_agent_id", "created_at")},
                    "performance": ctx.projects.performance(p["id"])})
    return {"projects": out}


def t_create_project(ctx, call, args):
    lead = args.get("lead_agent_id")
    pid = ctx.projects.create(call.actor, name=args["name"], activity=args["activity"],
                              description=args.get("description", ""), justification=args["justification"],
                              budget_cents=args.get("budget_cents", 0), lead_agent_id=lead, mission_id=call.mission_id)
    return {"project_id": pid, "budget_cents": args.get("budget_cents", 0)}


def t_set_project_status(ctx, call, args):
    ctx.projects.set_status(call.actor, args["project_id"], args["status"], args["justification"],
                            mission_id=call.mission_id)
    return {"project_id": args["project_id"], "status": args["status"]}


def t_adjust_project_budget(ctx, call, args):
    eid = ctx.projects.adjust_budget(call.actor, args["project_id"], args["delta_cents"], args["justification"],
                                     mission_id=call.mission_id)
    return {"entry_id": eid}


def t_promote_project(ctx, call, args):
    ctx.projects.promote(call.actor, args["project_id"], args["justification"])
    return {"project_id": args["project_id"], "stage": "active"}


# ------------------------------------------------------------------- agents
def t_list_agents(ctx, call, args):
    return {"agents": [{"id": a["id"], "name": a["name"], "role": a["role"], "title": a["title"],
                        "status": a["status"], "mission": a["mission"], "metrics": ctx.registry.metrics(a["id"])}
                       for a in ctx.registry.list()]}


def t_delegate_mission(ctx, call, args):
    target = args.get("agent_id")
    if not target and args.get("agent_role"):
        row = ctx.registry.by_role(args["agent_role"])
        target = row["id"] if row else None
    if not target:
        raise ValidationError("Agent destinataire introuvable (agent_id ou agent_role)")
    if target == call.agent_id:
        raise PolicyViolation("self_delegation", "Un agent ne se délègue pas une mission à lui-même")
    res = ctx.runtime.run_mission(target, args["instructions"], requested_by=call.actor, title=args["title"],
                                  project_id=args.get("project_id"), parent_mission_id=call.mission_id,
                                  depth=call.depth + 1)
    return {"mission_id": res["mission_id"], "agent_id": target, "status": res["status"],
            "result": res.get("result"), "error": res.get("error")}


def t_set_agent_status(ctx, call, args):
    ctx.registry.set_status(call.actor, args["agent_id"], args["status"], args["justification"])
    return {"agent_id": args["agent_id"], "status": args["status"]}


def t_reduce_agent_budget(ctx, call, args):
    ctx.registry.reduce_budget(call.actor, args["agent_id"], args["new_cap_cents"], args["justification"])
    return {"agent_id": args["agent_id"], "budget_cap_cents": args["new_cap_cents"]}


def t_request_agent_budget_increase(ctx, call, args):
    aid = ctx.registry.request_budget_increase(call.actor, args["agent_id"], args["new_cap_cents"], args["justification"])
    return {"approval_id": aid, "status": "pending_owner"}


# --------------------------------------------------------- réinvestissement
SCENARIO = {"type": "object", "properties": {"return_cents": INT, "description": _s(1000, 3)},
            "required": ["return_cents", "description"], "additionalProperties": False}
SCENARIOS = {"type": "object", "properties": {"pessimistic": SCENARIO, "realistic": SCENARIO, "optimistic": SCENARIO},
             "required": ["pessimistic", "realistic", "optimistic"], "additionalProperties": False}


def t_get_distributable_profit(ctx, call, args):
    return ctx.reinvestment.distributable()


def t_distribute_profits(ctx, call, args):
    return ctx.reinvestment.distribute(call.actor, args.get("amount_cents"))


def t_propose_investment(ctx, call, args):
    iid = ctx.reinvestment.propose(call.actor, kind=args["kind"], amount_cents=args["amount_cents"],
                                   justification=args["justification"], economic_objective=args["economic_objective"],
                                   scenarios=args["scenarios"], payback_months=args["payback_months"],
                                   source_project_id=args.get("source_project_id"),
                                   target_project_id=args.get("target_project_id"),
                                   details=args.get("new_venture") or {})
    return {"investment_id": iid, "status": "proposed"}


RECRUIT_SPEC = {
    "type": "object",
    "properties": {
        "role": _s(60, 3), "name": _s(80, 3), "title": _s(120), "mission": _s(2000, 10), "need": _s(2000, 5),
        "estimated_api_cost_cents": {"type": "integer", "minimum": 0},
        "permissions": {"type": "array", "items": STR, "minItems": 1, "maxItems": 15},
        "objectives": {"type": "array", "items": _s(300, 3), "minItems": 1, "maxItems": 10},
        "expected_gain": _s(1000, 3), "comparison_vs_ceo": _s(1000, 3), "custom_prompt": _s(4000),
    },
    "required": ["role", "name", "mission", "need", "estimated_api_cost_cents", "permissions", "objectives",
                 "expected_gain", "comparison_vs_ceo"],
    "additionalProperties": False,
}


def t_propose_recruitment(ctx, call, args):
    spec = dict(args["spec"])
    funding = args.get("funding", "fund_agents")
    fund = "ai_envelope_spare" if funding == "ai_envelope_spare" else None
    iid = ctx.reinvestment.propose(call.actor, kind="agent_recruitment", amount_cents=args["budget_cents"],
                                   justification=args["justification"], economic_objective=spec["expected_gain"],
                                   scenarios=args["scenarios"], payback_months=args["payback_months"],
                                   details=spec, source_fund=fund)
    return {"investment_id": iid, "status": "proposed"}


def t_execute_investment(ctx, call, args):
    inv = ctx.reinvestment.get(args["investment_id"])
    if inv["kind"] == "agent_recruitment" and not ctx.registry.has_permission(call.agent_id, "agents.recruit"):
        raise PermissionDenied("Permission agents.recruit requise pour exécuter un recrutement")
    return ctx.reinvestment.approve_and_execute(call.actor, args["investment_id"], args["decision_note"])


def t_evaluate_investment(ctx, call, args):
    return ctx.reinvestment.evaluate(call.actor, args["investment_id"])


def t_list_investments(ctx, call, args):
    rows = ctx.db.all("SELECT * FROM investments ORDER BY created_at DESC LIMIT 30")
    return {"investments": [{k: r[k] for k in ("id", "kind", "status", "amount_cents", "source_fund",
                                               "target_project_id", "target_agent_id", "economic_objective",
                                               "roi_bp", "created_at")} for r in rows]}


def t_propose_policy_change(ctx, call, args):
    aid = ctx.reinvestment.propose_policy_change(call.actor, args["shares_bp"], args["justification"])
    return {"approval_id": aid, "status": "pending_owner"}


# ---------------------------------------------------------------- décisions
def t_record_decision(ctx, call, args):
    did = record_decision(ctx.db, call.actor, args["decision_type"], args["summary"], args["justification"],
                          subject_type=args.get("subject_type"), subject_id=args.get("subject_id"),
                          data=args.get("data") or {}, mission_id=call.mission_id)
    ctx.memory.save(kind="decision", content=f"{args['summary']} — {args['justification'][:300]}",
                    created_by=f"agent:{call.agent_id}", agent_id=None, importance=4, source_mission_id=call.mission_id)
    return {"decision_id": did}


def core_tools() -> list[Tool]:
    return [
        Tool("get_holding_state", "Lire l'état synthétique de la holding (trésorerie, projets, agents, plafonds).",
             schema({}), "state.read", t_get_holding_state),
        Tool("memory_save", "Enregistrer un apprentissage/une information dans la mémoire persistante.",
             schema({"kind": {"enum": ["decision", "mission", "result", "strategy", "project", "agent", "client",
                                       "transaction", "error", "learning", "objective"]},
                     "content": _s(4000, 3), "importance": {"type": "integer", "minimum": 1, "maximum": 5},
                     "tags": {"type": "array", "items": _s(40), "maxItems": 10}, "shared": {"type": "boolean"},
                     "project_id": _s(60)}, ["kind", "content"]), "memory.write", t_memory_save),
        Tool("memory_search", "Rechercher dans la mémoire (privée + partagée).",
             schema({"query": _s(300), "kind": _s(30), "limit": {"type": "integer", "minimum": 1, "maximum": 30}}),
             "memory.read", t_memory_search),
        Tool("request_human_approval", "Demander une autorisation humaine (contrat, engagement, envoi, publication...).",
             schema({"kind": {"enum": AGENT_REQUESTABLE}, "reason": _s(2000, 5), "amount_cents": _cents(0),
                     "project_id": _s(60), "details": {"type": "object"}}, ["kind", "reason"]),
             "approvals.request", t_request_human_approval, sensitive=True),
        Tool("get_balances", "Soldes de tous les comptes (centimes).", schema({}), "finance.read", t_get_balances),
        Tool("get_journal", "Dernières écritures du journal comptable.",
             schema({"limit": {"type": "integer", "minimum": 1, "maximum": 100}}), "finance.read", t_get_journal),
        Tool("get_budget_status", "Plafond quotidien, consommé du jour et budget IA de l'agent.", schema({}),
             "finance.read", t_get_budget_status),
        Tool("request_expense", "Demander une dépense externe. Contrôlée par le code (plafonds, solde, réserve). "
                                "En réel : paiement par le propriétaire uniquement.",
             schema({"amount_cents": _cents(), "category": {"enum": ["tools", "infrastructure", "marketing", "fees",
                                                                     "other"]},
                     "description": _s(500, 5), "project_id": _s(60), "vendor": _s(200)},
                    ["amount_cents", "category", "description"]),
             "finance.request_expense", t_request_expense, sensitive=True),
        Tool("run_finance_checks", "Lancer les contrôles de cohérence comptable (lecture seule).", schema({}),
             "finance.audit", t_run_finance_checks),
        Tool("flag_anomaly", "Signaler une anomalie financière vérifiable.",
             schema({"description": _s(2000, 10), "evidence": {"type": "array", "items": _s(500)},
                     "subject_type": _s(40), "subject_id": _s(60)}, ["description"]), "finance.audit", t_flag_anomaly),
        Tool("list_projects", "Lister les projets et leurs performances.",
             schema({"status": {"enum": ["active", "suspended", "closed"]}}), "projects.read", t_list_projects),
        Tool("create_project", "Créer une entreprise/expérience (budget ≤ plafond par expérience, pris sur l'enveloppe expériences).",
             schema({"name": _s(100, 2), "activity": _s(500, 5), "description": _s(2000),
                     "justification": _s(2000, 10), "budget_cents": _cents(0), "lead_agent_id": _s(60)},
                    ["name", "activity", "justification"]), "projects.manage", t_create_project, sensitive=True),
        Tool("set_project_status", "Suspendre, réactiver ou fermer un projet (justification obligatoire).",
             schema({"project_id": _s(60, 3), "status": {"enum": ["active", "suspended", "closed"]},
                     "justification": _s(2000, 10)}, ["project_id", "status", "justification"]),
             "projects.manage", t_set_project_status, sensitive=True),
        Tool("adjust_project_budget", "Augmenter (dans les plafonds) ou réduire le budget d'un projet.",
             schema({"project_id": _s(60, 3), "delta_cents": {"type": "integer", "minimum": -10_000_000,
                                                              "maximum": 10_000_000},
                     "justification": _s(2000, 10)}, ["project_id", "delta_cents", "justification"]),
             "projects.manage", t_adjust_project_budget, sensitive=True),
        Tool("promote_project", "Passer un projet rentable du stade expérience au stade actif.",
             schema({"project_id": _s(60, 3), "justification": _s(2000, 10)}, ["project_id", "justification"]),
             "projects.manage", t_promote_project),
        Tool("list_agents", "Lister les agents, leurs missions, budgets et résultats.", schema({}), "agents.read",
             t_list_agents),
        Tool("delegate_mission", "Confier une mission précise à un agent (par identifiant ou rôle). Retourne son résultat.",
             schema({"agent_id": _s(60), "agent_role": _s(60), "title": _s(200, 3), "instructions": _s(6000, 10),
                     "project_id": _s(60)}, ["title", "instructions"]), "agents.delegate", t_delegate_mission),
        Tool("set_agent_status", "Suspendre, réactiver ou arrêter définitivement un agent.",
             schema({"agent_id": _s(60, 3), "status": {"enum": ["active", "suspended", "terminated"]},
                     "justification": _s(2000, 10)}, ["agent_id", "status", "justification"]),
             "agents.manage", t_set_agent_status, sensitive=True),
        Tool("reduce_agent_budget", "Réduire le plafond IA d'un agent (une hausse exige le propriétaire).",
             schema({"agent_id": _s(60, 3), "new_cap_cents": _cents(0), "justification": _s(2000, 10)},
                    ["agent_id", "new_cap_cents", "justification"]), "agents.manage", t_reduce_agent_budget),
        Tool("request_agent_budget_increase", "Demander au propriétaire d'augmenter le plafond IA d'un agent.",
             schema({"agent_id": _s(60, 3), "new_cap_cents": _cents(), "justification": _s(2000, 10)},
                    ["agent_id", "new_cap_cents", "justification"]), "agents.manage", t_request_agent_budget_increase),
        Tool("get_distributable_profit", "Bénéfice net cumulé, déjà réparti, et bénéfice distribuable.", schema({}),
             "reinvest.read", t_get_distributable_profit),
        Tool("distribute_profits", "Répartir le bénéfice distribuable selon la politique (40/25/15/20 par défaut).",
             schema({"amount_cents": _cents()}), "reinvest.execute", t_distribute_profits, sensitive=True),
        Tool("propose_investment", "Proposer un investissement (développement d'un projet rentable ou nouvelle entreprise).",
             schema({"kind": {"enum": ["project_growth", "new_venture"]}, "amount_cents": _cents(),
                     "justification": _s(3000, 10), "economic_objective": _s(1000, 5), "scenarios": SCENARIOS,
                     "payback_months": {"type": "number", "exclusiveMinimum": 0, "maximum": 120},
                     "source_project_id": _s(60), "target_project_id": _s(60),
                     "new_venture": {"type": "object", "properties": {"name": _s(100, 2), "activity": _s(500, 5),
                                                                      "description": _s(2000), "lead_agent_id": _s(60)},
                                     "required": ["name", "activity"], "additionalProperties": False}},
                    ["kind", "amount_cents", "justification", "economic_objective", "scenarios", "payback_months"]),
             "reinvest.propose", t_propose_investment),
        Tool("propose_recruitment", "Proposer le recrutement d'un agent spécialisé (mission, besoin, coût, permissions, "
                                    "objectifs, gain, comparaison avec le CEO).",
             schema({"spec": RECRUIT_SPEC, "budget_cents": _cents(), "justification": _s(3000, 10),
                     "scenarios": SCENARIOS, "payback_months": {"type": "number", "exclusiveMinimum": 0, "maximum": 120},
                     "funding": {"enum": ["fund_agents", "ai_envelope_spare"]}},
                    ["spec", "budget_cents", "justification", "scenarios", "payback_months"]),
             "agents.recruit", t_propose_recruitment),
        Tool("execute_investment", "Exécuter un investissement proposé, dans les plafonds du propriétaire.",
             schema({"investment_id": _s(60, 3), "decision_note": _s(2000, 10)}, ["investment_id", "decision_note"]),
             "reinvest.execute", t_execute_investment, sensitive=True),
        Tool("evaluate_investment", "Mesurer le résultat et le ROI d'un investissement exécuté.",
             schema({"investment_id": _s(60, 3)}, ["investment_id"]), "reinvest.read", t_evaluate_investment),
        Tool("list_investments", "Lister les investissements et leurs statuts.", schema({}), "reinvest.read",
             t_list_investments),
        Tool("propose_policy_change", "Proposer une nouvelle répartition des bénéfices (adoption par le propriétaire).",
             schema({"shares_bp": {"type": "object", "properties": {k: {"type": "integer", "minimum": 0,
                                                                        "maximum": 10000}
                                                                    for k in ("growth", "new_ventures", "agents",
                                                                              "reserve")},
                                   "required": ["growth", "new_ventures", "agents", "reserve"],
                                   "additionalProperties": False},
                     "justification": _s(3000, 10)}, ["shares_bp", "justification"]),
             "reinvest.propose", t_propose_policy_change),
        Tool("record_decision", "Enregistrer une décision justifiée dans le registre immuable.",
             schema({"decision_type": _s(60, 3), "summary": _s(500, 3), "justification": _s(4000, 10),
                     "subject_type": _s(40), "subject_id": _s(60), "data": {"type": "object"}},
                    ["decision_type", "summary", "justification"]), "decisions.write", t_record_decision),
    ]
