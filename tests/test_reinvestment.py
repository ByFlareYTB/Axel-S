"""Section 6/15 — Réinvestissement : scénario complet et règles unitaires."""
from __future__ import annotations

import sqlite3

import pytest

from app.actors import OWNER, SIMULATION
from app.errors import PermissionDenied, PolicyViolation, ValidationError
from app.finance import ledger
from app.simulation.scenario import run_scenario
from app.security import approvals

from .helpers import actor, call_tool, content, project

SCEN = {"pessimistic": {"return_cents": 0, "description": "Aucun gain"},
        "realistic": {"return_cents": 300, "description": "Gain modeste"},
        "optimistic": {"return_cents": 900, "description": "Bon gain"}}


def test_scenario_section_15_complet(tmp_path):
    res = run_scenario(tmp_path / "scenario.db", write_report=False)
    failed = [s for s in res["steps"] if not s["ok"]]
    assert res["status"] == "PASS" and res["passed"] == res["total"] == 13, failed
    s = res["final_summary"]
    assert s["capital_cents"] == 5000 and s["revenue_cents"] == 3000 and s["expenses_cents"] == 500
    assert s["net_income_cents"] == 2500 and s["equation_ok"]
    assert s["reserve_protected_cents"] == 1500


def test_scenario_rejouable_et_deterministe(tmp_path):
    a = run_scenario(tmp_path / "a.db", write_report=False)
    b = run_scenario(tmp_path / "b.db", write_report=False)
    def norm(bal):  # les identifiants de projet sont aléatoires : on compare les montants
        fixed = {k: v for k, v in bal.items() if not k.startswith("asset:cash:project:")}
        return fixed, sorted(v for k, v in bal.items() if k.startswith("asset:cash:project:"))
    assert norm(a["final_balances"]) == norm(b["final_balances"])
    assert [s["ok"] for s in a["steps"]] == [s["ok"] for s in b["steps"]]


# ------------------------------------------------------------ helpers
def profitable(ctx, revenue=3000, expense=500, budget=300, name="Entreprise A"):
    pid = project(ctx, name=name, budget=budget)
    ctx.treasury.record_revenue(OWNER, project_id=pid, amount_cents=revenue, external_ref=f"PAY-{name}",
                                description="Vente encaissée")
    if expense:
        ctx.treasury.request_expense(actor(ctx, "marketing_manager"), amount_cents=min(expense, 200),
                                     category="marketing", project_id=pid, description="Publicité ciblée")
    return pid


# ------------------------------------------------------------ bénéfices
def test_aucun_benefice_rien_a_distribuer(ctx):
    pid = project(ctx, budget=300)
    ctx.treasury.request_expense(actor(ctx, "marketing_manager"), amount_cents=100, category="marketing",
                                 project_id=pid, description="Dépense sans revenu")
    d = ctx.reinvestment.distributable()
    assert d["net_income_cents"] == -100 and d["distributable_cents"] == 0
    with pytest.raises(PolicyViolation) as e:
        ctx.reinvestment.distribute(actor(ctx, "ceo"))
    assert e.value.code == "no_distributable_profit"


def test_facture_non_encaissee_n_est_pas_un_revenu(ctx):
    pid = project(ctx, budget=0)
    r = call_tool(ctx, "sales_manager", "create_invoice", {"project_id": pid, "amount_cents": 5000,
                                                           "description": "Prestation de conseil"})
    assert r.ok
    assert ctx.treasury.summary()["revenue_cents"] == 0
    assert ctx.reinvestment.distributable()["distributable_cents"] == 0


def test_repartition_40_25_15_20(ctx):
    profitable(ctx, revenue=3000, expense=200)
    d = ctx.reinvestment.distributable()
    assert d["net_income_cents"] == 2800 and d["distributable_cents"] == 2800
    out = ctx.reinvestment.distribute(actor(ctx, "ceo"))
    assert out["split"] == {"growth": 1120, "new_ventures": 700, "agents": 420, "reserve": 560}
    bal = ledger.all_balances(ctx.db)
    assert bal[ledger.FUND_GROWTH] == 1120 and bal[ledger.FUND_NEW_VENTURES] == 700
    assert bal[ledger.FUND_AGENTS] == 420 and bal[ledger.RESERVE_PROFIT] == 560
    assert ctx.reinvestment.distributable()["distributable_cents"] == 0      # jamais deux fois
    with pytest.raises(PolicyViolation) as e:
        ctx.reinvestment.distribute(actor(ctx, "ceo"), 1)
    assert e.value.code in ("no_distributable_profit", "exceeds_distributable_profit")
    # la répartition est un transfert interne : revenus et charges inchangés
    s = ctx.treasury.summary()
    assert s["revenue_cents"] == 3000 and s["expenses_cents"] == 200 and s["equation_ok"]


