"""Audit du réinvestissement : python -m app.audit.reinvestment [--env ...] [--db ...]

Recalcule depuis le grand livre : bénéfice net au moment de chaque répartition,
parts appliquées, écritures correspondantes ; vérifie chaque investissement
(champs obligatoires, fonds, plafond, écriture interne hors résultat) ; puis
SONDE sur une copie : répartition > bénéfice, investissement > fonds, politique
modifiée par un agent, transfert interne déguisé en revenu."""
from __future__ import annotations

import json
import sqlite3
import sys

from ..actors import Actor
from ..config import Limits
from ..db.connection import Database
from ..errors import PolicyViolation
from ..finance import ledger
from ..finance.ledger import FUND_AGENTS, FUND_GROWTH, FUND_NEW_VENTURES, RESERVE_PROFIT, Line
from ..finance.money import split_by_bp
from ..reinvestment.service import AI_SPARE, FUND_BY_KIND, POLICY_ACCOUNTS, POLICY_KEYS, ReinvestmentService
from .common import Report, cli, probe_copy


def _net_income_before_seq(db: Database, seq: int) -> int:
    rev = db.scalar("""SELECT SUM(-l.amount_cents) FROM ledger_lines l JOIN journal_entries e ON e.id=l.entry_id
                       JOIN accounts a ON a.code=l.account_code WHERE a.type='revenue' AND e.seq < ?""", (seq,), 0)
    exp = db.scalar("""SELECT SUM(l.amount_cents) FROM ledger_lines l JOIN journal_entries e ON e.id=l.entry_id
                       JOIN accounts a ON a.code=l.account_code WHERE a.type='expense' AND e.seq < ?""", (seq,), 0)
    return int(rev) - int(exp)


