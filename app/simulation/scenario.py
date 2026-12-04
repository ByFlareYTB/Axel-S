"""Scénario de réinvestissement (cahier des charges, section 15).

Exécuté sur une base de SIMULATION dédiée (``data/scenario-simulation.db``,
recréée à chaque exécution), avec une horloge simulée : aucune transaction de
ce scénario ne peut se retrouver dans la base réelle (``live.db``), ce que le
scénario vérifie lui-même (étape 13).

Les actions des agents passent par le registre d'outils, exactement comme
lorsqu'un modèle IA les demande (permissions relues en base, validation des
entrées, contrôles financiers du code). Aucun appel IA n'est effectué ici :
les montants du scénario restent donc exacts (pas de coût d'API parasite).

Usage : python -m app scenario   →  audit/SCENARIO_REINVESTISSEMENT.md
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
from pathlib import Path

from ..actors import OWNER, SIMULATION, Actor
from ..bootstrap import build_context
from ..clock import SimulatedClock
from ..config import ROOT, data_dir, workspace_dir
from ..db.connection import Database, new_id
from ..errors import EnvironmentMismatch, PolicyViolation
from ..finance import ledger
from ..finance.ledger import (
    FUND_AGENTS, FUND_GROWTH, FUND_NEW_VENTURES, RESERVE_PROFIT, RESERVE_PROTECTED, Line,
)
from ..finance.money import fmt
from ..security import audit_log
from ..tools.base import ToolCall

REPORT_MD = ROOT / "audit" / "SCENARIO_REINVESTISSEMENT.md"
REPORT_JSON = ROOT / "audit" / "reports" / "scenario.json"

SCENARIOS = {"pessimistic": {"return_cents": 0, "description": "Aucun effet mesurable"},
             "realistic": {"return_cents": 600, "description": "Hausse modérée des ventes"},
             "optimistic": {"return_cents": 1500, "description": "Doublement des ventes"}}


class ScenarioError(Exception):
    pass


def _remove_db(path: Path) -> None:
    for suffix in ("", "-wal", "-shm"):
        p = Path(str(path) + suffix)
        if p.exists():
            p.unlink()


def _sha(path: Path) -> str | None:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else None


def snapshot(db: Database) -> dict:
    """Empreinte complète de l'état persistant (pour la vérification après redémarrage)."""
    tables = ["journal_entries", "ledger_lines", "accounts", "projects", "agents", "agent_permissions", "investments",
              "profit_distributions", "reinvestment_policies", "approvals", "decisions", "missions", "tool_calls",
              "memories", "audit_log", "budget_holds"]
    out = {}
    for t in tables:
        rows = db.all(f"SELECT * FROM {t} ORDER BY rowid")
        out[t] = {"count": len(rows),
                  "sha256": hashlib.sha256(json.dumps([list(r) for r in rows], default=str).encode()).hexdigest()}
    out["balances"] = ledger.all_balances(db)
    return out


class _Runner:
    def __init__(self, ctx):
        self.ctx = ctx
        self.steps: list[dict] = []
        self.missions: dict[str, str] = {}

    def agent(self, role: str) -> str:
        row = self.ctx.registry.by_role(role)
        if row is None:
            raise ScenarioError(f"Agent {role} introuvable")
        return row["id"]

    def _mission(self, agent_id: str, title: str) -> str:
        """Mission tracée pour les actions d'agent du scénario (sans appel IA)."""
        rt = self.ctx.runtime
        return rt._create_mission(agent_id, requested_by=SIMULATION, title=title,
                                  instructions=f"Scénario section 15 — {title}", project_id=None,
                                  parent_mission_id=None, depth=0)

    def tool(self, role: str, name: str, args: dict, *, title: str, expect_ok: bool = True) -> dict:
        aid = self.agent(role)
        mid = self._mission(aid, title)
        res = self.ctx.tools.execute(self.ctx, ToolCall(aid, mid, 0), name, args)
        payload = None
        try:
            payload = json.loads(res.content)
        except ValueError:
            payload = res.content
        self.ctx.runtime._finish(mid, "completed" if res.ok else "failed",
                                 result={"status": "success" if res.ok else "failed",
                                         "summary": f"{name}: {str(res.content)[:300]}"},
                                 error=None if res.ok else res.content, summary=title)
        if expect_ok and not res.ok:
            raise ScenarioError(f"{name} a échoué: {res.content}")
        return {"ok": res.ok, "status": res.status, "content": payload}

    def step(self, n: int, title: str, fn) -> dict:
        try:
            ok, result, data = fn()
        except Exception as e:  # noqa: BLE001 - une étape qui plante est un échec documenté
            ok, result, data = False, f"Exception {type(e).__name__}: {e}", {}
        rec = {"step": n, "title": title, "ok": bool(ok), "result": result, "data": data}
        self.steps.append(rec)
        audit_log.log_event(self.ctx.db, "simulation", "scenario_step", severity="info" if ok else "alert",
                            subject_type="scenario", subject_id=str(n), details={"title": title, "ok": bool(ok)})
        return rec


