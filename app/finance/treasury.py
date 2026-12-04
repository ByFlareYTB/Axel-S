"""Trésorerie : initialisation du capital, dépenses, revenus, allocations,
engagements IA. Toutes les opérations passent par le ``Guard`` dans la même
transaction que l'écriture comptable.

Paiements externes :
* environnements ``simulation`` / ``test`` : passerelle simulée, écritures
  au statut ``simulated``.
* environnement ``live`` : AUCUN paiement automatique. Une dépense validée par
  les contrôles crée un engagement (hold) et une demande d'autorisation
  ``real_payment`` ; le propriétaire paie lui-même puis confirme avec la
  référence externe (``python -m app owner pay``).
"""
from __future__ import annotations

import json
from dataclasses import dataclass

from ..actors import GENESIS, Actor
from ..config import Limits
from ..db.connection import Database, dumps, new_id
from ..errors import PermissionDenied, PolicyViolation, ValidationError
from ..security import approvals, audit_log, kill_switch
from ..security.refusals import guarded
from . import ledger
from .guard import Guard
from .ledger import (
    CASH_UNALLOCATED, ENV_AI, ENV_EXPERIMENTS, ENV_TOOLS, EQUITY_CAPITAL, FUND_AGENTS, FUND_GROWTH,
    FUND_NEW_VENTURES, RESERVE_PROFIT, RESERVE_PROTECTED, REVENUE_SALES, Line, expense_account,
    project_cash_account,
)
from .money import micro_usd_to_cents_ceil, require_cents

ENVELOPE_BY_KEY = {"ai": ENV_AI, "tools": ENV_TOOLS, "experiments": ENV_EXPERIMENTS, "reserve": RESERVE_PROTECTED}
PROJECT_FUNDING_SOURCES = (ENV_EXPERIMENTS, FUND_GROWTH, FUND_NEW_VENTURES)


@dataclass
class UsageRecord:
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    cache_creation_input_tokens: int = 0
    cache_read_input_tokens: int = 0
    web_search_requests: int = 0
    cost_micro_usd: int = 0
    request_id: str | None = None
    stop_reason: str | None = None
    simulated: bool = True
    pricing_note: str | None = None