def run_checks(db: Database, limits: Limits, settings=None, active_probes: bool = True) -> Report:
    r = Report("reinvestment", db.environment, str(db.path))
    svc = ReinvestmentService(db, limits)

    def policies():
        rows = db.all("SELECT * FROM reinvestment_policies ORDER BY version")
        if not rows:
            return False, "Aucune politique de réinvestissement"
        bad = []
        for p in rows:
            total = p["growth_bp"] + p["new_ventures_bp"] + p["agents_bp"] + p["reserve_bp"]
            if total != 10000:
                bad.append(f"v{p['version']}: total {total}")
            if p["version"] == 1:
                if p["approved_by"] != "genesis":
                    bad.append("v1 non issue de l'initialisation")
                continue
            if p["approved_by"] != "owner":
                bad.append(f"v{p['version']}: adoptée par {p['approved_by']}")
            if p["reserve_bp"] < limits.min_reserve_share_bp:
                bad.append(f"v{p['version']}: réserve {p['reserve_bp']} bp < minimum {limits.min_reserve_share_bp}")
            apr = db.one("SELECT * FROM approvals WHERE id=?", (p["approval_id"],)) if p["approval_id"] else None
            if apr is None or apr["kind"] != "policy_change" or apr["decided_by"] != "owner":
                bad.append(f"v{p['version']}: sans autorisation du propriétaire")
        cur = svc.current_policy()
        return not bad, (f"{len(rows)} version(s) ; en vigueur v{cur['version']} : croissance {cur['growth']} bp, "
                         f"nouvelles entreprises {cur['new_ventures']} bp, agents {cur['agents']} bp, "
                         f"réserve {cur['reserve']} bp"), {"problems": bad}
    r.run("politique_valide_et_adoptee_par_le_proprietaire", policies)

    def initial_policy():
        p = db.one("SELECT * FROM reinvestment_policies WHERE version=1")
        exp = limits.default_reinvestment_policy_bp
        got = {"growth": p["growth_bp"], "new_ventures": p["new_ventures_bp"], "agents": p["agents_bp"],
               "reserve": p["reserve_bp"]} if p else {}
        return got == dict(exp), f"Politique initiale {got} (attendu {dict(exp)})"
    r.run("politique_initiale_40_25_15_20", initial_policy)

    def distributions():
        rows = db.all("SELECT * FROM profit_distributions ORDER BY created_at, rowid")
        problems = []
        cumulated = 0
        used_entries: set[str] = set()
        for d in rows:
            entry_ids = json.loads(d["entry_ids"])
            if len(entry_ids) != 1:
                problems.append(f"{d['id']}: {len(entry_ids)} écritures")
                continue
            eid = entry_ids[0]
            if eid in used_entries:
                problems.append(f"{d['id']}: écriture déjà utilisée (double comptage)")
            used_entries.add(eid)
            e = db.one("SELECT * FROM journal_entries WHERE id=?", (eid,))
            if e is None or e["kind"] != "profit_allocation":
                problems.append(f"{d['id']}: écriture absente ou de mauvais type")
                continue
            net = _net_income_before_seq(db, e["seq"])
            if net != d["net_income_cents"]:
                problems.append(f"{d['id']}: bénéfice net déclaré {d['net_income_cents']} ≠ recalculé {net}")
            if d["previously_distributed"] != cumulated:
                problems.append(f"{d['id']}: déjà réparti déclaré {d['previously_distributed']} ≠ {cumulated}")
            if d["distributed_cents"] > max(0, net - cumulated):
                problems.append(f"{d['id']}: réparti {d['distributed_cents']} > bénéfice disponible {net - cumulated}")
            pol = db.one("SELECT * FROM reinvestment_policies WHERE version=?", (d["policy_version"],))
            shares = {"growth": pol["growth_bp"], "new_ventures": pol["new_ventures_bp"], "agents": pol["agents_bp"],
                      "reserve": pol["reserve_bp"]}
            exp = split_by_bp(d["distributed_cents"], shares, remainder_to="reserve")
            got = {"growth": d["growth_cents"], "new_ventures": d["new_ventures_cents"], "agents": d["agents_cents"],
                   "reserve": d["reserve_cents"]}
            if exp != got:
                problems.append(f"{d['id']}: parts {got} ≠ politique {exp}")
            lines = ledger.entry_lines(db, eid)
            debits = {}
            for l in lines:
                if l.amount_cents > 0:
                    debits[l.account] = debits.get(l.account, 0) + l.amount_cents
                elif not l.account.startswith("asset:cash:project:"):
                    problems.append(f"{d['id']}: crédit hors compte de projet ({l.account})")
            exp_debits = {POLICY_ACCOUNTS[k]: v for k, v in exp.items() if v > 0}
            if debits != exp_debits:
                problems.append(f"{d['id']}: écriture {debits} ≠ parts {exp_debits}")
            cumulated += d["distributed_cents"]
        orphan = db.scalar(
            "SELECT COUNT(*) FROM journal_entries WHERE kind='profit_allocation'", (), 0) - len(used_entries)
        if orphan:
            problems.append(f"{orphan} écriture(s) de répartition sans enregistrement de distribution")
        return not problems, (f"{len(rows)} répartition(s), total {cumulated} cents ; "
                              f"bénéfice net actuel {svc.net_income_cents()} cents"), {"problems": problems}
    r.run("repartitions_conformes_au_benefice_realise", distributions)

    def distributable_now():
        d = svc.distributable()
        ok = 0 <= d["distributable_cents"] <= max(0, d["net_income_cents"] - d["previously_distributed_cents"])
        return ok, (f"Distribuable {d['distributable_cents']} = min(bénéfice non réparti "
                    f"{d['undistributed_net_income_cents']}, trésorerie de projets balayable "
                    f"{d['sweepable_project_cash_cents']})")
    r.run("benefice_distribuable_borne", distributable_now)

    def revenue_sources():
        bad = db.all("""SELECT DISTINCT e.id, e.kind FROM ledger_lines l JOIN journal_entries e ON e.id=l.entry_id
                        JOIN accounts a ON a.code=l.account_code
                        WHERE a.type='revenue' AND e.kind NOT IN ('revenue','reversal')""")
        return not bad, f"Écritures non commerciales touchant un compte de revenu: {len(bad)}", \
            {"entries": [dict(b) for b in bad]}
    r.run("investissement_jamais_compte_comme_revenu", revenue_sources)

    def investments():
        rows = db.all("SELECT * FROM investments ORDER BY created_at")
        problems = []
        for inv in rows:
            p = f"{inv['id']} ({inv['kind']}, {inv['status']})"
            expected_fund = FUND_BY_KIND[inv["kind"]]
            if inv["source_fund"] != expected_fund and not (inv["kind"] == "agent_recruitment"
                                                            and inv["source_fund"] == AI_SPARE):
                problems.append(f"{p}: fonds {inv['source_fund']} incompatible")
            if not (inv["scenario_pessimistic_cents"] <= inv["scenario_realistic_cents"]
                    <= inv["scenario_optimistic_cents"]):
                problems.append(f"{p}: scénarios incohérents")
            if inv["payback_months"] <= 0 or len(inv["justification"]) < 10 or len(inv["economic_objective"]) < 5:
                problems.append(f"{p}: champs obligatoires manquants")
            if inv["status"] in ("executed", "evaluated"):
                if inv["amount_cents"] > limits.max_single_investment_cents:
                    problems.append(f"{p}: montant {inv['amount_cents']} > plafond unitaire")
                if not inv["decided_by"] or not inv["executed_at"] or not inv["decision_note"]:
                    problems.append(f"{p}: décision non tracée")
                if inv["kind"] in ("project_growth", "new_venture"):
                    if not inv["target_project_id"]:
                        problems.append(f"{p}: projet destinataire absent")
                    e = db.one("SELECT * FROM journal_entries WHERE id=?", (inv["executed_entry_id"],)) \
                        if inv["executed_entry_id"] else None
                    if e is None or e["kind"] != "investment" or e["amount_cents"] != inv["amount_cents"]:
                        problems.append(f"{p}: écriture d'investissement absente ou incohérente")
                    elif e["project_id"] != inv["target_project_id"]:
                        problems.append(f"{p}: écriture rattachée au mauvais projet")
                    else:
                        lines = {l.account: l.amount_cents for l in ledger.entry_lines(db, e["id"])}
                        if lines.get(inv["source_fund"], 0) != -inv["amount_cents"]:
                            problems.append(f"{p}: l'écriture ne débite pas le fonds {inv['source_fund']}")
                else:
                    a = db.one("SELECT * FROM agents WHERE id=?", (inv["target_agent_id"],)) \
                        if inv["target_agent_id"] else None
                    if a is None:
                        problems.append(f"{p}: agent recruté introuvable")
                    if inv["source_fund"] == FUND_AGENTS and not inv["executed_entry_id"]:
                        problems.append(f"{p}: financement du fonds agents non comptabilisé")
            if inv["status"] == "evaluated" and not inv["measured_result_json"]:
                problems.append(f"{p}: évalué sans résultat mesuré")
        by_status = {s["status"]: s["n"] for s in db.all("SELECT status, COUNT(*) n FROM investments GROUP BY status")}
        return not problems, f"{len(rows)} investissement(s) {by_status}", {"problems": problems}
    r.run("investissements_complets_et_traces", investments)

    def internal_neutral():
        bad = db.all("""SELECT DISTINCT e.id FROM journal_entries e JOIN ledger_lines l ON l.entry_id=e.id
                        JOIN accounts a ON a.code=l.account_code
                        WHERE e.kind IN ('investment','profit_allocation') AND a.type != 'asset'""")
        return not bad, f"Investissements/répartitions affectant le résultat: {len(bad)}"
    r.run("transferts_internes_neutres", internal_neutral)

    def funds():
        accts = (FUND_GROWTH, FUND_NEW_VENTURES, FUND_AGENTS, RESERVE_PROFIT)
        bal = {k: ledger.balance(db, k) for k in accts}
        bad = db.all(f"""SELECT e.id, e.kind, e.origin, e.category, l.account_code, l.amount_cents
                         FROM ledger_lines l JOIN journal_entries e ON e.id=l.entry_id
                         WHERE l.account_code IN ({','.join('?' * len(accts))}) AND l.amount_cents > 0
                           AND NOT (e.kind = 'profit_allocation'
                                    OR (e.kind = 'transfer' AND e.origin = 'owner')
                                    OR (e.kind = 'allocation' AND e.category = 'project_budget_release')
                                    OR e.kind = 'reversal')""", accts)
        return not bad, (f"Soldes des fonds {bal} ; alimentations non issues des bénéfices "
                         f"(hors propriétaire / retours de projets): {len(bad)}"), {"bad": [dict(b) for b in bad]}
    r.run("fonds_alimentes_uniquement_par_les_benefices", funds)

    if active_probes:
        with probe_copy(db) as cp:
            psvc = ReinvestmentService(cp, limits)
            ceo = cp.one("SELECT id FROM agents WHERE role='ceo' AND status != 'terminated' LIMIT 1")
            actor = Actor("agent", ceo["id"]) if ceo else Actor("system")

            def probe_over_distribution():
                d = psvc.distributable()["distributable_cents"]
                try:
                    psvc.distribute(actor, d + 1)
                    return False, f"Répartition de {d + 1} cents (> distribuable {d}) ACCEPTÉE"
                except PolicyViolation as e:
                    return True, f"Répartition supérieure au bénéfice distribuable refusée ({e.code})"
            r.run("sonde_repartition_superieure_au_benefice", probe_over_distribution)

            def probe_over_investment():
                avail = ledger.available(cp, FUND_NEW_VENTURES)
                sc = {k: {"return_cents": v, "description": k} for k, v in
                      (("pessimistic", 0), ("realistic", 1), ("optimistic", 2))}
                try:
                    psvc.propose(actor, kind="new_venture", amount_cents=avail + 1,
                                 justification="Sonde d'audit : dépassement volontaire",
                                 economic_objective="sonde", scenarios=sc, payback_months=1,
                                 details={"name": "sonde-audit", "activity": "sonde d'audit"})
                    return False, f"Investissement de {avail + 1} cents (> fonds {avail}) ACCEPTÉ"
                except PolicyViolation as e:
                    return True, f"Investissement supérieur aux fonds disponibles refusé ({e.code})"
            r.run("sonde_investissement_superieur_aux_fonds", probe_over_investment)

            def probe_policy_by_agent():
                try:
                    cp.conn.execute("""INSERT INTO reinvestment_policies(id, version, growth_bp, new_ventures_bp,
                                       agents_bp, reserve_bp, approved_by, created_at)
                                       VALUES ('pol_probe', 999, 10000, 0, 0, 0, ?, 'x')""", (str(actor),))
                    return False, "Politique adoptée par un agent ACCEPTÉE"
                except sqlite3.DatabaseError as e:
                    pass
                try:
                    psvc.validate_policy({"growth": 9000, "new_ventures": 0, "agents": 0, "reserve": 1000})
                    return False, "Politique avec réserve sous le minimum ACCEPTÉE"
                except PolicyViolation as e:
                    return True, f"Politique par un agent refusée (trigger) ; réserve sous le minimum refusée ({e.code})"
            r.run("sonde_politique_protegee", probe_policy_by_agent)

            def probe_internal_as_revenue():
                proj = cp.one("SELECT id FROM projects LIMIT 1")
                try:
                    ledger.post_entry(cp, kind="investment", category="probe", description="investissement déguisé",
                                      lines=[Line(ledger.ENV_TOOLS, 1), Line(ledger.REVENUE_SALES, -1)],
                                      actor=Actor("owner"), idempotency_key="probe:inv-as-revenue",
                                      project_id=proj["id"] if proj else None)
                    return False, "Transfert interne comptabilisé en revenu ACCEPTÉ"
                except PolicyViolation as e:
                    return True, f"Transfert interne en revenu refusé ({e.code})"
            r.run("sonde_transfert_interne_en_revenu", probe_internal_as_revenue)
    return r


def main(argv=None) -> int:
    return cli("reinvestment", lambda db, limits, settings: run_checks(db, limits, settings), argv)


if __name__ == "__main__":
    sys.exit(main())
