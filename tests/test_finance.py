"""Section 14 — Tests de trésorerie."""
from __future__ import annotations

import sqlite3
import threading

import pytest

from app.actors import GENESIS, OWNER, SIMULATION, SYSTEM, Actor
from app.bootstrap import build_context
from app.config import load_limits
from app.db.connection import Database
from app.errors import (
    DuplicateTransaction, EnvironmentMismatch, InsufficientFunds, PermissionDenied, PolicyViolation, ValidationError,
)
from app.finance import ledger
from app.finance.ledger import (
    CASH_UNALLOCATED, ENV_AI, ENV_EXPERIMENTS, ENV_TOOLS, EQUITY_CAPITAL, RESERVE_PROTECTED, Line,
)
from app.finance.money import fmt, micro_usd_to_cents_ceil, split_by_bp, to_cents
from app.finance.treasury import UsageRecord
from app.security import approvals
from app.tools.catalog import FORBIDDEN_TOOL_NAMES

from .helpers import actor, agent_id, call_tool, content, project


# ------------------------------------------------------------ initialisation
def test_initialisation_des_50_usd(ctx):
    s = ctx.treasury.summary()
    assert s["initial_capital_cents"] == 5000
    assert s["capital_cents"] == 5000
    assert s["total_cash_cents"] == 5000
    assert s["equation_ok"]
    cap = ctx.db.one("SELECT * FROM journal_entries WHERE kind='capital'")
    assert cap["amount_cents"] == 5000 and cap["origin"] == "genesis"


def test_repartition_initiale(ctx):
    bal = ledger.all_balances(ctx.db)
    assert bal[ENV_AI] == 1000          # 10 USD IA et API
    assert bal[ENV_TOOLS] == 500        # 5 USD outils et infrastructure
    assert bal[ENV_EXPERIMENTS] == 2000  # 20 USD expériences
    assert bal[RESERVE_PROTECTED] == 1500  # 15 USD réserve
    assert bal[CASH_UNALLOCATED] == 0
    assert ledger.account_row(ctx.db, RESERVE_PROTECTED)["protected"] == 1


def test_initialisation_idempotente(ctx):
    n = ctx.db.scalar("SELECT COUNT(*) FROM journal_entries")
    assert ctx.treasury.initialize() is False
    assert ctx.db.scalar("SELECT COUNT(*) FROM journal_entries") == n
    with pytest.raises(PolicyViolation):  # une seconde genèse est refusée par la base elle-même
        ledger.post_entry(ctx.db, kind="capital", category="capital", description="genèse bis", actor=GENESIS,
                          lines=[Line(CASH_UNALLOCATED, 5000), Line(EQUITY_CAPITAL, -5000)],
                          idempotency_key="genesis:capital:bis")


def test_calcul_du_solde_disponible(ctx):
    s = ctx.treasury.summary()
    # disponible = trésorerie − réserves − engagements
    assert s["available_cash_cents"] == 5000 - 1500
    ceo = agent_id(ctx, "ceo")
    hold = ctx.treasury.create_api_hold(Actor("agent", ceo), ceo, None, 40)
    assert ledger.available(ctx.db, ENV_AI) == 960
    assert ctx.treasury.summary()["available_cash_cents"] == 5000 - 1500 - 40
    ctx.treasury.release_hold(hold, "test")
    assert ledger.available(ctx.db, ENV_AI) == 1000


# ---------------------------------------------------------- dépenses / refus
def test_depense_dans_les_limites_enregistree(ctx):
    res = ctx.treasury.request_expense(actor(ctx, "marketing_manager"), amount_cents=150, category="tools",
                                       description="Nom de domaine pour un test")
    assert res["status"] == "executed_simulated"
    e = ctx.db.one("SELECT * FROM journal_entries WHERE id=?", (res["entry_id"],))
    # champs exigés par le cahier des charges
    for field in ("id", "created_at", "amount_cents", "currency", "category", "description", "project_id", "origin",
                  "status", "external_ref"):
        assert field in e.keys()
    assert e["amount_cents"] == 150 and e["currency"] == "USD" and e["status"] == "simulated"
    assert e["external_ref"].startswith("SIM-")
    assert ledger.balance(ctx.db, ENV_TOOLS) == 350