class Treasury:
    def __init__(self, db: Database, limits: Limits):
        self.db = db
        self.limits = limits
        self.guard = Guard(db, limits)

    # =========================================================== genèse
    def is_initialized(self) -> bool:
        return self.db.meta("initialized_at") is not None

    def initialize(self) -> bool:
        """Capital initial + répartition. Idempotent : ne fait rien si déjà fait."""
        if self.is_initialized():
            return False
        lim = self.limits
        ledger.ensure_base_accounts(self.db)
        with self.db.transaction():
            ledger.post_entry(
                self.db, kind="capital", category="capital", actor=GENESIS,
                description=f"Apport du capital initial ({lim.initial_capital_cents} cents)",
                lines=[Line(CASH_UNALLOCATED, lim.initial_capital_cents), Line(EQUITY_CAPITAL, -lim.initial_capital_cents)],
                idempotency_key="genesis:capital",
            )
            alloc = lim.initial_allocation_cents
            ledger.post_entry(
                self.db, kind="allocation", category="initial_allocation", actor=GENESIS,
                description="Répartition initiale : IA, outils, expériences, réserve protégée",
                lines=[Line(ENVELOPE_BY_KEY[k], v) for k, v in alloc.items() if v > 0]
                + [Line(CASH_UNALLOCATED, -sum(alloc.values()))],
                idempotency_key="genesis:allocation",
            )
            p = lim.default_reinvestment_policy_bp
            self.db.conn.execute(
                """INSERT INTO reinvestment_policies(id, version, growth_bp, new_ventures_bp, agents_bp, reserve_bp,
                                                     approved_by, created_at) VALUES (?,1,?,?,?,?,'genesis',?)""",
                (new_id("pol"), p["growth"], p["new_ventures"], p["agents"], p["reserve"], self.db.now()),
            )
            self.db.conn.execute(
                "INSERT INTO meta(key, value) VALUES ('initialized_at', ?)", (self.db.now(),))
            self.db.conn.execute(
                "INSERT INTO meta(key, value) VALUES ('initial_capital_cents', ?)", (str(lim.initial_capital_cents),))
            audit_log.log_event(self.db, "genesis", "treasury_initialized", details={
                "capital_cents": lim.initial_capital_cents, "allocation": dict(alloc), "limits_sha256": lim.sha256})
        return True

    # ======================================================== dépenses
    def _expense_source(self, category: str, project_id: str | None) -> str:
        if project_id:
            return project_cash_account(project_id)
        if category in ("tools", "infrastructure", "fees"):
            return ENV_TOOLS
        raise ValidationError(
            "Une dépense commerciale (marketing, autre) doit être rattachée à un projet ; "
            "les dépenses IA passent par les engagements d'appel API."
        )

    def request_expense(
        self,
        actor: Actor,
        *,
        amount_cents: int,
        category: str,
        description: str,
        project_id: str | None = None,
        idempotency_key: str | None = None,
        mission_id: str | None = None,
        vendor: str | None = None,
    ) -> dict:
        """Demande de dépense externe. Contrôles complets avant toute écriture."""
        with guarded(self.db, actor, "request_expense", amount_cents=amount_cents, category=category,
                     project_id=project_id):
            require_cents(amount_cents)
            if category in ("api", "refunds"):
                raise ValidationError("Catégorie réservée (api: engagements IA ; refunds: remboursement propriétaire)")
            exp_acct = expense_account(category)
            if not description or len(description.strip()) < 5:
                raise ValidationError("Description de dépense obligatoire")
            with self.db.transaction():
                self.guard.assert_can_operate(actor)
                source = self._expense_source(category, project_id)
                self.guard.check_source(source, actor)
                if project_id:
                    self.guard.check_project_active(project_id)
                self.guard.check_available(source, amount_cents)
                exceptional = self.guard.check_daily(amount_cents, project_id=project_id)
                key = idempotency_key or new_id("exp")
                if self.db.environment == "live":
                    # Aucun paiement réel automatique : engagement + autorisation humaine.
                    approval_id = approvals.request(
                        self.db, actor, "real_payment",
                        reason=f"Paiement réel demandé: {description}",
                        payload={"category": category, "vendor": vendor, "source": source,
                                 "description": description, "idempotency_key": key,
                                 "exceptional_approval_id": exceptional},
                        amount_cents=amount_cents, project_id=project_id,
                    )
                    hold_id = self._insert_hold(source, amount_cents, "payment_pending", project_id=project_id,
                                                approval_id=approval_id, mission_id=mission_id,
                                                agent_id=actor.id if actor.is_agent else None)
                    if exceptional:
                        approvals.consume(self.db, exceptional)
                    audit_log.log_event(self.db, str(actor), "expense_pending_human", subject_type="approval",
                                        subject_id=approval_id, details={"amount_cents": amount_cents, "hold_id": hold_id})
                    return {"status": "pending_human_approval", "approval_id": approval_id, "hold_id": hold_id}
                entry_id = ledger.post_entry(
                    self.db, kind="expense", category=category,
                    description=f"{description}" + (f" — fournisseur: {vendor}" if vendor else ""),
                    lines=[Line(exp_acct, amount_cents), Line(source, -amount_cents)],
                    actor=actor, idempotency_key=f"expense:{key}", project_id=project_id,
                    agent_id=actor.id if actor.is_agent else None, mission_id=mission_id,
                    external_ref=f"SIM-{key}", approval_id=exceptional,
                )
                if exceptional:
                    approvals.consume(self.db, exceptional)
                return {"status": "executed_simulated", "entry_id": entry_id}

    def confirm_real_payment(self, actor: Actor, approval_id: str, external_ref: str,
                             actual_amount_cents: int | None = None, note: str = "") -> str:
        """Le propriétaire a payé lui-même : on approuve, comptabilise et solde l'engagement."""
        if not actor.is_owner:
            raise PermissionDenied("Seul le propriétaire confirme un paiement réel")
        if not external_ref:
            raise ValidationError("Référence externe du paiement obligatoire")
        apr = approvals.get(self.db, approval_id)
        if apr["kind"] != "real_payment":
            raise ValidationError("Cette autorisation n'est pas un paiement")
        payload = approvals.payload(apr)
        hold = self.db.one("SELECT * FROM budget_holds WHERE approval_id=? AND status='active'", (approval_id,))
        if hold is None:
            raise PolicyViolation("hold_missing", "Aucun engagement actif pour cette autorisation")
        amount = actual_amount_cents if actual_amount_cents is not None else apr["amount_cents"]
        require_cents(amount)
        if amount > hold["amount_cents"]:
            raise PolicyViolation("payment_exceeds_hold",
                                  "Le montant réel dépasse le montant autorisé : nouvelle demande nécessaire")
        with self.db.transaction():
            approvals.decide(self.db, actor, approval_id, True, note or f"Payé, réf {external_ref}")
            entry_id = ledger.post_entry(
                self.db, kind="expense", category=payload["category"],
                description=payload["description"], actor=actor,
                lines=[Line(expense_account(payload["category"]), amount), Line(hold["account_code"], -amount)],
                idempotency_key=f"expense:{payload['idempotency_key']}", project_id=apr["project_id"],
                agent_id=hold["agent_id"], external_ref=external_ref, approval_id=approval_id, status="posted",
            )
            self._close_hold(hold["id"], "settled", entry_id=entry_id)
            approvals.consume(self.db, approval_id)
        return entry_id

    def reject_real_payment(self, actor: Actor, approval_id: str, note: str) -> None:
        with self.db.transaction():
            approvals.decide(self.db, actor, approval_id, False, note)
            hold = self.db.one("SELECT * FROM budget_holds WHERE approval_id=? AND status='active'", (approval_id,))
            if hold:
                self._close_hold(hold["id"], "released", note)

    # ========================================================= revenus
    def record_revenue(self, actor: Actor, *, project_id: str, amount_cents: int, external_ref: str,
                       description: str, invoice_id: str | None = None) -> str:
        """Encaissement réel (propriétaire) ou simulé (moteur de simulation). Jamais un agent."""
        with guarded(self.db, actor, "record_revenue", project_id=project_id, amount_cents=amount_cents):
            if actor.is_agent:
                raise PermissionDenied("Un agent ne peut pas enregistrer de revenu encaissé")
            if actor.kind == "simulation" and self.db.environment == "live":
                raise PolicyViolation("simulation_forbidden_in_live", "Revenu simulé interdit dans la base réelle")
            if actor.kind not in ("owner", "simulation"):
                raise PermissionDenied("Revenu: acteur non autorisé")
            require_cents(amount_cents)
            if not external_ref or len(external_ref.strip()) < 3:
                raise ValidationError("Référence externe de l'encaissement obligatoire (anti double comptage)")
            proj = self.guard.project(project_id)
            if proj["status"] == "closed":
                raise PolicyViolation("project_closed", "Projet fermé")
            with self.db.transaction():
                entry_id = ledger.post_entry(
                    self.db, kind="revenue", category="sales", description=description, actor=actor,
                    lines=[Line(project_cash_account(project_id), amount_cents), Line(REVENUE_SALES, -amount_cents)],
                    idempotency_key=f"revenue:{external_ref.strip()}", project_id=project_id,
                    external_ref=external_ref.strip(),
                )
                if invoice_id:
                    inv = self.db.one("SELECT * FROM invoices WHERE id=?", (invoice_id,))
                    if inv is None or inv["project_id"] != project_id:
                        raise ValidationError("Facture inconnue pour ce projet")
                    if inv["amount_cents"] != amount_cents:
                        raise ValidationError("Le montant encaissé ne correspond pas à la facture")
                    self.db.conn.execute(
                        "UPDATE invoices SET status='paid', paid_entry_id=?, external_ref=?, updated_at=? WHERE id=?",
                        (entry_id, external_ref, self.db.now(), invoice_id))
                audit_log.log_event(self.db, str(actor), "revenue_recorded", subject_type="journal_entry",
                                    subject_id=entry_id, details={"project_id": project_id, "amount_cents": amount_cents})
            return entry_id

    def refund(self, actor: Actor, *, project_id: str, amount_cents: int, external_ref: str, reason: str) -> str:
        """Remboursement client : opération sensible, propriétaire uniquement."""
        with guarded(self.db, actor, "refund", project_id=project_id, amount_cents=amount_cents):
            if not actor.is_owner:
                raise PermissionDenied("Les remboursements nécessitent une autorisation humaine")
            require_cents(amount_cents)
            with self.db.transaction():
                self.guard.check_available(project_cash_account(project_id), amount_cents)
                return ledger.post_entry(
                    self.db, kind="refund", category="refunds", description=f"Remboursement: {reason}", actor=actor,
                    lines=[Line(expense_account("refunds"), amount_cents),
                           Line(project_cash_account(project_id), -amount_cents)],
                    idempotency_key=f"refund:{external_ref}", project_id=project_id, external_ref=external_ref,
                )

    # ================================================== allocations internes
    def allocate_to_project(self, actor: Actor, *, project_id: str, amount_cents: int, source: str,
                            justification: str, kind: str = "allocation", idempotency_key: str | None = None,
                            approval_id: str | None = None) -> str:
        """Transfert interne vers un projet : ni revenu, ni charge."""
        with guarded(self.db, actor, "allocate_to_project", project_id=project_id, amount_cents=amount_cents,
                     source=source):
            require_cents(amount_cents)
            if kind not in ("allocation", "investment"):
                raise ValidationError("kind doit être allocation ou investment")
            if source not in PROJECT_FUNDING_SOURCES and not (actor.is_owner and source == CASH_UNALLOCATED):
                raise ValidationError(f"Source de financement non autorisée: {source}")
            if not justification or len(justification.strip()) < 10:
                raise ValidationError("Justification obligatoire (10 caractères minimum)")
            with self.db.transaction():
                self.guard.assert_can_operate(actor)
                self.guard.check_source(source, actor)
                self.guard.check_project_active(project_id)
                self.guard.check_available(source, amount_cents)
                self.guard.check_experiment_cap(project_id, amount_cents)
                if kind == "investment":
                    self.guard.check_single_investment(amount_cents)
                return ledger.post_entry(
                    self.db, kind=kind, category="project_budget",
                    description=f"Budget projet: {justification}", actor=actor,
                    lines=[Line(project_cash_account(project_id), amount_cents), Line(source, -amount_cents)],
                    idempotency_key=idempotency_key or new_id("alloc"), project_id=project_id,
                    agent_id=actor.id if actor.is_agent else None, approval_id=approval_id,
                )

    def release_project_funds(self, actor: Actor, *, project_id: str, amount_cents: int, justification: str,
                              destination: str = ENV_EXPERIMENTS) -> str:
        """Réduction de budget : le reliquat retourne à l'enveloppe expériences."""
        with guarded(self.db, actor, "release_project_funds", project_id=project_id, amount_cents=amount_cents):
            require_cents(amount_cents)
            if destination not in (ENV_EXPERIMENTS, FUND_GROWTH, FUND_NEW_VENTURES):
                raise ValidationError("Destination non autorisée")
            with self.db.transaction():
                self.guard.assert_can_operate(actor)
                self.guard.project(project_id)
                self.guard.check_available(project_cash_account(project_id), amount_cents)
                return ledger.post_entry(
                    self.db, kind="allocation", category="project_budget_release",
                    description=f"Réduction de budget: {justification}", actor=actor,
                    lines=[Line(destination, amount_cents), Line(project_cash_account(project_id), -amount_cents)],
                    idempotency_key=new_id("release"), project_id=project_id,
                    agent_id=actor.id if actor.is_agent else None,
                )

    # ================================================== opérations propriétaire
    def owner_inject_capital(self, actor: Actor, amount_cents: int, reference: str, reason: str) -> str:
        """Apport en capital : JAMAIS automatique. Propriétaire uniquement (+ trigger SQL)."""
        with guarded(self.db, actor, "inject_capital", amount_cents=amount_cents):
            if not actor.is_owner:
                raise PermissionDenied("Recharge interdite : seul le propriétaire peut apporter du capital")
            require_cents(amount_cents)
            return ledger.post_entry(
                self.db, kind="capital", category="capital", description=f"Apport en capital: {reason}",
                actor=actor, lines=[Line(CASH_UNALLOCATED, amount_cents), Line(EQUITY_CAPITAL, -amount_cents)],
                idempotency_key=f"capital:{reference}", external_ref=reference,
            )

    def owner_transfer(self, actor: Actor, source: str, destination: str, amount_cents: int, reason: str) -> str:
        """Réaffectation entre enveloppes par le propriétaire (y compris sortie de réserve)."""
        with guarded(self.db, actor, "owner_transfer", source=source, destination=destination):
            if not actor.is_owner:
                raise PermissionDenied("Réaffectation d'enveloppes réservée au propriétaire")
            require_cents(amount_cents)
            for acct in (source, destination):
                row = ledger.account_row(self.db, acct)
                if row is None or row["type"] != "asset":
                    raise ValidationError(f"Compte de trésorerie invalide: {acct}")
            with self.db.transaction():
                self.guard.check_available(source, amount_cents)
                return ledger.post_entry(
                    self.db, kind="transfer", category="owner_reallocation", description=reason, actor=actor,
                    lines=[Line(destination, amount_cents), Line(source, -amount_cents)],
                    idempotency_key=new_id("xfer"),
                )

    # ================================================== engagements IA
    def _insert_hold(self, account: str, amount: int, purpose: str, *, agent_id=None, mission_id=None,
                     project_id=None, approval_id=None) -> str:
        hid = new_id("hold")
        self.db.conn.execute(
            """INSERT INTO budget_holds(id, account_code, amount_cents, purpose, agent_id, mission_id, project_id,
                                        approval_id, status, effective_date, created_at)
               VALUES (?,?,?,?,?,?,?,?,'active',?,?)""",
            (hid, account, amount, purpose, agent_id, mission_id, project_id, approval_id, self.db.today(), self.db.now()),
        )
        return hid

    def _close_hold(self, hold_id: str, status: str, note: str | None = None, entry_id: str | None = None) -> None:
        cur = self.db.conn.execute(
            "UPDATE budget_holds SET status=?, closed_at=?, note=COALESCE(?, note), "
            "settlement_entry_id=COALESCE(?, settlement_entry_id) WHERE id=? AND status IN ('active','unreconciled')",
            (status, self.db.now(), note, entry_id, hold_id))
        if cur.rowcount != 1:
            raise PolicyViolation("hold_not_open", f"Engagement {hold_id} déjà clos")

    def create_api_hold(self, actor: Actor, agent_id: str, mission_id: str | None, amount_cents: int) -> str:
        """Réserve AVANT l'appel IA le coût maximal possible de l'appel."""
        with guarded(self.db, actor, "api_call_hold", agent_id=agent_id, amount_cents=amount_cents):
            require_cents(amount_cents)
            with self.db.transaction():
                self.guard.assert_can_operate(actor)
                self.guard.check_agent_active(agent_id)
                self.guard.check_agent_budget(agent_id, amount_cents)
                self.guard.check_available(ENV_AI, amount_cents)
                self.guard.check_daily(amount_cents, allow_exceptional=False)
                return self._insert_hold(ENV_AI, amount_cents, "api_call", agent_id=agent_id, mission_id=mission_id)

    def release_hold(self, hold_id: str, note: str = "") -> None:
        with self.db.transaction():
            self._close_hold(hold_id, "released", note)

    def settle_api_hold(self, hold_id: str, usage: UsageRecord) -> tuple[str, str | None]:
        """Enregistre la consommation réelle (micro-USD) et la comptabilise en centimes
        (arrondi cumulatif vers le haut par agent : le grand livre n'est jamais sous-évalué)."""
        hold = self.db.one("SELECT * FROM budget_holds WHERE id=?", (hold_id,))
        if hold is None or hold["purpose"] != "api_call":
            raise ValidationError("Engagement IA inconnu")
        with self.db.transaction() as conn:
            usage_id = new_id("use")
            conn.execute(
                """INSERT INTO api_usage(id, created_at, effective_date, agent_id, mission_id, model, request_id, simulated,
                       input_tokens, output_tokens, cache_creation_input_tokens, cache_read_input_tokens,
                       web_search_requests, cost_micro_usd, pricing_note, stop_reason, hold_id, environment)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (usage_id, self.db.now(), self.db.today(), hold["agent_id"], hold["mission_id"], usage.model,
                 usage.request_id, int(usage.simulated), usage.input_tokens, usage.output_tokens,
                 usage.cache_creation_input_tokens, usage.cache_read_input_tokens, usage.web_search_requests,
                 int(usage.cost_micro_usd), usage.pricing_note, usage.stop_reason, hold_id, self.db.environment))
            entry_id = self._post_api_cost(hold["agent_id"], hold["mission_id"], usage_id)
            self._close_hold(hold_id, "settled", entry_id=entry_id)
        return usage_id, entry_id

    def _post_api_cost(self, agent_id: str, mission_id: str | None, usage_id: str) -> str | None:
        total_micro = int(self.db.scalar("SELECT SUM(cost_micro_usd) FROM api_usage WHERE agent_id=?", (agent_id,), 0))
        posted = self.guard.agent_spent_cents(agent_id)
        delta = micro_usd_to_cents_ceil(total_micro) - posted
        if delta <= 0:
            return None
        env_balance = ledger.balance(self.db, ENV_AI)
        lines = [Line(ledger.expense_account("api"), delta)]
        if delta <= env_balance:
            lines.append(Line(ENV_AI, -delta))
        else:
            # Dépassement (ne devrait jamais arriver : l'engagement couvre le pire cas).
            # La dépense a réellement eu lieu : on la comptabilise fidèlement, on alerte et on arrête tout.
            shortfall = delta - max(0, env_balance)
            if env_balance > 0:
                lines.append(Line(ENV_AI, -env_balance))
            if ledger.balance(self.db, CASH_UNALLOCATED) < shortfall:
                audit_log.log_event(self.db, "system", "api_cost_unposted", severity="critical",
                                    details={"agent_id": agent_id, "usage_id": usage_id, "delta_cents": delta})
                kill_switch.activate(self.db, Actor("system"), "Dépassement de l'enveloppe IA non couvrable")
                return None
            lines.append(Line(CASH_UNALLOCATED, -shortfall))
            audit_log.log_event(self.db, "system", "api_budget_overrun", severity="critical",
                                details={"agent_id": agent_id, "usage_id": usage_id, "shortfall_cents": shortfall})
            kill_switch.activate(self.db, Actor("system"), "Dépassement de l'enveloppe IA")
        return ledger.post_entry(
            self.db, kind="api_usage", category="api",
            description=f"Consommation API IA (agent {agent_id})", actor=Actor("system"),
            lines=lines, idempotency_key=f"api_usage:{usage_id}", agent_id=agent_id, mission_id=mission_id,
            status="posted" if self.db.environment == "live" else "simulated",
            external_ref=usage_id,
        )

    def recover_stale_holds(self, actor: Actor, older_than_iso: str | None = None) -> list[str]:
        """Après un crash : les engagements IA orphelins passent en 'unreconciled'.
        Ils continuent de bloquer le budget (prudence) jusqu'au rapprochement par le propriétaire."""
        rows = self.db.all(
            "SELECT * FROM budget_holds WHERE status='active' AND purpose='api_call'" +
            (" AND created_at < ?" if older_than_iso else ""), (older_than_iso,) if older_than_iso else ())
        ids = []
        with self.db.transaction():
            for r in rows:
                self.db.conn.execute(
                    "UPDATE budget_holds SET status='unreconciled', note=? WHERE id=?",
                    ("Appel IA interrompu : coût réel inconnu, à rapprocher de la console Anthropic", r["id"]))
                ids.append(r["id"])
            if ids:
                audit_log.log_event(self.db, str(actor), "holds_unreconciled", severity="warning",
                                    details={"hold_ids": ids})
        return ids

    def reconcile_hold(self, actor: Actor, hold_id: str, actual_cost_micro_usd: int, model: str, note: str) -> str | None:
        if not actor.is_owner:
            raise PermissionDenied("Rapprochement réservé au propriétaire")
        hold = self.db.one("SELECT * FROM budget_holds WHERE id=? AND status='unreconciled'", (hold_id,))
        if hold is None:
            raise ValidationError("Engagement non rapprochable")
        with self.db.transaction():
            self.db.conn.execute("UPDATE budget_holds SET status='active' WHERE id=?", (hold_id,))
            _, entry = self.settle_api_hold(hold_id, UsageRecord(model=model, cost_micro_usd=actual_cost_micro_usd,
                                                                 simulated=False, pricing_note=f"rapprochement: {note}"))
        return entry

    # ======================================================= rapports
    def summary(self) -> dict:
        db = self.db
        bal = ledger.all_balances(db)
        cash_accounts = {k: v for k, v in bal.items() if k.startswith("asset:cash:")}
        total_cash = sum(cash_accounts.values())
        reserves = bal.get(RESERVE_PROTECTED, 0) + bal.get(RESERVE_PROFIT, 0)
        holds = int(db.scalar("SELECT SUM(amount_cents) FROM budget_holds WHERE status IN ('active','unreconciled')", (), 0))
        project_cash = sum(v for k, v in cash_accounts.items() if k.startswith("asset:cash:project:"))
        revenue = -sum(v for k, v in bal.items() if k.startswith("revenue:"))
        expenses = sum(v for k, v in bal.items() if k.startswith("expense:"))
        capital = -bal.get(EQUITY_CAPITAL, 0)
        unpaid = int(db.scalar("SELECT SUM(amount_cents) FROM invoices WHERE status='issued'", (), 0))
        investments = int(db.scalar(
            "SELECT SUM(amount_cents) FROM journal_entries WHERE kind='investment'", (), 0))
        return {
            "environment": db.environment,
            "initial_capital_cents": int(db.meta("initial_capital_cents") or 0),
            "capital_cents": capital,
            "total_cash_cents": total_cash,
            "available_cash_cents": total_cash - reserves - holds,
            "reserves_cents": reserves,
            "reserve_protected_cents": bal.get(RESERVE_PROTECTED, 0),
            "reserve_profit_cents": bal.get(RESERVE_PROFIT, 0),
            "holds_cents": holds,
            "engaged_project_budgets_cents": project_cash,
            "revenue_cents": revenue,
            "expenses_cents": expenses,
            "net_income_cents": revenue - expenses,
            "unpaid_invoices_cents": unpaid,
            "investments_cents": investments,
            "refunds_cents": bal.get("expense:refunds", 0),
            "fees_cents": bal.get("expense:fees", 0),
            "api_costs_cents": bal.get("expense:api", 0),
            "envelopes": {
                "ai": bal.get(ENV_AI, 0), "tools": bal.get(ENV_TOOLS, 0),
                "experiments": bal.get(ENV_EXPERIMENTS, 0), "unallocated": bal.get(CASH_UNALLOCATED, 0),
            },
            "funds": {"growth": bal.get(FUND_GROWTH, 0), "new_ventures": bal.get(FUND_NEW_VENTURES, 0),
                      "agents": bal.get(FUND_AGENTS, 0)},
            "daily_spent_cents": self.guard.spent_today(),
            "daily_holds_cents": self.guard.holds_today(),
            "daily_limit_cents": self.limits.daily_spend_limit_cents,
            "balances": bal,
            "equation_ok": total_cash == capital + revenue - expenses,
        }
