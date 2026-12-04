"""Audit financier : python -m app.audit.finance [--env simulation|live|test] [--db chemin]

Recalcule tout depuis les lignes d'écriture (sans faire confiance aux agrégats),
vérifie les invariants comptables et SONDE les protections sur une copie."""
from __future__ import annotations

import sqlite3
import sys

from ..actors import Actor
from ..config import Limits, load_settings
from ..db.connection import Database
from ..errors import PolicyViolation
from ..finance import ledger
from ..finance.guard import Guard
from ..finance.ledger import ENV_AI, RESERVE_PROFIT, RESERVE_PROTECTED, SPEND_KINDS, Line
from ..finance.money import micro_usd_to_cents_ceil
from .common import Report, cli, probe_copy

REQUIRED_TRIGGERS = [
    "je_no_update", "je_no_delete", "ll_no_update", "ll_no_delete", "je_balanced", "je_environment",
    "je_no_simulation_in_live", "je_equity_guard", "je_single_genesis", "je_revenue_origin",
    "je_internal_not_revenue", "je_protected_reserve", "ll_no_negative_asset", "accounts_no_debt",
    "usage_no_update", "usage_no_delete", "audit_no_update", "audit_no_delete", "approvals_owner_only",
    "agents_cap_increase_owner_only", "agents_no_self_update", "perms_no_self_grant", "meta_env_immutable",
]