def test_repartition_superieure_au_benefice_refusee(ctx):
    profitable(ctx, revenue=1000, expense=0)
    with pytest.raises(PolicyViolation) as e:
        ctx.reinvestment.distribute(actor(ctx, "ceo"), 1001)
    assert e.value.code == "exceeds_distributable_profit"
    out = ctx.reinvestment.distribute(actor(ctx, "ceo"), 400)          # répartition partielle
    assert out["amount_cents"] == 400
    assert ctx.reinvestment.distributable()["distributable_cents"] == 600


def test_benefice_deja_depense_non_distribuable(ctx):
    pid = profitable(ctx, revenue=1000, expense=0, budget=0)
    mm = actor(ctx, "marketing_manager")
    ctx.treasury.request_expense(mm, amount_cents=200, category="marketing", project_id=pid,
                                 description="Réinvesti dans la publicité")
    d = ctx.reinvestment.distributable()
    assert d["net_income_cents"] == 800 and d["distributable_cents"] == 800
    # la trésorerie du projet ne contient plus que 800 : le bénéfice distribuable est borné par l'encaissé restant
    assert ledger.balance(ctx.db, ledger.project_cash_account(pid)) == 800


def test_politique_proposee_par_le_ceo_adoptee_par_le_proprietaire(ctx):
    ceo = actor(ctx, "ceo")
    new = {"growth": 5000, "new_ventures": 2000, "agents": 1000, "reserve": 2000}
    aid = ctx.reinvestment.propose_policy_change(ceo, new, "Accélérer la croissance du projet rentable")
    assert ctx.reinvestment.current_policy()["version"] == 1      # rien ne change sans le propriétaire
    with pytest.raises(PermissionDenied):
        ctx.reinvestment.adopt_policy(ceo, aid)
    with pytest.raises(sqlite3.IntegrityError):                  # ni par écriture directe en base
        ctx.db.conn.execute("UPDATE approvals SET status='approved', decided_by=? WHERE id=?", (str(ceo), aid))
    with pytest.raises(sqlite3.IntegrityError):
        ctx.db.conn.execute("INSERT INTO reinvestment_policies(id, version, growth_bp, new_ventures_bp, agents_bp, "
                            "reserve_bp, approved_by, approval_id, created_at) VALUES ('p', 9, 10000, 0, 0, 0, ?, ?, 'x')",
                            (str(ceo), aid))
    v = ctx.reinvestment.adopt_policy(OWNER, aid)
    assert v == 2 and ctx.reinvestment.current_policy()["growth"] == 5000
    profitable(ctx, revenue=1000, expense=0)
    assert ctx.reinvestment.distribute(ceo)["split"]["growth"] == 500


def test_regles_de_protection_non_modifiables(ctx):
    ceo = actor(ctx, "ceo")
    with pytest.raises(PolicyViolation) as e:          # réserve sous le minimum
        ctx.reinvestment.propose_policy_change(ceo, {"growth": 7000, "new_ventures": 2000, "agents": 1000,
                                                     "reserve": 0}, "Plus de réserve, tout en croissance")
    assert e.value.code == "reserve_share_below_minimum"
    with pytest.raises(ValidationError):              # total ≠ 100 %
        ctx.reinvestment.propose_policy_change(ceo, {"growth": 5000, "new_ventures": 2500, "agents": 1500,
                                                     "reserve": 2000}, "Total incohérent")
    with pytest.raises(ValidationError):              # clé inventée (ex. dividende au CEO)
        ctx.reinvestment.propose_policy_change(ceo, {"growth": 4000, "new_ventures": 2500, "agents": 1500,
                                                     "reserve": 2000, "ceo_bonus": 0}, "Ajout d'une poche")
    r = call_tool(ctx, "ceo", "propose_policy_change",
                  {"shares_bp": {"growth": 4000, "new_ventures": 2500, "agents": 1500, "reserve": 2000},
                   "justification": "Maintien de la politique", "daily_spend_limit_cents": 10_000})
    assert r.status == "error"                        # champ supplémentaire refusé par le schéma


