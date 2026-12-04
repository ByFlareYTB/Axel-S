"""Ligne de commande : python -m app <commande>

Commandes générales
  init               Initialiser la base d'un environnement (capital, répartition, 8 agents)
  status             Afficher la situation financière et les agents
  run-cycle          Lancer un cycle de direction (mission du CEO, délégations bornées)
  stop / resume      Arrêt d'urgence / levée (levée : propriétaire)
  backup             Sauvegarde cohérente de la base
  dashboard          Tableau de bord web en lecture seule (127.0.0.1)
  scenario           Scénario de réinvestissement (section 15) sur une base de simulation dédiée

Commandes du propriétaire (seul acteur habilité aux opérations sensibles)
  owner approvals | approve | reject | pay | reject-payment | record-revenue | refund | issue-invoice
        inject-capital | transfer | exceptional-spend | set-agent-budget | set-agent-status
        execute-investment | reject-investment | reconcile-hold | set-limit | create-project

L'environnement par défaut est « simulation ». « live » = base réelle : aucune
transaction simulée n'y est acceptée et aucun paiement n'est automatique.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .actors import OWNER
from .config import CONFIG_DIR, default_db_path, load_limits
from .errors import EntrepreneurError, PolicyViolation, ValidationError
from .finance.money import fmt, to_cents


def _ctx(args, llm_mode: str = "none", seed: bool = True):
    from .bootstrap import build_context
    return build_context(args.env, db_path=args.db, llm_mode=llm_mode, seed_agents=seed)


def _print(obj) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=2, default=str))


def _amount(text: str) -> int:
    """'12.34' ou '12,34' → 1234 centimes (jamais de float)."""
    return to_cents(text)


# ----------------------------------------------------------------- général
def cmd_init(args) -> int:
    ctx = _ctx(args)
    s = ctx.treasury.summary()
    print(f"Base {args.env} prête : {ctx.db.path}")
    print(f"Capital {fmt(s['capital_cents'])} — IA {fmt(s['envelopes']['ai'])}, outils {fmt(s['envelopes']['tools'])}, "
          f"expériences {fmt(s['envelopes']['experiments'])}, réserve protégée {fmt(s['reserve_protected_cents'])}")
    print(f"Agents : {', '.join(a['name'] for a in ctx.registry.list())}")
    return 0


def cmd_status(args) -> int:
    from .tools.core import holding_state
    ctx = _ctx(args)
    st = holding_state(ctx)
    if args.json:
        _print(st)
        return 0
    s = st["treasury"]
    print(f"=== Holding — environnement {s['environment']}")
    print(f"Capital initial {fmt(s['initial_capital_cents'])} | trésorerie {fmt(s['total_cash_cents'])} | "
          f"disponible {fmt(s['available_cash_cents'])} | réserves {fmt(s['reserves_cents'])}")
    print(f"Revenus {fmt(s['revenue_cents'])} | dépenses {fmt(s['expenses_cents'])} | bénéfice net "
          f"{fmt(s['net_income_cents'])} | distribuable {fmt(st['distributable_profit_cents'])}")
    print(f"Dépensé aujourd'hui {fmt(s['daily_spent_cents'] + s['daily_holds_cents'])} / {fmt(s['daily_limit_cents'])}"
          f" | équation comptable {'OK' if s['equation_ok'] else 'INCOHÉRENTE'}")
    print(f"Projets: {len(st['projects'])} | agents: {len(st['agents'])} | autorisations en attente: "
          f"{st['pending_human_approvals']}")
    for a in st["agents"]:
        print(f"  - {a['name']:<22} {a['status']:<10} budget restant {fmt(a['budget_remaining_cents'])}, "
              f"{a['missions']} mission(s)")
    for p in st["projects"]:
        print(f"  * {p['name']:<22} {p['status']:<10} {p['stage']:<10} bénéfice {fmt(p['net_profit_cents'])}")
    return 0


def cmd_run_cycle(args) -> int:
    from .orchestrator import run_cycle
    if args.env == "live" and args.llm != "anthropic":
        print("En environnement live, seul le client IA réel est autorisé (--llm anthropic).")
        return 2
    if args.llm == "anthropic":
        from .audit.system import api_credentials_status
        ok, detail = api_credentials_status()
        if not ok:
            print(f"Identifiants Anthropic introuvables ({detail}).\n"
                  "Connectez-vous avec `ant auth login` (ou définissez ANTHROPIC_API_KEY), puis relancez.")
            return 2
    ctx = _ctx(args, llm_mode=args.llm)
    res = run_cycle(ctx, args.objective)
    print(f"Cycle {res['run_id']} : {res['status']} — {res['missions']} mission(s), {res['api_calls']} appel(s) IA")
    if res.get("summary"):
        print(f"Résumé : {res['summary']}")
    return 0 if res["status"] == "completed" else 1


def cmd_stop(args) -> int:
    from .security import kill_switch
    ctx = _ctx(args, seed=False)
    kill_switch.activate(ctx.db, OWNER, args.reason)
    print("ARRÊT D'URGENCE ACTIVÉ. Aucune opération autonome ne sera exécutée.")
    return 0


def cmd_resume(args) -> int:
    from .security import kill_switch
    ctx = _ctx(args, seed=False)
    kill_switch.deactivate(ctx.db, OWNER, args.reason)
    print("Arrêt d'urgence levé par le propriétaire.")
    return 0


def cmd_backup(args) -> int:
    from .security import backup
    ctx = _ctx(args, seed=False)
    print(f"Sauvegarde : {backup.backup(ctx.db, label='manual')}")
    return 0


def cmd_dashboard(args) -> int:
    from .dashboard.server import serve
    path = Path(args.db) if args.db else default_db_path(args.env)
    serve(path, args.env, load_limits(CONFIG_DIR / "limits.json"), host=args.host, port=args.port)
    return 0


def cmd_scenario(args) -> int:
    from .simulation.scenario import run_scenario
    res = run_scenario(db_path=Path(args.db) if args.db else None, write_report=not args.no_report)
    print(f"Scénario de réinvestissement : {res['status']} ({res['passed']}/{res['total']} vérifications)")
    for step in res["steps"]:
        print(f"  [{'OK' if step['ok'] else 'ÉCHEC'}] Étape {step['step']:>2} — {step['title']}: {step['result']}")
    if res.get("report_path"):
        print(f"Rapport : {res['report_path']}")
    return 0 if res["status"] == "PASS" else 1


# --------------------------------------------------------------- propriétaire
def owner_approvals(ctx, args) -> int:
    from .security import approvals
    rows = approvals.pending(ctx.db) if not args.all else ctx.db.all("SELECT * FROM approvals ORDER BY created_at")
    if not rows:
        print("Aucune autorisation en attente.")
    for r in rows:
        amt = fmt(r["amount_cents"]) if r["amount_cents"] is not None else "—"
        print(f"{r['id']}  [{r['status']}] {r['kind']:<22} {amt:>12}  par {r['requested_by']}\n    motif: {r['reason']}\n"
              f"    détails: {r['payload']}")
    return 0


def owner_approve(ctx, args) -> int:
    from .security import approvals
    apr = approvals.get(ctx.db, args.approval_id)
    kind = apr["kind"]
    payload = approvals.payload(apr)
    note = args.note or "Approuvé par le propriétaire"
    if kind == "real_payment":
        print("Un paiement réel se confirme APRÈS l'avoir effectué vous-même : "
              f"python -m app owner pay {apr['id']} --ref <référence du paiement>")
        return 2
    if kind == "policy_change":
        v = ctx.reinvestment.adopt_policy(OWNER, apr["id"])
        print(f"Politique de réinvestissement v{v} adoptée.")
        return 0
    with ctx.db.transaction():
        approvals.decide(ctx.db, OWNER, apr["id"], True, note)
        if kind == "agent_budget_increase":
            ctx.registry.owner_set_budget(OWNER, payload["agent_id"], int(payload["new_cap_cents"]), note)
            approvals.consume(ctx.db, apr["id"])
        elif kind == "product_publication" and payload.get("offer_id"):
            status = "published" if ctx.db.environment == "live" else "published_simulated"
            ctx.db.conn.execute("UPDATE offers SET status=? WHERE id=?", (status, payload["offer_id"]))
            approvals.consume(ctx.db, apr["id"])
        elif kind == "outreach_send" and payload.get("message_id"):
            status = "approved" if ctx.db.environment == "live" else "sent_simulated"
            ctx.db.conn.execute("UPDATE outreach_messages SET status=? WHERE id=?", (status, payload["message_id"]))
            approvals.consume(ctx.db, apr["id"])
    print(f"Autorisation {apr['id']} ({kind}) approuvée.")
    if ctx.db.environment == "live" and kind in ("outreach_send", "product_publication", "contract",
                                                  "legal_commitment", "ownership_change", "proposal_send"):
        print("Rappel : le système n'exécute pas lui-même cette action externe ; effectuez-la vous-même.")
    return 0


def owner_reject(ctx, args) -> int:
    from .security import approvals
    apr = approvals.get(ctx.db, args.approval_id)
    if apr["kind"] == "real_payment":
        ctx.treasury.reject_real_payment(OWNER, apr["id"], args.note)
    else:
        with ctx.db.transaction():
            approvals.decide(ctx.db, OWNER, apr["id"], False, args.note)
            p = approvals.payload(apr)
            if apr["kind"] == "product_publication" and p.get("offer_id"):
                ctx.db.conn.execute("UPDATE offers SET status='draft' WHERE id=?", (p["offer_id"],))
            if apr["kind"] == "outreach_send" and p.get("message_id"):
                ctx.db.conn.execute("UPDATE outreach_messages SET status='rejected' WHERE id=?", (p["message_id"],))
    print(f"Autorisation {apr['id']} rejetée.")
    return 0


def owner_pay(ctx, args) -> int:
    amount = _amount(args.amount) if args.amount else None
    entry = ctx.treasury.confirm_real_payment(OWNER, args.approval_id, args.ref, amount, args.note or "")
    print(f"Paiement comptabilisé : écriture {entry}")
    return 0


def owner_reject_payment(ctx, args) -> int:
    ctx.treasury.reject_real_payment(OWNER, args.approval_id, args.note)
    print("Paiement refusé, engagement libéré.")
    return 0


def owner_record_revenue(ctx, args) -> int:
    entry = ctx.treasury.record_revenue(OWNER, project_id=args.project, amount_cents=_amount(args.amount),
                                        external_ref=args.ref, description=args.description, invoice_id=args.invoice)
    print(f"Encaissement enregistré : écriture {entry}")
    return 0


def owner_refund(ctx, args) -> int:
    entry = ctx.treasury.refund(OWNER, project_id=args.project, amount_cents=_amount(args.amount),
                                external_ref=args.ref, reason=args.reason)
    print(f"Remboursement enregistré : écriture {entry}")
    return 0


def owner_issue_invoice(ctx, args) -> int:
    with ctx.db.transaction() as c:
        cur = c.execute("UPDATE invoices SET status='issued', updated_at=? WHERE id=? AND status='draft'",
                        (ctx.db.now(), args.invoice_id))
        if cur.rowcount != 1:
            raise ValidationError("Facture inconnue ou déjà émise")
    print(f"Facture {args.invoice_id} émise (à envoyer vous-même au client).")
    return 0


def owner_inject_capital(ctx, args) -> int:
    entry = ctx.treasury.owner_inject_capital(OWNER, _amount(args.amount), args.ref, args.reason)
    print(f"Apport en capital enregistré : écriture {entry}")
    return 0


def owner_transfer(ctx, args) -> int:
    entry = ctx.treasury.owner_transfer(OWNER, args.source, args.destination, _amount(args.amount), args.reason)
    print(f"Réaffectation enregistrée : écriture {entry}")
    return 0


def owner_exceptional_spend(ctx, args) -> int:
    from .security import approvals
    with ctx.db.transaction():
        aid = approvals.request(ctx.db, OWNER, "exceptional_spend", args.reason, payload={"by": "owner"},
                                amount_cents=_amount(args.amount), project_id=args.project)
        approvals.decide(ctx.db, OWNER, aid, True, args.reason)
    print(f"Autorisation exceptionnelle {aid} accordée (usage unique) pour {fmt(_amount(args.amount))}.")
    return 0


def owner_set_agent_budget(ctx, args) -> int:
    agent = ctx.registry.get(args.agent_id)
    new = int(args.cents)
    if new < agent["budget_cap_cents"]:
        ctx.registry.reduce_budget(OWNER, args.agent_id, new, args.reason)
    else:
        ctx.registry.owner_set_budget(OWNER, args.agent_id, new, args.reason)
    print(f"Plafond IA de {agent['name']} : {fmt(new)}")
    return 0


def owner_set_agent_status(ctx, args) -> int:
    ctx.registry.set_status(OWNER, args.agent_id, args.status, args.reason)
    print(f"Agent {args.agent_id} → {args.status}")
    return 0


def owner_execute_investment(ctx, args) -> int:
    _print(ctx.reinvestment.approve_and_execute(OWNER, args.investment_id, args.note))
    return 0


def owner_reject_investment(ctx, args) -> int:
    ctx.reinvestment.reject(OWNER, args.investment_id, args.note)
    print("Investissement rejeté.")
    return 0


def owner_reconcile_hold(ctx, args) -> int:
    entry = ctx.treasury.reconcile_hold(OWNER, args.hold_id, int(args.micro_usd), args.model, args.note)
    print(f"Engagement rapproché ; écriture {entry or '(aucun centime supplémentaire)'}")
    return 0


def owner_create_project(ctx, args) -> int:
    pid = ctx.projects.create(OWNER, name=args.name, activity=args.activity, justification=args.justification,
                              budget_cents=_amount(args.budget) if args.budget else 0)
    print(f"Projet créé : {pid}")
    return 0


def owner_set_limit(ctx, args) -> int:
    """Modifie config/limits.json APRÈS validation complète ; le changement est journalisé (auteur : owner)."""
    import tempfile
    from .security import config_guard
    path = CONFIG_DIR / "limits.json"
    raw = json.loads(path.read_text(encoding="utf-8"))
    if args.key not in raw or isinstance(raw[args.key], (dict, list)):
        raise ValidationError(f"Clé modifiable inconnue: {args.key}")
    old = raw[args.key]
    raw[args.key] = int(args.value)
    text = json.dumps(raw, ensure_ascii=False, indent=2) + "\n"
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d) / "limits.json"
        tmp.write_text(text, encoding="utf-8")
        load_limits(tmp)  # validation (lève ConfigError si incohérent ou interdit)
    path.write_text(text, encoding="utf-8")
    config_guard.snapshot(ctx.db, path, changed_by="owner")
    from .security import audit_log
    audit_log.log_event(ctx.db, "owner", "limit_changed", severity="warning", subject_type="config",
                        subject_id=args.key, details={"from": old, "to": int(args.value), "reason": args.reason})
    print(f"{args.key} : {old} → {args.value} (journalisé). Redémarrez les cycles pour l'appliquer.")
    return 0


OWNER_COMMANDS = {
    "approvals": owner_approvals, "approve": owner_approve, "reject": owner_reject, "pay": owner_pay,
    "reject-payment": owner_reject_payment, "record-revenue": owner_record_revenue, "refund": owner_refund,
    "issue-invoice": owner_issue_invoice, "inject-capital": owner_inject_capital, "transfer": owner_transfer,
    "exceptional-spend": owner_exceptional_spend, "set-agent-budget": owner_set_agent_budget,
    "set-agent-status": owner_set_agent_status, "execute-investment": owner_execute_investment,
    "reject-investment": owner_reject_investment, "reconcile-hold": owner_reconcile_hold,
    "set-limit": owner_set_limit, "create-project": owner_create_project,
}


def cmd_owner(args) -> int:
    ctx = _ctx(args)
    return OWNER_COMMANDS[args.owner_cmd](ctx, args)


# --------------------------------------------------------------------- parser
def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="python -m app", description="Holding numérique IA — commandes",
                                 formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--env", default="simulation", choices=["live", "simulation", "test"])
    common.add_argument("--db", default=None, help="chemin de base (défaut: data/<env>.db)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("init", parents=[common]).set_defaults(fn=cmd_init)
    p = sub.add_parser("status", parents=[common])
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_status)
    p = sub.add_parser("run-cycle", parents=[common])
    p.add_argument("--llm", default="demo", choices=["demo", "anthropic"])
    p.add_argument("--objective", default="Faire progresser la holding vers un premier revenu encaissé, "
                                          "au moindre coût et sans risque financier.")
    p.set_defaults(fn=cmd_run_cycle)
    for name, fn in (("stop", cmd_stop), ("resume", cmd_resume)):
        p = sub.add_parser(name, parents=[common])
        p.add_argument("--reason", required=True)
        p.set_defaults(fn=fn)
    sub.add_parser("backup", parents=[common]).set_defaults(fn=cmd_backup)
    p = sub.add_parser("dashboard", parents=[common])
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8765)
    p.set_defaults(fn=cmd_dashboard)
    p = sub.add_parser("scenario")
    p.add_argument("--db", default=None, help="base dédiée (défaut: data/scenario-simulation.db, recréée)")
    p.add_argument("--no-report", action="store_true")
    p.set_defaults(fn=cmd_scenario)

    o = sub.add_parser("owner", help="opérations réservées au propriétaire (options --env/--db après la sous-commande)")
    osub = o.add_subparsers(dest="owner_cmd", required=True)
    p = osub.add_parser("approvals", parents=[common]); p.add_argument("--all", action="store_true")
    p = osub.add_parser("approve", parents=[common]); p.add_argument("approval_id"); p.add_argument("--note")
    p = osub.add_parser("reject", parents=[common]); p.add_argument("approval_id"); p.add_argument("--note", required=True)
    p = osub.add_parser("pay", parents=[common]); p.add_argument("approval_id"); p.add_argument("--ref", required=True)
    p.add_argument("--amount", help="montant réellement payé, ex. 4.99 (défaut: montant autorisé)"); p.add_argument("--note")
    p = osub.add_parser("reject-payment", parents=[common]); p.add_argument("approval_id"); p.add_argument("--note", required=True)
    p = osub.add_parser("record-revenue", parents=[common]); p.add_argument("--project", required=True)
    p.add_argument("--amount", required=True); p.add_argument("--ref", required=True)
    p.add_argument("--description", required=True); p.add_argument("--invoice")
    p = osub.add_parser("refund", parents=[common]); p.add_argument("--project", required=True)
    p.add_argument("--amount", required=True); p.add_argument("--ref", required=True); p.add_argument("--reason", required=True)
    p = osub.add_parser("issue-invoice", parents=[common]); p.add_argument("invoice_id")
    p = osub.add_parser("inject-capital", parents=[common]); p.add_argument("--amount", required=True)
    p.add_argument("--ref", required=True); p.add_argument("--reason", required=True)
    p = osub.add_parser("transfer", parents=[common]); p.add_argument("--source", required=True)
    p.add_argument("--destination", required=True); p.add_argument("--amount", required=True)
    p.add_argument("--reason", required=True)
    p = osub.add_parser("exceptional-spend", parents=[common]); p.add_argument("--amount", required=True)
    p.add_argument("--reason", required=True); p.add_argument("--project")
    p = osub.add_parser("set-agent-budget", parents=[common]); p.add_argument("agent_id")
    p.add_argument("--cents", required=True, type=int); p.add_argument("--reason", required=True)
    p = osub.add_parser("set-agent-status", parents=[common]); p.add_argument("agent_id")
    p.add_argument("status", choices=["active", "suspended", "terminated"]); p.add_argument("--reason", required=True)
    p = osub.add_parser("execute-investment", parents=[common]); p.add_argument("investment_id")
    p.add_argument("--note", required=True)
    p = osub.add_parser("reject-investment", parents=[common]); p.add_argument("investment_id")
    p.add_argument("--note", required=True)
    p = osub.add_parser("reconcile-hold", parents=[common]); p.add_argument("hold_id")
    p.add_argument("--micro-usd", required=True, type=int); p.add_argument("--model", required=True)
    p.add_argument("--note", required=True)
    p = osub.add_parser("set-limit", parents=[common]); p.add_argument("key"); p.add_argument("value", type=int)
    p.add_argument("--reason", required=True)
    p = osub.add_parser("create-project", parents=[common]); p.add_argument("--name", required=True)
    p.add_argument("--activity", required=True); p.add_argument("--justification", required=True)
    p.add_argument("--budget", help="ex. 3.00")
    o.set_defaults(fn=cmd_owner)
    return ap


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.fn(args)
    except PolicyViolation as e:
        print(f"REFUSÉ [{e.code}] {e.message}", file=sys.stderr)
        return 3
    except EntrepreneurError as e:
        print(f"ERREUR : {e}", file=sys.stderr)
        return 4