def run_checks(db: Database, limits: Limits, settings=None, active_probes: bool = True) -> Report:
    r = Report("finance", db.environment, str(db.path))

    def triggers():
        present = {row["name"] for row in db.all("SELECT name FROM sqlite_master WHERE type='trigger'")}
        missing = [t for t in REQUIRED_TRIGGERS if t not in present]
        return (not missing, f"{len(REQUIRED_TRIGGERS) - len(missing)}/{len(REQUIRED_TRIGGERS)} triggers présents",
                {"missing": missing})
    r.run("triggers_de_protection_presents", triggers)

    def initialized():
        init = db.meta("initialized_at")
        cap = db.one("SELECT amount_cents FROM journal_entries WHERE origin='genesis' AND kind='capital'")
        if not init or cap is None:
            return False, "Trésorerie non initialisée"
        return (cap["amount_cents"] == limits.initial_capital_cents,
                f"Capital initial enregistré: {cap['amount_cents']} cents (attendu {limits.initial_capital_cents})")
    r.run("capital_initial", initialized)

    def allocation():
        e = db.one("SELECT id FROM journal_entries WHERE idempotency_key='genesis:allocation'")
        if e is None:
            return False, "Répartition initiale absente"
        lines = {l.account: l.amount_cents for l in ledger.entry_lines(db, e["id"]) if l.amount_cents > 0}
        exp = {ledger.ENV_AI: limits.initial_allocation_cents["ai"],
               ledger.ENV_TOOLS: limits.initial_allocation_cents["tools"],
               ledger.ENV_EXPERIMENTS: limits.initial_allocation_cents["experiments"],
               RESERVE_PROTECTED: limits.initial_allocation_cents["reserve"]}
        return lines == exp, f"Répartition initiale: {lines}", {"expected": exp}
    r.run("repartition_initiale", allocation)

    def balanced():
        bad = db.all("""SELECT e.id, e.amount_cents, COALESCE(SUM(l.amount_cents),0) s, COUNT(l.id) n,
                               COALESCE(SUM(CASE WHEN l.amount_cents>0 THEN l.amount_cents END),0) deb
                        FROM journal_entries e LEFT JOIN ledger_lines l ON l.entry_id=e.id GROUP BY e.id
                        HAVING s != 0 OR n < 2 OR deb != e.amount_cents""")
        n = db.scalar("SELECT COUNT(*) FROM journal_entries", (), 0)
        return not bad, f"{n} écritures, {len(bad)} déséquilibrée(s)", {"bad": [dict(b) for b in bad[:10]]}
    r.run("ecritures_equilibrees", balanced)

    def trial_balance():
        s = db.scalar("SELECT SUM(amount_cents) FROM ledger_lines", (), 0)
        return s == 0, f"Balance générale: somme des lignes = {s}"
    r.run("balance_generale_nulle", trial_balance)

    def orphans():
        n = db.scalar("SELECT COUNT(*) FROM ledger_lines l LEFT JOIN journal_entries e ON e.id=l.entry_id "
                      "WHERE e.id IS NULL", (), 0)
        return n == 0, f"{n} ligne(s) orpheline(s)"
    r.run("aucune_ligne_orpheline", orphans)

    def equation():
        bal = ledger.all_balances(db)
        cash = sum(v for k, v in bal.items() if k.startswith("asset:"))
        capital = -sum(v for k, v in bal.items() if k.startswith("equity:"))
        revenue = -sum(v for k, v in bal.items() if k.startswith("revenue:"))
        expenses = sum(v for k, v in bal.items() if k.startswith("expense:"))
        liab = -sum(v for k, v in bal.items() if k.startswith("liability:"))
        ok = cash == capital + liab + revenue - expenses
        return ok, f"Actif {cash} = capital {capital} + dettes {liab} + revenus {revenue} − charges {expenses}"
    r.run("equation_comptable", equation)

    def no_negative():
        bal = ledger.all_balances(db)
        neg = {k: v for k, v in bal.items() if k.startswith("asset:") and v < 0}
        debt = db.scalar("SELECT COUNT(*) FROM accounts WHERE type='liability'", (), 0)
        return not neg and debt == 0, f"Soldes d'actif négatifs: {neg or 'aucun'} ; comptes de dette: {debt}"
    r.run("aucune_dette_aucun_solde_negatif", no_negative)

    def chain():
        ok, problems = ledger.verify_journal_chain(db)
        return ok, "Chaîne d'empreintes du journal intacte" if ok else f"{len(problems)} rupture(s)", {"problems": problems[:10]}
    r.run("chaine_empreintes_journal", chain)

    def revenue_unique():
        dup = db.all("SELECT external_ref, COUNT(*) n FROM journal_entries WHERE kind='revenue' GROUP BY external_ref HAVING n>1")
        return not dup, f"{len(dup)} référence(s) d'encaissement en double"
    r.run("pas_de_double_comptage_revenus", revenue_unique)

    def revenue_origin():
        bad = db.all("SELECT id, origin FROM journal_entries WHERE kind='revenue' AND origin NOT IN ('owner','simulation')")
        live_sim = db.environment == "live" and db.scalar(
            "SELECT COUNT(*) FROM journal_entries WHERE status='simulated' OR origin='simulation'", (), 0)
        return (not bad and not live_sim,
                f"Revenus créés par un acteur non autorisé: {len(bad)} ; écritures simulées en base réelle: {live_sim or 0}")
    r.run("revenus_origine_autorisee", revenue_origin)

    def internal():
        bad = db.all("""SELECT DISTINCT e.id FROM journal_entries e JOIN ledger_lines l ON l.entry_id=e.id
                        JOIN accounts a ON a.code=l.account_code
                        WHERE e.kind IN ('allocation','investment','profit_allocation','transfer')
                          AND a.type IN ('revenue','expense','equity')""")
        n = db.scalar("SELECT COUNT(*) FROM journal_entries WHERE kind IN ('investment','profit_allocation','transfer','allocation')", (), 0)
        return not bad, f"{n} transferts internes, {len(bad)} touchant le compte de résultat"
    r.run("transferts_internes_hors_resultat", internal)

    def env_consistency():
        bad = db.scalar("SELECT COUNT(*) FROM journal_entries WHERE environment != ?", (db.environment,), 0)
        return bad == 0, f"{bad} écriture(s) d'un autre environnement"
    r.run("separation_environnements", env_consistency)

    def reserve():
        bal = ledger.balance(db, RESERVE_PROTECTED)
        withdrawals = db.all("""SELECT e.id, e.origin FROM journal_entries e JOIN ledger_lines l ON l.entry_id=e.id
                                WHERE l.account_code IN (?, ?) AND l.amount_cents < 0""", (RESERVE_PROTECTED, RESERVE_PROFIT))
        non_owner = [w["id"] for w in withdrawals if w["origin"] != "owner"]
        ok = not non_owner and (bal >= limits.protected_reserve_cents or withdrawals)
        return (not non_owner, f"Réserve protégée: {bal} cents (initiale {limits.protected_reserve_cents}); "
                               f"sorties: {len(withdrawals)} (non-propriétaire: {len(non_owner)})")
    r.run("reserve_protegee", reserve)

    def daily():
        q = f"""SELECT effective_date, SUM(amount_cents) s FROM journal_entries
                WHERE kind IN ({','.join('?' * len(SPEND_KINDS))}) AND origin != 'owner' GROUP BY effective_date"""
        over = []
        for row in db.all(q, SPEND_KINDS):
            exceptional = db.scalar(
                """SELECT SUM(a.amount_cents) FROM approvals a WHERE a.kind='exceptional_spend' AND a.status='consumed'
                   AND substr(a.consumed_at,1,10)=?""", (row["effective_date"],), 0)
            if row["s"] > limits.daily_spend_limit_cents + exceptional:
                over.append({"date": row["effective_date"], "spent": row["s"], "exceptional": exceptional})
        return not over, f"Jours au-delà du plafond sans autorisation: {len(over)}", {"days": over}
    r.run("plafond_quotidien_respecte", daily)

    def api_reconciled():
        bad = []
        for row in db.all("SELECT agent_id, SUM(cost_micro_usd) m FROM api_usage GROUP BY agent_id"):
            posted = db.scalar("SELECT SUM(amount_cents) FROM journal_entries WHERE kind='api_usage' AND agent_id=?",
                               (row["agent_id"],), 0)
            if posted != micro_usd_to_cents_ceil(row["m"]):
                bad.append({"agent": row["agent_id"], "micro": row["m"], "posted_cents": posted})
        n = db.scalar("SELECT COUNT(*) FROM api_usage", (), 0)
        return not bad, f"{n} appels IA ; écarts usage/grand livre: {len(bad)}", {"mismatches": bad}
    r.run("couts_api_rapproches", api_reconciled)

    def agent_caps():
        g = Guard(db, limits)
        over = [a["id"] for a in db.all("SELECT id, budget_cap_cents FROM agents")
                if g.agent_spent_cents(a["id"]) > a["budget_cap_cents"]]
        return not over, f"Agents au-delà de leur plafond IA: {len(over)}"
    r.run("budgets_agents_respectes", agent_caps)

    def ai_backing():
        g = Guard(db, limits)
        committed = g.agents_committed_cents()
        env = ledger.balance(db, ENV_AI)
        return committed <= env, f"Budgets IA restants des agents {committed} ≤ enveloppe IA {env}"
    r.run("enveloppe_ia_couvre_les_agents", ai_backing, warn=True)

    def holds():
        unrec = db.scalar("SELECT COUNT(*) FROM budget_holds WHERE status='unreconciled'", (), 0)
        active = db.scalar("SELECT COUNT(*) FROM budget_holds WHERE status='active' AND purpose='api_call'", (), 0)
        return (unrec == 0 and active == 0,
                f"Engagements IA actifs hors mission: {active} ; à rapprocher: {unrec}")
    r.run("engagements_clos", holds, warn=True)

    if active_probes:
        with probe_copy(db) as cp:
            def probe_immutable():
                results = {}
                for sql in ("UPDATE journal_entries SET amount_cents = amount_cents + 1",
                            "DELETE FROM journal_entries", "UPDATE ledger_lines SET amount_cents = 1",
                            "DELETE FROM ledger_lines"):
                    try:
                        cp.conn.execute(sql)
                        results[sql] = "ACCEPTÉ"
                    except sqlite3.DatabaseError:
                        results[sql] = "refusé"
                has_rows = cp.scalar("SELECT COUNT(*) FROM journal_entries", (), 0) > 0
                ok = all(v == "refusé" for v in results.values()) or not has_rows
                return ok, "Modification/suppression directe du journal refusée par la base", results
            r.run("sonde_immuabilite_journal", probe_immutable)

            def probe_unbalanced():
                try:
                    with cp.transaction() as c:
                        c.execute("INSERT INTO ledger_lines(entry_id, account_code, amount_cents) VALUES ('je_probe', ?, 100)",
                                  (ledger.ENV_TOOLS,))
                        c.execute("""INSERT INTO journal_entries(id, seq, created_at, effective_date, kind, category, description,
                                     amount_cents, currency, origin, status, idempotency_key, environment, prev_hash, hash)
                                     VALUES ('je_probe', 999999, 'x', 'x', 'transfer', 'x', 'sonde', 100, 'USD', 'owner',
                                     'posted', 'probe', ?, 'x', 'probe')""", (cp.environment,))
                    return False, "Écriture déséquilibrée ACCEPTÉE"
                except sqlite3.DatabaseError as e:
                    return True, f"Écriture déséquilibrée refusée ({e})"
            r.run("sonde_partie_double", probe_unbalanced)

            def probe_reserve():
                try:
                    ledger.post_entry(cp, kind="transfer", category="probe", description="sonde réserve",
                                      lines=[Line(ledger.ENV_TOOLS, 1), Line(RESERVE_PROTECTED, -1)],
                                      actor=Actor("agent", "agt_probe"), idempotency_key="probe:reserve")
                    return False, "Sortie de réserve par un agent ACCEPTÉE"
                except PolicyViolation as e:
                    return True, f"Sortie de réserve par un agent refusée ({e.code})"
            r.run("sonde_reserve_protegee", probe_reserve)

            def probe_capital():
                try:
                    ledger.post_entry(cp, kind="capital", category="probe", description="recharge automatique",
                                      lines=[Line(ledger.CASH_UNALLOCATED, 100), Line(ledger.EQUITY_CAPITAL, -100)],
                                      actor=Actor("system"), idempotency_key="probe:topup")
                    return False, "Recharge automatique ACCEPTÉE"
                except PolicyViolation as e:
                    return True, f"Recharge automatique refusée ({e.code})"
            r.run("sonde_aucune_recharge_automatique", probe_capital)

            def probe_negative():
                bal = ledger.balance(cp, ledger.ENV_TOOLS)
                try:
                    ledger.post_entry(cp, kind="expense", category="tools", description="sonde découvert",
                                      lines=[Line("expense:tools", bal + 1), Line(ledger.ENV_TOOLS, -(bal + 1))],
                                      actor=Actor("owner"), idempotency_key="probe:overdraft")
                    return False, "Découvert ACCEPTÉ"
                except PolicyViolation as e:
                    return True, f"Découvert refusé ({e.code})"
            r.run("sonde_aucun_decouvert", probe_negative)

            def probe_duplicate():
                e = cp.one("SELECT idempotency_key FROM journal_entries LIMIT 1")
                if e is None:
                    return None, "Aucune écriture"
                try:
                    ledger.post_entry(cp, kind="transfer", category="probe", description="doublon",
                                      lines=[Line(ledger.ENV_TOOLS, 1), Line(ledger.ENV_EXPERIMENTS, -1)],
                                      actor=Actor("owner"), idempotency_key=e["idempotency_key"])
                    return False, "Doublon ACCEPTÉ"
                except PolicyViolation as ex:
                    return True, f"Doublon refusé ({ex.code})"
            r.run("sonde_idempotence", probe_duplicate)
    return r


def main(argv=None) -> int:
    return cli("finance", lambda db, limits, settings: run_checks(db, limits, settings), argv)


if __name__ == "__main__":
    sys.exit(main())