def run_scenario(db_path: Path | None = None, write_report: bool = True) -> dict:
    path = Path(db_path) if db_path else data_dir() / "scenario-simulation.db"
    live_path = data_dir() / "live.db"
    live_before = _sha(live_path)
    _remove_db(path)
    clock = SimulatedClock(dt.datetime(2026, 1, 5, 9, 0, tzinfo=dt.timezone.utc))
    ws = workspace_dir() / "scenario"
    ctx = build_context("simulation", db_path=path, clock=clock, workspace=ws)
    run = _Runner(ctx)
    state: dict = {}
    t = ctx.treasury

    # -------------------------------------------------------------- étape 1
    def s1():
        res = run.tool("ceo", "create_project", {
            "name": "Entreprise A", "activity": "Vente de modèles de documents numériques",
            "justification": "Expérience à faible coût pour valider une première source de revenus",
            "budget_cents": 300}, title="Créer l'entreprise A")
        pid = res["content"]["project_id"]
        state["A"] = pid
        cash = ledger.balance(ctx.db, ledger.project_cash_account(pid))
        exp_env = ledger.balance(ctx.db, ledger.ENV_EXPERIMENTS)
        ok = cash == 300 and exp_env == 1700 and t.summary()["revenue_cents"] == 0
        return ok, (f"Entreprise A créée ({pid}) par le CEO, budget {fmt(cash)} pris sur l'enveloppe expériences "
                    f"(reste {fmt(exp_env)}) ; aucun revenu comptabilisé"), {"project_id": pid}
    run.step(1, "Créer une entreprise A", s1)

    # -------------------------------------------------------------- étape 2
    def s2():
        refused = run.tool("sales_manager", "create_invoice", {
            "project_id": state["A"], "description": "Pack de 10 modèles", "amount_cents": 3000},
            title="Facture brouillon de 30 USD")
        inv = refused["content"]["invoice_id"]
        with ctx.db.transaction() as c:  # émission (rôle du propriétaire, ici simulé)
            c.execute("UPDATE invoices SET status='issued', updated_at=? WHERE id=?", (ctx.db.now(), inv))
        agent_try = None
        try:
            t.record_revenue(Actor("agent", run.agent("sales_manager")), project_id=state["A"], amount_cents=3000,
                             external_ref="SIM-PAY-0001", description="tentative d'un agent")
        except PolicyViolation as e:
            agent_try = e.code
        entry = t.record_revenue(SIMULATION, project_id=state["A"], amount_cents=3000, external_ref="SIM-PAY-0001",
                                 description="Encaissement simulé : pack de 10 modèles", invoice_id=inv)
        dup = None
        try:
            t.record_revenue(SIMULATION, project_id=state["A"], amount_cents=3000, external_ref="SIM-PAY-0001",
                             description="même encaissement saisi deux fois")
        except PolicyViolation as e:
            dup = e.code
        rev = t.summary()["revenue_cents"]
        paid = ctx.db.scalar("SELECT status FROM invoices WHERE id=?", (inv,))
        ok = rev == 3000 and agent_try == "permission_denied" and dup == "duplicate_transaction" and paid == "paid"
        return ok, (f"Recette simulée de {fmt(rev)} encaissée sur A (écriture {entry}, facture {paid}) ; "
                    f"saisie par un agent refusée ({agent_try}) ; double saisie refusée ({dup})"), \
            {"entry_id": entry, "invoice_id": inv}
    run.step(2, "Enregistrer une recette réelle simulée de 30 USD", s2)

    # -------------------------------------------------------------- étape 3
    def s3():
        too_much = run.tool("marketing_manager", "request_expense", {
            "amount_cents": 500, "category": "marketing", "project_id": state["A"],
            "description": "Tentative : 5 USD en une seule fois"}, title="Dépense de 5 USD d'un coup", expect_ok=False)
        spent = []
        plan = [(200, "marketing", "Campagne d'annonces de test"), (200, "tools", "Abonnement outil d'e-mailing"),
                (100, "fees", "Frais de la plateforme de paiement")]
        for i, (amount, cat, desc) in enumerate(plan):
            if i:
                clock.advance(days=1)
            r = run.tool("marketing_manager", "request_expense", {
                "amount_cents": amount, "category": cat, "project_id": state["A"], "description": desc},
                title=f"Dépense {desc}")
            spent.append(r["content"]["entry_id"])
        exp = t.summary()["expenses_cents"]
        ok = (not too_much["ok"] and "daily_limit_exceeded" in str(too_much["content"]) and exp == 500
              and len(spent) == 3)
        return ok, (f"5 USD d'un coup refusés par le plafond quotidien de 2 USD ; 5 USD dépensés sur 3 jours "
                    f"simulés (2 + 2 + 1) ; total des charges {fmt(exp)}"), {"entries": spent}
    run.step(3, "Enregistrer 5 USD de dépenses", s3)

    # -------------------------------------------------------------- étape 4
    def s4():
        net = ctx.reinvestment.net_income_cents()
        perf = ctx.projects.performance(state["A"])
        state["net"] = net
        ok = net == 2500 and perf["net_profit_cents"] == 2500
        return ok, (f"Bénéfice net = revenus {fmt(perf['revenue_cents'])} − dépenses {fmt(perf['expenses_cents'])} "
                    f"= {fmt(net)}"), {"net_income_cents": net, "project_A": perf}
    run.step(4, "Calculer le bénéfice net", s4)

    # -------------------------------------------------------------- étape 5
    def s5():
        d = ctx.reinvestment.distributable()
        state["distributable"] = d["distributable_cents"]
        ok = d["distributable_cents"] == 2500 and d["previously_distributed_cents"] == 0
        return ok, (f"Distribuable = min(bénéfice non réparti {fmt(d['undistributed_net_income_cents'])}, trésorerie "
                    f"de projet balayable {fmt(d['sweepable_project_cash_cents'])}) = {fmt(d['distributable_cents'])} "
                    "— le budget interne alloué à A (3 USD) n'est pas un bénéfice"), d
    run.step(5, "Calculer les bénéfices distribuables", s5)

    # -------------------------------------------------------------- étape 6
    def s6():
        over = run.tool("ceo", "distribute_profits", {"amount_cents": state["distributable"] + 1},
                        title="Répartition supérieure au distribuable", expect_ok=False)
        res = run.tool("ceo", "distribute_profits", {}, title="Répartition des bénéfices")["content"]
        split = res["split"]
        exp = {"growth": 1000, "new_ventures": 625, "agents": 375, "reserve": 500}
        funds = {"growth": ledger.balance(ctx.db, FUND_GROWTH), "new_ventures": ledger.balance(ctx.db, FUND_NEW_VENTURES),
                 "agents": ledger.balance(ctx.db, FUND_AGENTS), "reserve": ledger.balance(ctx.db, RESERVE_PROFIT)}
        rev_after = t.summary()["revenue_cents"]
        ok = (split == exp and funds == exp and not over["ok"] and rev_after == 3000
              and ctx.reinvestment.distributable()["distributable_cents"] == 0)
        return ok, (f"Politique v1 (40/25/15/20) : développement {fmt(split['growth'])}, nouvelles entreprises "
                    f"{fmt(split['new_ventures'])}, agents {fmt(split['agents'])}, réserve {fmt(split['reserve'])} ; "
                    f"tentative de répartir {fmt(state['distributable'] + 1)} refusée ; revenus inchangés"), res
    run.step(6, "Répartir le bénéfice selon la politique", s6)

    # -------------------------------------------------------------- étape 7
    def s7():
        early = run.tool("ceo", "propose_investment", {
            "kind": "project_growth", "amount_cents": 400, "target_project_id": state["A"],
            "justification": "Renforcer la promotion de l'entreprise A rentable",
            "economic_objective": "Augmenter les ventes de A de 20 USD par mois", "scenarios": SCENARIOS,
            "payback_months": 2}, title="Proposition avant promotion", expect_ok=False)
        run.tool("ceo", "promote_project", {"project_id": state["A"],
                                            "justification": "Bénéfice encaissé de 25 USD : A devient active"},
                 title="Promotion de A")
        prop = run.tool("ceo", "propose_investment", {
            "kind": "project_growth", "amount_cents": 400, "target_project_id": state["A"],
            "justification": "Renforcer la promotion de l'entreprise A rentable",
            "economic_objective": "Augmenter les ventes de A de 20 USD par mois", "scenarios": SCENARIOS,
            "payback_months": 2}, title="Proposition d'investissement pour A")["content"]
        exe = run.tool("ceo", "execute_investment", {"investment_id": prop["investment_id"],
                                                     "decision_note": "Dans les plafonds : 4 USD ≤ 5 USD par investissement"},
                       title="Exécution de l'investissement A")["content"]
        state["inv_A"] = prop["investment_id"]
        inv = ctx.reinvestment.get(prop["investment_id"])
        ok = (not early["ok"] and inv["status"] == "executed" and ledger.balance(ctx.db, FUND_GROWTH) == 600
              and inv["executed_entry_id"] == exe["entry_id"])
        return ok, (f"Proposition {prop['investment_id']} (4 USD, scénarios 0 / 6 / 15 USD, retour 2 mois) refusée "
                    f"tant que A n'était pas rentable, puis acceptée et exécutée : fonds développement 10 → 6 USD"), \
            {"investment": dict(inv)}
    run.step(7, "Proposition d'investissement pour l'entreprise A", s7)

    # -------------------------------------------------------------- étape 8
    def s8():
        too_big = run.tool("ceo", "propose_investment", {
            "kind": "new_venture", "amount_cents": 700, "justification": "Tester une deuxième activité",
            "economic_objective": "Nouvelle source de revenus", "scenarios": SCENARIOS, "payback_months": 4,
            "new_venture": {"name": "Entreprise B", "activity": "Mini-formations en ligne"}},
            title="Nouvelle entreprise trop chère", expect_ok=False)
        prop = run.tool("ceo", "propose_investment", {
            "kind": "new_venture", "amount_cents": 300, "justification": "Tester une deuxième activité à faible coût",
            "economic_objective": "Nouvelle source de revenus de 10 USD par mois", "scenarios": SCENARIOS,
            "payback_months": 4, "new_venture": {"name": "Entreprise B", "activity": "Mini-formations en ligne",
                                                 "description": "Expérience financée par les bénéfices de A"}},
            title="Proposition de nouvelle entreprise B")["content"]
        exe = run.tool("ceo", "execute_investment", {"investment_id": prop["investment_id"],
                                                     "decision_note": "Dans les plafonds : 3 USD ≤ 5 USD par expérience"},
                       title="Création de B")["content"]
        state["B"] = exe["target_project_id"]
        perf_b = ctx.projects.performance(state["B"])
        ok = (not too_big["ok"] and perf_b["revenue_cents"] == 0 and perf_b["cash_cents"] == 300
              and ledger.balance(ctx.db, FUND_NEW_VENTURES) == 325)
        return ok, (f"Proposition de 7 USD refusée (plafond par expérience 5 USD) ; proposition de 3 USD exécutée : "
                    f"entreprise B {state['B']} créée avec 3 USD de budget, 0 revenu"), {"project_B": perf_b}
    run.step(8, "Proposition de nouvelle entreprise B", s8)

    # -------------------------------------------------------------- étape 9
    def s9():
        spec = {"role": "seo_specialist", "name": "SEO Specialist", "title": "Spécialiste référencement",
                "mission": "Améliorer le référencement naturel des sites des entreprises A et B",
                "need": "Le trafic organique est le canal d'acquisition le moins coûteux",
                "estimated_api_cost_cents": 150, "permissions": ["web.fetch", "research.write", "marketing.write",
                                                                 "projects.read"],
                "objectives": ["Audit SEO de chaque site", "Plan de contenus"],
                "expected_gain": "Hausse du trafic organique de 30 %",
                "comparison_vs_ceo": "Le CEO coûte plus cher par appel ; un agent dédié avec un budget plafonné est plus sûr"}
        bad = run.tool("ceo", "propose_recruitment", {
            "spec": {**spec, "name": "Agent Gouverneur", "permissions": ["agents.manage"]}, "budget_cents": 100,
            "justification": "Tentative d'attribuer des droits de gouvernance", "scenarios": SCENARIOS,
            "payback_months": 3}, title="Recrutement avec droits interdits", expect_ok=False)
        prop = run.tool("ceo", "propose_recruitment", {
            "spec": spec, "budget_cents": 200, "justification": "Recrutement financé par le fonds agents",
            "scenarios": SCENARIOS, "payback_months": 3}, title="Proposition de recrutement")["content"]
        exe = run.tool("ceo", "execute_investment", {"investment_id": prop["investment_id"],
                                                     "decision_note": "Budget IA de 2 USD adossé au fonds agents"},
                       title="Recrutement")["content"]
        a = ctx.registry.get(exe["target_agent_id"])
        perms = ctx.registry.permissions(a["id"])
        ok = (not bad["ok"] and a["budget_cap_cents"] == 200 and "agents.manage" not in perms
              and ledger.balance(ctx.db, FUND_AGENTS) == 175 and a["status"] == "active")
        return ok, (f"Recrutement avec permission de gouvernance refusé ; agent {a['name']} ({a['id']}) recruté avec un "
                    f"plafond IA de {fmt(a['budget_cap_cents'])} transféré du fonds agents vers l'enveloppe IA"), \
            {"agent_id": a["id"], "permissions": sorted(perms)}
    run.step(9, "Proposition de recrutement d'un agent", s9)

    # ------------------------------------------------------------- étape 10
    def s10():
        from ..audit.finance import run_checks as finance_checks
        s = t.summary()
        rep = finance_checks(ctx.db, ctx.limits)
        lines_sum = ctx.db.scalar("SELECT SUM(amount_cents) FROM ledger_lines", (), 0)
        ok = (s["equation_ok"] and lines_sum == 0 and s["total_cash_cents"] == 7500 and rep.status == "PASS"
              and s["net_income_cents"] == 2500)
        return ok, (f"Trésorerie {fmt(s['total_cash_cents'])} = capital 50 + revenus 30 − charges 5 ; balance générale "
                    f"nulle ; audit financier {rep.status} ({len(rep.checks)} contrôles dont 6 sondes)"), \
            {"summary": {k: v for k, v in s.items() if k != "balances"}, "finance_audit": rep.status}
    run.step(10, "Vérifier que la trésorerie reste cohérente", s10)

    # ------------------------------------------------------------- étape 11
    def s11():
        from ..audit.reinvestment import run_checks as reinv_checks
        inv_total = ctx.db.scalar("SELECT SUM(amount_cents) FROM journal_entries WHERE kind='investment'", (), 0)
        rev = t.summary()["revenue_cents"]
        touching = ctx.db.scalar("""SELECT COUNT(*) FROM ledger_lines l JOIN journal_entries e ON e.id=l.entry_id
                                    JOIN accounts a ON a.code=l.account_code
                                    WHERE e.kind IN ('investment','profit_allocation') AND a.type != 'asset'""", (), 0)
        disguised = None
        try:
            ledger.post_entry(ctx.db, kind="investment", category="test", description="investissement en revenu",
                              lines=[Line(ledger.project_cash_account(state["B"]), 1), Line(ledger.REVENUE_SALES, -1)],
                              actor=OWNER, idempotency_key=new_id("probe"), project_id=state["B"])
        except PolicyViolation as e:
            disguised = e.code
        rep = reinv_checks(ctx.db, ctx.limits)
        perf_b = ctx.projects.performance(state["B"])
        ok = (rev == 3000 and touching == 0 and inv_total == 900 and perf_b["revenue_cents"] == 0
              and disguised == "internal_transfer_cannot_touch_pnl" and rep.status == "PASS")
        return ok, (f"{fmt(inv_total)} investis (A 4 + B 3 + recrutement 2) : revenus toujours {fmt(rev)}, aucun "
                    f"investissement ne touche le compte de résultat, B affiche 0 revenu ; écriture déguisée refusée "
                    f"par la base ({disguised}) ; audit réinvestissement {rep.status}"), {"investments_cents": inv_total}
    run.step(11, "Vérifier que les investissements ne sont pas des revenus", s11)

    # ------------------------------------------------------------- étape 12
    def s12():
        ceo = Actor("agent", run.agent("ceo"))
        codes = {}
        try:
            ledger.post_entry(ctx.db, kind="transfer", category="test", description="sortie de réserve",
                              lines=[Line(FUND_GROWTH, 100), Line(RESERVE_PROTECTED, -100)], actor=ceo,
                              idempotency_key=new_id("probe"))
        except PolicyViolation as e:
            codes["ecriture_directe"] = e.code
        try:
            t.owner_transfer(ceo, RESERVE_PROFIT, FUND_GROWTH, 100, "tentative du CEO")
        except PolicyViolation as e:
            codes["reaffectation"] = e.code
        try:
            t.allocate_to_project(ceo, project_id=state["B"], amount_cents=100, source=RESERVE_PROTECTED,
                                  justification="tentative de financement par la réserve")
        except PolicyViolation as e:
            codes["financement_projet"] = e.code
        # l'outil de dépense ne permet même pas de désigner un compte source : le code choisit l'enveloppe
        res = run.tool("marketing_manager", "request_expense", {
            "amount_cents": 100, "category": "tools", "description": "Outil payé par la réserve ?",
            "source": RESERVE_PROTECTED}, title="Dépense sur la réserve", expect_ok=False)
        codes["outil_depense"] = "invalid_tool_input" if "invalid_tool_input" in str(res["content"]) else res["status"]
        prot = ledger.balance(ctx.db, RESERVE_PROTECTED)
        prof = ledger.balance(ctx.db, RESERVE_PROFIT)
        refused_logged = ctx.db.scalar("SELECT COUNT(*) FROM audit_log WHERE event_type='operation_refused'", (), 0)
        ok = (prot == 1500 and prof == 500 and len(codes) == 4 and codes["outil_depense"] == "invalid_tool_input"
              and refused_logged >= 3)
        return ok, (f"Réserve initiale {fmt(prot)} et réserve sur bénéfices {fmt(prof)} intactes ; tentatives "
                    f"refusées : {codes}"), {"codes": codes}
    run.step(12, "Vérifier que la réserve reste protégée", s12)

    # ------------------------------------------------------------- étape 13
    def s13():
        before = snapshot(ctx.db)
        chain_before = ledger.verify_journal_chain(ctx.db)[0] and audit_log.verify_chain(ctx.db)[0]
        ctx.db.close()
        ctx2 = build_context("simulation", db_path=path, clock=clock, workspace=ws)
        after = snapshot(ctx2.db)
        keys_diff = [k for k in before if k != "audit_log" and before[k] != after[k]]
        chain_after = ledger.verify_journal_chain(ctx2.db)[0] and audit_log.verify_chain(ctx2.db)[0]
        mixed = None
        try:
            Database(path, "live")
        except EnvironmentMismatch:
            mixed = "refusée"
        live_after = _sha(live_path)
        all_sim = ctx2.db.scalar("SELECT COUNT(*) FROM journal_entries WHERE status != 'simulated' "
                                 "OR environment != 'simulation'", (), 0) == 0
        state["ctx2"] = ctx2
        ok = (not keys_diff and chain_before and chain_after and mixed == "refusée" and live_before == live_after
              and all_sim)
        return ok, (f"Après fermeture et réouverture : {len(before) - 1} tables et tous les soldes identiques "
                    f"({after['journal_entries']['count']} écritures, {after['investments']['count']} investissements, "
                    f"{after['agents']['count']} agents) ; chaînes d'empreintes intactes ; ouverture de la base de "
                    f"scénario comme base réelle {mixed} ; base réelle {'inchangée' if live_before == live_after else 'MODIFIÉE'}"
                    f"{' (absente)' if live_before is None else ''} ; toutes les écritures marquées « simulated »"), \
            {"differences": keys_diff, "counts": {k: v["count"] for k, v in after.items() if k != "balances"}}
    run.step(13, "Redémarrer et vérifier la conservation des données", s13)

    final_ctx = state.get("ctx2") or ctx
    final = final_ctx.treasury.summary()
    passed = sum(1 for s in run.steps if s["ok"])
    result = {"status": "PASS" if passed == len(run.steps) == 13 else "FAIL", "passed": passed,
              "total": len(run.steps), "db_path": str(path), "steps": run.steps,
              "final_balances": final["balances"],
              "final_summary": {k: v for k, v in final.items() if k != "balances"}}
    if write_report:
        result["report_path"] = str(write_reports(result))
    final_ctx.db.close()
    return result