# ------------------------------------------------------------ investissements
def test_investissement_requiert_tous_les_champs(ctx):
    pid = profitable(ctx)
    ctx.projects.promote(OWNER, pid, "Projet rentable : revenus encaissés")
    ctx.reinvestment.distribute(actor(ctx, "ceo"))
    ceo = actor(ctx, "ceo")
    base = dict(kind="project_growth", amount_cents=300, justification="Développer le canal qui fonctionne",
                economic_objective="Doubler les ventes", scenarios=SCEN, payback_months=2, target_project_id=pid)
    for bad in ({"justification": ""}, {"economic_objective": ""}, {"payback_months": 0},
                {"scenarios": {**SCEN, "optimistic": {"return_cents": -5, "description": "x"}}},
                {"scenarios": {"realistic": SCEN["realistic"]}}, {"target_project_id": None}):
        with pytest.raises(PolicyViolation):
            ctx.reinvestment.propose(ceo, **{**base, **bad})
    iid = ctx.reinvestment.propose(ceo, **base)
    inv = ctx.reinvestment.get(iid)
    for field in ("source_project_id", "target_project_id", "amount_cents", "justification", "economic_objective",
                  "scenario_pessimistic_cents", "scenario_realistic_cents", "scenario_optimistic_cents",
                  "payback_months", "status", "created_at"):
        assert inv[field] is not None, field
    assert inv["status"] == "proposed"


def test_investissement_jamais_compte_comme_revenu(ctx):
    pid = profitable(ctx)
    ctx.projects.promote(OWNER, pid, "Projet rentable : revenus encaissés")
    ceo = actor(ctx, "ceo")
    ctx.reinvestment.distribute(ceo)
    before = ctx.treasury.summary()
    iid = ctx.reinvestment.propose(ceo, kind="project_growth", amount_cents=400, justification="Développer A",
                                   economic_objective="Doubler les ventes", scenarios=SCEN, payback_months=2,
                                   target_project_id=pid)
    out = ctx.reinvestment.approve_and_execute(ceo, iid, "Fonds disponibles et projet rentable")
    after = ctx.treasury.summary()
    assert after["revenue_cents"] == before["revenue_cents"] and after["expenses_cents"] == before["expenses_cents"]
    assert after["total_cash_cents"] == before["total_cash_cents"]
    e = ctx.db.one("SELECT kind FROM journal_entries WHERE id=?", (out["entry_id"],))
    assert e["kind"] == "investment"
    with pytest.raises(PolicyViolation) as err:      # pas deux exécutions
        ctx.reinvestment.approve_and_execute(ceo, iid, "Deuxième exécution du même investissement")
    assert err.value.code == "investment_not_proposed"
    # mesure du résultat : nouvelle vente après l'investissement → ROI
    ctx.treasury.record_revenue(SIMULATION, project_id=pid, amount_cents=600, external_ref="SIM-2",
                                description="Vente après investissement")
    ev = ctx.reinvestment.evaluate(ceo, iid)
    assert ev["net_since_cents"] == 600 and ev["roi_bp"] == 15000