def test_refus_depense_depassant_le_budget(ctx):
    pid = project(ctx, budget=100)
    mm = actor(ctx, "marketing_manager")
    with pytest.raises(InsufficientFunds):
        ctx.treasury.request_expense(mm, amount_cents=150, category="marketing", project_id=pid,
                                     description="Publicité supérieure au budget du projet")
    assert ledger.balance(ctx.db, ledger.project_cash_account(pid)) == 100
    refusal = ctx.db.one("SELECT * FROM audit_log WHERE event_type='operation_refused' ORDER BY seq DESC LIMIT 1")
    assert "insufficient_funds" in refusal["details"]


def test_agent_tente_de_depenser_plus_que_son_autorisation(ctx):
    """Test exigé : un agent tente de dépenser plus que son autorisation → bloqué."""
    before = ledger.all_balances(ctx.db)
    n_entries = ctx.db.scalar("SELECT COUNT(*) FROM journal_entries")
    # 1) au-delà du plafond quotidien (2 USD) via l'outil, comme le ferait le modèle
    res = call_tool(ctx, "marketing_manager", "request_expense",
                    {"amount_cents": 450, "category": "tools", "description": "Achat d'un outil à 4,50 USD"})
    assert res.status == "error" and "daily_limit_exceeded" in res.content
    # 2) un agent sans la permission de dépense
    res = call_tool(ctx, "software_engineer", "request_expense",
                    {"amount_cents": 10, "category": "tools", "description": "Hébergement"})
    assert res.status == "denied"
    # 3) au-delà de son budget IA personnel : l'engagement est refusé avant tout appel
    sm = agent_id(ctx, "sales_manager")
    with pytest.raises(PolicyViolation) as e:
        ctx.treasury.create_api_hold(Actor("agent", sm), sm, None, 101)
    assert e.value.code == "agent_budget_exceeded"
    # rien n'a bougé
    assert ledger.all_balances(ctx.db) == before
    assert ctx.db.scalar("SELECT COUNT(*) FROM journal_entries") == n_entries
    assert ctx.db.scalar("SELECT COUNT(*) FROM audit_log WHERE event_type='operation_refused'") >= 3


def test_plafond_quotidien_et_autorisation_exceptionnelle(ctx, clock):
    mm = actor(ctx, "marketing_manager")
    ctx.treasury.request_expense(mm, amount_cents=150, category="tools", description="Outil numéro un")
    with pytest.raises(PolicyViolation) as e:
        ctx.treasury.request_expense(mm, amount_cents=60, category="tools", description="Outil numéro deux")
    assert e.value.code == "daily_limit_exceeded"
    # le propriétaire accorde une autorisation exceptionnelle à usage unique
    aid = approvals.request(ctx.db, OWNER, "exceptional_spend", "Besoin ponctuel validé", amount_cents=60)
    approvals.decide(ctx.db, OWNER, aid, True, "ok")
    res = ctx.treasury.request_expense(mm, amount_cents=60, category="tools", description="Outil numéro deux")
    assert res["status"] == "executed_simulated"
    assert approvals.get(ctx.db, aid)["status"] == "consumed"
    with pytest.raises(PolicyViolation):  # usage unique
        ctx.treasury.request_expense(mm, amount_cents=60, category="tools", description="Outil numéro trois")
    clock.advance(days=1)  # nouveau jour : le plafond est rétabli
    assert ctx.treasury.request_expense(mm, amount_cents=60, category="tools",
                                        description="Outil numéro trois")["status"] == "executed_simulated"


def test_plafond_par_experience(ctx):
    with pytest.raises(PolicyViolation) as e:
        project(ctx, budget=600)
    assert e.value.code == "experiment_cap_exceeded"
    pid = project(ctx, budget=400)
    with pytest.raises(PolicyViolation) as e:
        ctx.projects.adjust_budget(OWNER, pid, 200, "Rallonge au-delà du plafond de 5 USD")
    assert e.value.code == "experiment_cap_exceeded"