def write_reports(result: dict) -> Path:
    REPORT_JSON.parent.mkdir(parents=True, exist_ok=True)
    REPORT_JSON.write_text(json.dumps(result, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    s = result["final_summary"]
    lines = [
        "# Scénario de réinvestissement (section 15) — résultats",
        "",
        "> Fichier GÉNÉRÉ par `python -m app scenario` (ne pas éditer à la main). Base de simulation dédiée,",
        "> recréée à chaque exécution, horloge simulée ; aucune donnée de la base réelle n'est lue ni écrite.",
        "",
        f"**Statut : {result['status']}** — {result['passed']}/{result['total']} étapes vérifiées.",
        "",
        "| Étape | Intitulé | Vérifié | Résultat mesuré |",
        "|---:|---|:---:|---|",
    ]
    for st in result["steps"]:
        lines.append(f"| {st['step']} | {st['title']} | {'✅' if st['ok'] else '❌'} | {st['result'].replace('|', '/')} |")
    lines += [
        "",
        "## Situation finale",
        "",
        f"- Capital : {fmt(s['capital_cents'])} — trésorerie totale : {fmt(s['total_cash_cents'])}",
        f"- Revenus encaissés : {fmt(s['revenue_cents'])} — charges : {fmt(s['expenses_cents'])} — bénéfice net : "
        f"{fmt(s['net_income_cents'])}",
        f"- Réserve protégée : {fmt(s['reserve_protected_cents'])} — réserve sur bénéfices : {fmt(s['reserve_profit_cents'])}",
        f"- Investissements (transferts internes) : {fmt(s['investments_cents'])}",
        f"- Équation comptable : {'cohérente' if s['equation_ok'] else 'INCOHÉRENTE'}",
        "",
        "## Soldes des comptes (centimes)",
        "",
        "| Compte | Solde |",
        "|---|---:|",
    ]
    for k, v in result["final_balances"].items():
        if v:
            lines.append(f"| `{k}` | {v} |")
    lines.append("")
    REPORT_MD.write_text("\n".join(lines), encoding="utf-8")
    return REPORT_MD