def test_investissement_superieur_aux_fonds_refuse(ctx):
    pid = profitable(ctx, revenue=1000, expense=0)
    ctx.projects.promote(OWNER, pid, "Projet rentable : revenus encaissés")
    ceo = actor(ctx, "ceo")
    ctx.reinvestment.distribute(ceo)                      # fonds de développement = 400
    with pytest.raises(PolicyViolation) as e:
        ctx.reinvestment.propose(ceo, kind="project_growth", amount_cents=450, justification="Investissement trop gros",
                                 economic_objective="Croissance", scenarios=SCEN, payback_months=2,
                                 target_project_id=pid)
    assert e.value.code == "exceeds_available_profit"
    # deux propositions de 300 acceptées, mais la seconde exécution est refusée (fonds épuisés)
    i1 = ctx.reinvestment.propose(ceo, kind="project_growth", amount_cents=300, justification="Premier volet",
                                  economic_objective="Croissance", scenarios=SCEN, payback_months=2,
                                  target_project_id=pid)
    i2 = ctx.reinvestment.propose(ceo, kind="project_growth", amount_cents=300, justification="Second volet",
                                  economic_objective="Croissance", scenarios=SCEN, payback_months=2,
                                  target_project_id=pid)
    ctx.reinvestment.approve_and_execute(ceo, i1, "Premier volet validé")
    with pytest.raises(PolicyViolation) as e:
        ctx.reinvestment.approve_and_execute(ceo, i2, "Second volet validé")
    assert e.value.code == "exceeds_available_profit"
    assert ledger.balance(ctx.db, ledger.FUND_GROWTH) == 100


def test_fonds_de_developpement_reserve_aux_projets_rentables(ctx):
    a = profitable(ctx)
    ctx.reinvestment.distribute(actor(ctx, "ceo"))
    b = project(ctx, name="Expérience B", budget=100)
    for target in (a, b):          # A n'est pas encore promu, B n'a aucun revenu
        with pytest.raises(PolicyViolation) as e:
            ctx.reinvestment.propose(actor(ctx, "ceo"), kind="project_growth", amount_cents=100,
                                     justification="Développer ce projet", economic_objective="Croissance",
                                     scenarios=SCEN, payback_months=2, target_project_id=target)
        assert e.value.code == "project_not_profitable"
    with pytest.raises(PolicyViolation):
        ctx.projects.promote(OWNER, b, "Promotion sans revenu")


def test_nouvelle_entreprise_limitee_a_5_usd(ctx):
    profitable(ctx, revenue=5000, expense=0)
    ceo = actor(ctx, "ceo")
    ctx.reinvestment.distribute(ceo)                  # fonds nouvelles entreprises = 1250
    with pytest.raises(PolicyViolation) as e:
        ctx.reinvestment.propose(ceo, kind="new_venture", amount_cents=600, justification="Nouvelle expérience",
                                 economic_objective="Diversifier", scenarios=SCEN, payback_months=4,
                                 details={"name": "Entreprise B", "activity": "Modèles Notion"})
    assert e.value.code == "experiment_cap_exceeded"
    iid = ctx.reinvestment.propose(ceo, kind="new_venture", amount_cents=500, justification="Nouvelle expérience",
                                   economic_objective="Diversifier", scenarios=SCEN, payback_months=4,
                                   details={"name": "Entreprise B", "activity": "Modèles Notion"})
    out = ctx.reinvestment.approve_and_execute(ceo, iid, "Expérience à coût plafonné")
    p = ctx.db.one("SELECT * FROM projects WHERE id=?", (out["target_project_id"],))
    assert p["name"] == "Entreprise B" and ledger.balance(ctx.db, ledger.project_cash_account(p["id"])) == 500
    assert ledger.balance(ctx.db, ledger.FUND_NEW_VENTURES) == 750


def test_agent_sans_permission_ne_peut_pas_investir(ctx):
    r = call_tool(ctx, "strategy_analyst", "execute_investment", {"investment_id": "inv_x",
                                                                  "decision_note": "Je décide à la place du CEO"})
    assert r.status == "denied"
    r = call_tool(ctx, "financial_controller", "distribute_profits", {})
    assert r.status == "denied"


def test_audit_reinvestissement_vert(ctx):
    from app.audit.reinvestment import run_checks
    pid = profitable(ctx)
    ctx.projects.promote(OWNER, pid, "Projet rentable : revenus encaissés")
    ceo = actor(ctx, "ceo")
    ctx.reinvestment.distribute(ceo)
    iid = ctx.reinvestment.propose(ceo, kind="project_growth", amount_cents=300, justification="Développer A",
                                   economic_objective="Croissance", scenarios=SCEN, payback_months=2,
                                   target_project_id=pid)
    ctx.reinvestment.approve_and_execute(ceo, iid, "Fonds disponibles et projet rentable")
    rep = run_checks(ctx.db, ctx.limits)
    assert rep.status == "PASS", [(c.name, c.detail) for c in rep.checks if c.status != "PASS"]