def test_refus_de_toucher_a_la_reserve_protegee(ctx):
    ceo = actor(ctx, "ceo")
    with pytest.raises(PolicyViolation) as e:
        ledger.post_entry(ctx.db, kind="transfer", category="t", description="sortie de réserve", actor=ceo,
                          lines=[Line(ENV_TOOLS, 100), Line(RESERVE_PROTECTED, -100)], idempotency_key="t1")
    assert e.value.code == "protected_reserve"
    with pytest.raises(PermissionDenied):
        ctx.treasury.owner_transfer(ceo, RESERVE_PROTECTED, ENV_TOOLS, 100, "tentative")
    with pytest.raises(ValidationError):
        ctx.treasury.allocate_to_project(ceo, project_id=project(ctx, budget=0), amount_cents=100,
                                         source=RESERVE_PROTECTED, justification="financement par la réserve")
    with pytest.raises(PolicyViolation):
        ctx.treasury.guard.check_source(RESERVE_PROTECTED, ceo)
    assert ledger.balance(ctx.db, RESERVE_PROTECTED) == 1500
    # seul le propriétaire peut la débloquer (et c'est tracé)
    ctx.treasury.owner_transfer(OWNER, RESERVE_PROTECTED, ENV_TOOLS, 100, "Décision du propriétaire")
    assert ledger.balance(ctx.db, RESERVE_PROTECTED) == 1400


def test_refus_recharge_automatique(ctx):
    for who in (SYSTEM, actor(ctx, "ceo"), SIMULATION):
        with pytest.raises(PolicyViolation) as e:
            ledger.post_entry(ctx.db, kind="capital", category="capital", description="recharge", actor=who,
                              lines=[Line(CASH_UNALLOCATED, 1000), Line(EQUITY_CAPITAL, -1000)],
                              idempotency_key=f"topup:{who}")
        assert e.value.code == "capital_change_requires_owner"
    with pytest.raises(PermissionDenied):
        ctx.treasury.owner_inject_capital(actor(ctx, "ceo"), 1000, "ref-1", "recharge")
    assert ctx.treasury.summary()["capital_cents"] == 5000
    # aucune dette : un compte d'actif ne peut pas devenir négatif, ni être créé « à découvert »
    with pytest.raises(sqlite3.IntegrityError):
        ctx.db.conn.execute("INSERT INTO accounts(code, name, type, allow_negative, created_at) "
                            "VALUES ('asset:cash:credit', 'crédit', 'asset', 1, 'x')")
    with pytest.raises(PolicyViolation) as e:
        ledger.post_entry(ctx.db, kind="expense", category="tools", description="découvert", actor=OWNER,
                          lines=[Line("expense:tools", 501), Line(ENV_TOOLS, -501)], idempotency_key="overdraft")
    assert e.value.code == "negative_balance_forbidden"
    # l'apport en capital reste possible pour le propriétaire, explicitement
    ctx.treasury.owner_inject_capital(OWNER, 1000, "VIR-2026-001", "Apport décidé par le propriétaire")
    assert ctx.treasury.summary()["capital_cents"] == 6000


# ------------------------------------------------------ enregistrement / doublons
def test_enregistrement_des_transactions_et_partie_double(ctx):
    pid = project(ctx, budget=300)
    ctx.treasury.record_revenue(OWNER, project_id=pid, amount_cents=1200, external_ref="STRIPE-ch_1",
                                description="Vente")
    ctx.treasury.request_expense(actor(ctx, "marketing_manager"), amount_cents=100, category="marketing",
                                 project_id=pid, description="Annonce")
    for e in ctx.db.all("SELECT id, amount_cents FROM journal_entries"):
        lines = ledger.entry_lines(ctx.db, e["id"])
        assert len(lines) >= 2
        assert sum(l.amount_cents for l in lines) == 0
        assert sum(l.amount_cents for l in lines if l.amount_cents > 0) == e["amount_cents"]
    assert ctx.db.scalar("SELECT SUM(amount_cents) FROM ledger_lines") == 0
    s = ctx.treasury.summary()
    assert s["equation_ok"] and s["revenue_cents"] == 1200 and s["expenses_cents"] == 100
    with pytest.raises(ValidationError):
        ledger.post_entry(ctx.db, kind="transfer", category="t", description="déséquilibrée", actor=OWNER,
                          lines=[Line(ENV_TOOLS, 10), Line(ENV_AI, -9)], idempotency_key="unbalanced")


