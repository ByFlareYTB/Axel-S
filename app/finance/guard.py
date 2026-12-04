"""Contrôle budgétaire INDÉPENDANT du modèle IA.

Toutes les vérifications sont faites par du code déterministe, à l'intérieur
de la même transaction ``BEGIN IMMEDIATE`` que l'écriture qu'elles autorisent :
deux dépenses concurrentes ne peuvent donc pas consommer la même trésorerie.
Les plafonds viennent d'un objet ``Limits`` gelé chargé depuis le fichier du
propriétaire ; aucun outil d'agent ne permet de les modifier.
"""
from __future__ import annotations

from ..actors import Actor
from ..config import Limits
from ..db.connection import Database
from ..errors import InsufficientFunds, PermissionDenied, PolicyViolation, ValidationError
from ..security import approvals, kill_switch
from . import ledger
from .ledger import SPEND_KINDS


class Guard:
    def __init__(self, db: Database, limits: Limits):
        self.db = db
        self.limits = limits

    # ------------------------------------------------------------ état global
    def assert_can_operate(self, actor: Actor) -> None:
        """Les agents et le système sont bloqués par l'arrêt d'urgence.
        Le propriétaire garde la main (pour enregistrer, corriger, lever l'arrêt)."""
        if not actor.is_owner:
            kill_switch.assert_running(self.db)

    # -------------------------------------------------------------- quotidien
    def spent_today(self) -> int:
        q = f"SELECT SUM(amount_cents) FROM journal_entries WHERE effective_date=? AND kind IN ({','.join('?'*len(SPEND_KINDS))})"
        posted = int(self.db.scalar(q, (self.db.today(), *SPEND_KINDS), 0))
        reversed_ = int(self.db.scalar(
            """SELECT SUM(r.amount_cents) FROM journal_entries r JOIN journal_entries o ON o.id = r.reverses_entry_id
               WHERE r.kind='reversal' AND r.effective_date=? AND o.kind IN ({})""".format(','.join('?'*len(SPEND_KINDS))),
            (self.db.today(), *SPEND_KINDS), 0))
        return max(0, posted - reversed_)

    def holds_today(self) -> int:
        return int(self.db.scalar(
            "SELECT SUM(amount_cents) FROM budget_holds WHERE status IN ('active','unreconciled') AND effective_date=?",
            (self.db.today(),), 0))

    def daily_remaining(self) -> int:
        return self.limits.daily_spend_limit_cents - self.spent_today() - self.holds_today()

    def check_daily(self, amount: int, *, project_id: str | None = None, allow_exceptional: bool = True) -> str | None:
        """Retourne l'id d'une autorisation exceptionnelle utilisée, ou None."""
        if amount <= self.daily_remaining():
            return None
        if allow_exceptional:
            apr = approvals.find_usable(self.db, "exceptional_spend", min_amount=amount, project_id=project_id)
            if apr is not None:
                return apr["id"]
        raise PolicyViolation(
            "daily_limit_exceeded",
            f"Plafond quotidien de {self.limits.daily_spend_limit_cents} cents atteint "
            f"(déjà engagé aujourd'hui: {self.spent_today() + self.holds_today()}, demandé: {amount}). "
            "Une autorisation exceptionnelle du propriétaire est requise.",
            amount_cents=amount,
        )

    # ------------------------------------------------------------- comptes
    def check_source(self, account: str, actor: Actor) -> None:
        row = ledger.account_row(self.db, account)
        if row is None:
            raise ValidationError(f"Compte source inconnu: {account}")
        if row["type"] != "asset":
            raise ValidationError("Une dépense doit être financée par un compte de trésorerie")
        if row["protected"] and not actor.is_owner:
            raise PolicyViolation("protected_reserve", "La réserve protégée est inaccessible aux agents")

    def check_available(self, account: str, amount: int) -> None:
        avail = ledger.available(self.db, account)
        if amount > avail:
            raise InsufficientFunds(
                f"Fonds insuffisants sur {account}: disponible {avail}, demandé {amount}",
                account=account, available_cents=avail, amount_cents=amount,
            )

    # ------------------------------------------------------------- projets
    def project(self, project_id: str):
        row = self.db.one("SELECT * FROM projects WHERE id=?", (project_id,))
        if row is None:
            raise ValidationError(f"Projet inconnu: {project_id}")
        return row

    def check_project_active(self, project_id: str):
        row = self.project(project_id)
        if row["status"] != "active":
            raise PolicyViolation("project_not_active", f"Le projet {row['name']} est {row['status']}")
        return row

    def project_allocated_total(self, project_id: str) -> int:
        """Total des fonds internes alloués au projet (hors revenus)."""
        acct = ledger.project_cash_account(project_id)
        allocated = int(self.db.scalar(
            """SELECT SUM(l.amount_cents) FROM ledger_lines l JOIN journal_entries e ON e.id = l.entry_id
               WHERE l.account_code=? AND e.kind IN ('allocation','investment') AND l.amount_cents > 0""",
            (acct,), 0))
        returned = int(self.db.scalar(
            """SELECT SUM(-l.amount_cents) FROM ledger_lines l JOIN journal_entries e ON e.id = l.entry_id
               WHERE l.account_code=? AND e.kind IN ('allocation') AND l.amount_cents < 0""",
            (acct,), 0))
        return allocated - returned

    def check_experiment_cap(self, project_id: str, amount: int) -> None:
        row = self.project(project_id)
        if row["stage"] != "experiment":
            return
        total = self.project_allocated_total(project_id) + amount
        if total > self.limits.max_per_experiment_cents:
            raise PolicyViolation(
                "experiment_cap_exceeded",
                f"Une expérience commerciale ne peut recevoir plus de {self.limits.max_per_experiment_cents} cents "
                f"(total demandé: {total})",
                project_id=project_id, amount_cents=amount,
            )

    def check_single_investment(self, amount: int) -> None:
        if amount > self.limits.max_single_investment_cents:
            raise PolicyViolation(
                "investment_cap_exceeded",
                f"Investissement unitaire limité à {self.limits.max_single_investment_cents} cents (demandé {amount})",
            )

    # -------------------------------------------------------------- agents
    def agent_spent_cents(self, agent_id: str) -> int:
        return int(self.db.scalar(
            "SELECT SUM(amount_cents) FROM journal_entries WHERE kind='api_usage' AND agent_id=?", (agent_id,), 0))

    def agent_held_cents(self, agent_id: str) -> int:
        return int(self.db.scalar(
            "SELECT SUM(amount_cents) FROM budget_holds WHERE agent_id=? AND purpose='api_call' AND status IN ('active','unreconciled')",
            (agent_id,), 0))

    def agent_remaining_cents(self, agent_id: str) -> int:
        row = self.db.one("SELECT budget_cap_cents FROM agents WHERE id=?", (agent_id,))
        if row is None:
            raise ValidationError(f"Agent inconnu: {agent_id}")
        return row["budget_cap_cents"] - self.agent_spent_cents(agent_id) - self.agent_held_cents(agent_id)

    def check_agent_active(self, agent_id: str):
        row = self.db.one("SELECT * FROM agents WHERE id=?", (agent_id,))
        if row is None:
            raise ValidationError(f"Agent inconnu: {agent_id}")
        if row["status"] != "active":
            raise PermissionDenied(f"L'agent {row['name']} est {row['status']} : aucune mission possible",
                                   agent_id=agent_id)
        return row

    def check_agent_budget(self, agent_id: str, amount: int) -> None:
        remaining = self.agent_remaining_cents(agent_id)
        if amount > remaining:
            raise PolicyViolation(
                "agent_budget_exceeded",
                f"Budget IA de l'agent dépassé : restant {remaining} cents, requis {amount}",
                agent_id=agent_id, remaining_cents=remaining, amount_cents=amount,
            )

    def agents_committed_cents(self) -> int:
        """Somme des budgets IA restants des agents non terminés (doit être couverte par l'enveloppe IA)."""
        total = 0
        for r in self.db.all("SELECT id, budget_cap_cents FROM agents WHERE status != 'terminated'"):
            total += max(0, r["budget_cap_cents"] - self.agent_spent_cents(r["id"]))
        return total

    def ai_envelope_spare_cents(self) -> int:
        return ledger.balance(self.db, ledger.ENV_AI) - self.agents_committed_cents()