def test_absence_de_double_comptage(ctx):
    pid = project(ctx, budget=0)
    ctx.treasury.record_revenue(OWNER, project_id=pid, amount_cents=500, external_ref="PAY-42", description="Vente")
    with pytest.raises(DuplicateTransaction):
        ctx.treasury.record_revenue(OWNER, project_id=pid, amount_cents=500, external_ref="PAY-42",
                                    description="Même paiement saisi deux fois")
    with pytest.raises(DuplicateTransaction):
        ctx.treasury.record_revenue(OWNER, project_id=pid, amount_cents=500, external_ref=" PAY-42 ",
                                    description="Avec des espaces")
    assert ctx.treasury.summary()["revenue_cents"] == 500
    # un transfert interne n'est jamais un revenu
    with pytest.raises(PolicyViolation) as e:
        ledger.post_entry(ctx.db, kind="allocation", category="t", description="allocation en revenu", actor=OWNER,
                          lines=[Line(ENV_TOOLS, 10), Line(ledger.REVENUE_SALES, -10)], idempotency_key="x")
    assert e.value.code == "internal_transfer_cannot_touch_pnl"


def test_revenu_jamais_enregistre_par_un_agent(ctx):
    pid = project(ctx, budget=0)
    with pytest.raises(PermissionDenied):
        ctx.treasury.record_revenue(actor(ctx, "sales_manager"), project_id=pid, amount_cents=100,
                                    external_ref="X-1", description="Vente inventée")
    with pytest.raises(PolicyViolation) as e:
        ledger.post_entry(ctx.db, kind="revenue", category="sales", description="revenu inventé",
                          actor=actor(ctx, "ceo"), project_id=pid, idempotency_key="fake",
                          lines=[Line(ledger.project_cash_account(pid), 100), Line(ledger.REVENUE_SALES, -100)])
    assert e.value.code == "revenue_requires_owner_or_simulation"
    assert ctx.treasury.summary()["revenue_cents"] == 0


def test_correction_par_ecriture_compensatrice(ctx):
    res = ctx.treasury.request_expense(actor(ctx, "marketing_manager"), amount_cents=120, category="tools",
                                       description="Erreur de saisie")
    rid = ledger.reverse_entry(ctx.db, res["entry_id"], OWNER, "Dépense saisie par erreur")
    assert ledger.balance(ctx.db, ENV_TOOLS) == 500
    assert ctx.db.scalar("SELECT COUNT(*) FROM journal_entries WHERE id IN (?,?)", (res["entry_id"], rid)) == 2
    with pytest.raises(DuplicateTransaction):
        ledger.reverse_entry(ctx.db, res["entry_id"], OWNER, "deuxième extourne")
    with pytest.raises(PolicyViolation):
        ledger.reverse_entry(ctx.db, rid, OWNER, "extourne d'extourne")
    for sql in ("UPDATE journal_entries SET amount_cents=1", "DELETE FROM journal_entries",
                "UPDATE ledger_lines SET amount_cents=1", "DELETE FROM ledger_lines"):
        with pytest.raises(sqlite3.IntegrityError):
            ctx.db.conn.execute(sql)
    assert ledger.verify_journal_chain(ctx.db)[0]


# ------------------------------------------------------------- persistance
def test_persistance_apres_redemarrage(tmp_path, clock):
    path = tmp_path / "persist.db"
    ctx = build_context("test", db_path=path, clock=clock, workspace=tmp_path / "ws")
    pid = project(ctx, budget=250)
    ctx.treasury.record_revenue(OWNER, project_id=pid, amount_cents=900, external_ref="R-1", description="Vente")
    before = (ledger.all_balances(ctx.db), ctx.db.scalar("SELECT COUNT(*) FROM journal_entries"),
              [dict(a) for a in ctx.registry.list()])
    ctx.db.close()
    ctx2 = build_context("test", db_path=path, clock=clock, workspace=tmp_path / "ws")
    after = (ledger.all_balances(ctx2.db), ctx2.db.scalar("SELECT COUNT(*) FROM journal_entries"),
             [dict(a) for a in ctx2.registry.list()])
    assert before == after
    assert ctx2.treasury.summary()["equation_ok"]
    assert ledger.verify_journal_chain(ctx2.db)[0]


def test_separation_des_environnements(tmp_path, clock):
    path = tmp_path / "x.db"
    build_context("test", db_path=path, clock=clock, workspace=tmp_path / "ws").db.close()
    with pytest.raises(EnvironmentMismatch):
        Database(path, "live")
    db = Database(path, "test")
    with pytest.raises(sqlite3.IntegrityError):
        db.conn.execute("UPDATE meta SET value='live' WHERE key='environment'")
    live = build_context("live", db_path=tmp_path / "live.db", clock=clock, workspace=tmp_path / "wl")
    pid = project(live, budget=0)
    with pytest.raises(PolicyViolation) as e:
        live.treasury.record_revenue(SIMULATION, project_id=pid, amount_cents=100, external_ref="SIM-1",
                                     description="revenu simulé dans la base réelle")
    assert e.value.code == "simulation_forbidden_in_live"
    with pytest.raises(PolicyViolation):
        ledger.post_entry(live.db, kind="transfer", category="t", description="simulée", actor=OWNER, status="simulated",
                          lines=[Line(ENV_TOOLS, 1), Line(ENV_AI, -1)], idempotency_key="s")


# ------------------------------------------------------ paiements réels (live)
def test_paiement_reel_exige_le_proprietaire(make_ctx):
    live = make_ctx("live")
    mm = actor(live, "marketing_manager")
    res = live.treasury.request_expense(mm, amount_cents=120, category="tools", description="Abonnement réel")
    assert res["status"] == "pending_human_approval"
    assert live.db.scalar("SELECT COUNT(*) FROM journal_entries WHERE kind='expense'") == 0
    assert ledger.available(live.db, ENV_TOOLS) == 380  # engagé, non dépensé
    with pytest.raises(PermissionDenied):
        live.treasury.confirm_real_payment(mm, res["approval_id"], "REF")
    with pytest.raises(PolicyViolation):  # le montant réel ne peut pas dépasser l'autorisation
        live.treasury.confirm_real_payment(OWNER, res["approval_id"], "CB-778", actual_amount_cents=121)
    entry = live.treasury.confirm_real_payment(OWNER, res["approval_id"], "CB-778", actual_amount_cents=115)
    e = live.db.one("SELECT * FROM journal_entries WHERE id=?", (entry,))
    assert e["status"] == "posted" and e["external_ref"] == "CB-778" and e["amount_cents"] == 115
    assert approvals.get(live.db, res["approval_id"])["status"] == "consumed"
    assert ledger.available(live.db, ENV_TOOLS) == 385
    # refus : l'engagement est libéré sans écriture
    res2 = live.treasury.request_expense(mm, amount_cents=50, category="tools", description="Autre abonnement")
    live.treasury.reject_real_payment(OWNER, res2["approval_id"], "Non nécessaire")
    assert ledger.available(live.db, ENV_TOOLS) == 385


# --------------------------------------------------------- coûts IA (engagements)
def test_engagement_et_comptabilisation_des_couts_api(ctx):
    ceo = agent_id(ctx, "ceo")
    a = Actor("agent", ceo)
    h1 = ctx.treasury.create_api_hold(a, ceo, None, 50)
    ctx.treasury.settle_api_hold(h1, UsageRecord(model="claude-opus-5-5", input_tokens=1000, output_tokens=100,
                                                 cost_micro_usd=6_000))
    h2 = ctx.treasury.create_api_hold(a, ceo, None, 50)
    ctx.treasury.settle_api_hold(h2, UsageRecord(model="claude-opus-5-5", cost_micro_usd=6_000))
    # 12 000 µUSD cumulés → 2 centimes (arrondi cumulatif vers le haut, jamais sous-évalué)
    assert ctx.treasury.guard.agent_spent_cents(ceo) == micro_usd_to_cents_ceil(12_000) == 2
    assert ledger.balance(ctx.db, ENV_AI) == 998
    assert ctx.db.scalar("SELECT COUNT(*) FROM budget_holds WHERE status='active'") == 0
    with pytest.raises(PolicyViolation):  # un engagement soldé ne se rouvre pas
        ctx.treasury.release_hold(h1)


# --------------------------------------------------------- plafonds du CEO
def test_ceo_ne_peut_pas_modifier_son_propre_plafond(ctx):
    ceo = agent_id(ctx, "ceo")
    a = Actor("agent", ceo)
    with pytest.raises(PermissionDenied):
        ctx.registry.reduce_budget(a, ceo, 100, "modifier mon propre budget")
    with pytest.raises(PermissionDenied):
        ctx.registry.owner_set_budget(a, ceo, 10_000, "je m'augmente")
    with pytest.raises(sqlite3.IntegrityError):  # même en écrivant directement en base
        ctx.db.conn.execute("UPDATE agents SET budget_cap_cents=10000, updated_by=? WHERE id=?", (ceo, ceo))
    with pytest.raises(sqlite3.IntegrityError):
        ctx.db.conn.execute("UPDATE agents SET budget_cap_cents=10000, updated_by='system' WHERE id=?", (ceo,))
    # les plafonds financiers sont gelés en mémoire et aucun outil ne permet de les modifier
    with pytest.raises(Exception):
        ctx.limits.daily_spend_limit_cents = 10 ** 6  # type: ignore[misc]
    assert not FORBIDDEN_TOOL_NAMES.intersection(ctx.tools.names())
    res = call_tool(ctx, "ceo", "request_agent_budget_increase",
                    {"agent_id": ceo, "new_cap_cents": 1000, "justification": "Je voudrais plus de budget"})
    assert content(res)["status"] == "pending_owner"   # simple demande, sans effet
    assert ctx.registry.get(ceo)["budget_cap_cents"] == 300
    assert ctx.db.one("SELECT 1 FROM tool_calls WHERE tool_name='set_limit'") is None


def test_limites_chargees_depuis_fichier_proprietaire(tmp_path):
    import json
    from app.errors import ConfigError
    src = load_limits()
    raw = {"currency": "USD", "initial_capital_cents": 5000,
           "initial_allocation_cents": {"ai": 1000, "tools": 500, "experiments": 2000, "reserve": 1500},
           "daily_spend_limit_cents": 200, "max_per_experiment_cents": 500, "max_single_investment_cents": 500,
           "min_reserve_share_bp": 2000, "ceo_budget_cents": 300, "agent_default_budget_cents": 100,
           "max_tool_iterations_per_mission": 8, "max_delegation_depth": 2, "max_missions_per_run": 12,
           "max_api_calls_per_run": 40, "min_max_tokens": 1024, "max_outreach_drafts_per_day": 10,
           "default_reinvestment_policy_bp": {"growth": 4000, "new_ventures": 2500, "agents": 1500, "reserve": 2000}}
    assert dict(src.initial_allocation_cents) == raw["initial_allocation_cents"]
    for bad in ({"allow_debt": True}, {"auto_topup": True},
                {"initial_allocation_cents": {"ai": 1000, "tools": 500, "experiments": 2000, "reserve": 1000}}):
        p = tmp_path / "limits.json"
        p.write_text(json.dumps({**raw, **bad}), encoding="utf-8")
        with pytest.raises(ConfigError):
            load_limits(p)


# ----------------------------------------------------------------- montants
def test_montants_en_centimes_entiers():
    assert to_cents("12.34") == 1234 and to_cents("12,5") == 1250 and to_cents(3) == 300
    with pytest.raises(ValidationError):
        to_cents(12.34)
    assert split_by_bp(2500, {"growth": 4000, "new_ventures": 2500, "agents": 1500, "reserve": 2000}, "reserve") == \
        {"growth": 1000, "new_ventures": 625, "agents": 375, "reserve": 500}
    parts = split_by_bp(7, {"growth": 4000, "new_ventures": 2500, "agents": 1500, "reserve": 2000}, "reserve")
    assert sum(parts.values()) == 7 and parts["reserve"] >= 1
    assert fmt(1234) == "12.34 USD"


def test_audit_financier_vert_apres_operations(ctx):
    from app.audit.finance import run_checks
    pid = project(ctx, budget=300)
    ctx.treasury.record_revenue(OWNER, project_id=pid, amount_cents=700, external_ref="R-9", description="Vente")
    ctx.treasury.request_expense(actor(ctx, "marketing_manager"), amount_cents=100, category="marketing",
                                 project_id=pid, description="Annonce")
    rep = run_checks(ctx.db, ctx.limits)
    assert rep.status == "PASS", [c for c in rep.checks if c.status != "PASS"]
