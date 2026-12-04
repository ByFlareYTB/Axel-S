"""Gestion du portefeuille d'entreprises (projets).

Chaque projet possède : identifiant, activité, budget (compte de trésorerie
dédié), responsable IA, comptabilité (écritures étiquetées), clients,
revenus, dépenses, bénéfices, indicateurs et statut. Toute décision est
enregistrée et justifiée dans ``decisions``.
"""
from __future__ import annotations

from ..actors import Actor
from ..config import Limits
from ..db.connection import Database, dumps, new_id
from ..decisions import record as record_decision
from ..errors import PermissionDenied, PolicyViolation, ValidationError
from ..finance import ledger
from ..finance.ledger import ENV_EXPERIMENTS, project_cash_account
from ..finance.treasury import Treasury
from ..security import audit_log
from ..security.refusals import guarded


class ProjectService:
    def __init__(self, db: Database, limits: Limits, treasury: Treasury | None = None):
        self.db = db
        self.limits = limits
        self.treasury = treasury or Treasury(db, limits)

    def get(self, project_id: str):
        row = self.db.one("SELECT * FROM projects WHERE id=?", (project_id,))
        if row is None:
            raise ValidationError(f"Projet inconnu: {project_id}")
        return row

    def create(self, actor: Actor, *, name: str, activity: str, justification: str, budget_cents: int = 0,
               description: str = "", lead_agent_id: str | None = None, source: str = ENV_EXPERIMENTS,
               kpis: dict | None = None, mission_id: str | None = None, funding_kind: str = "allocation") -> str:
        with guarded(self.db, actor, "create_project", name=name, budget_cents=budget_cents):
            if not name or len(name.strip()) < 2:
                raise ValidationError("Nom de projet invalide")
            if not activity or len(activity.strip()) < 5:
                raise ValidationError("Activité du projet obligatoire")
            if not justification or len(justification.strip()) < 10:
                raise ValidationError("Justification obligatoire")
            if budget_cents < 0:
                raise ValidationError("Budget négatif")
            if budget_cents > self.limits.max_per_experiment_cents:
                raise PolicyViolation("experiment_cap_exceeded",
                                      f"Budget initial limité à {self.limits.max_per_experiment_cents} cents par expérience")
            if lead_agent_id and self.db.one("SELECT 1 FROM agents WHERE id=?", (lead_agent_id,)) is None:
                raise ValidationError("Responsable IA inconnu")
            if self.db.one("SELECT 1 FROM projects WHERE name=?", (name.strip(),)):
                raise ValidationError(f"Un projet nommé {name!r} existe déjà")
            pid = new_id("prj")
            with self.db.transaction():
                self.treasury.guard.assert_can_operate(actor)
                self.db.conn.execute(
                    """INSERT INTO projects(id, name, activity, description, stage, status, lead_agent_id, created_by,
                                            justification, kpis, created_at, updated_at)
                       VALUES (?,?,?,?,'experiment','active',?,?,?,?,?,?)""",
                    (pid, name.strip(), activity.strip(), description.strip(), lead_agent_id, str(actor),
                     justification.strip(), dumps(kpis or {}), self.db.now(), self.db.now()))
                ledger.ensure_project_account(self.db, pid, name.strip())
                if budget_cents > 0:
                    self.treasury.allocate_to_project(actor, project_id=pid, amount_cents=budget_cents,
                                                      source=source, justification=f"Budget initial: {justification}",
                                                      kind=funding_kind)
                record_decision(self.db, actor, "project_created", f"Création du projet {name}", justification,
                                subject_type="project", subject_id=pid,
                                data={"budget_cents": budget_cents, "activity": activity}, mission_id=mission_id)
                audit_log.log_event(self.db, str(actor), "project_created", subject_type="project", subject_id=pid,
                                    details={"name": name, "budget_cents": budget_cents})
            return pid

    def set_status(self, actor: Actor, project_id: str, status: str, justification: str,
                   mission_id: str | None = None) -> None:
        if status not in ("active", "suspended", "closed"):
            raise ValidationError("Statut invalide")
        with guarded(self.db, actor, f"project_{status}", project_id=project_id):
            proj = self.get(project_id)
            if proj["status"] == "closed":
                raise PolicyViolation("project_closed", "Un projet fermé ne peut pas être rouvert")
            with self.db.transaction():
                self.treasury.guard.assert_can_operate(actor)
                self.db.conn.execute(
                    "UPDATE projects SET status=?, updated_at=?, closed_at=? WHERE id=?",
                    (status, self.db.now(), self.db.now() if status == "closed" else None, project_id))
                if status == "closed":
                    remaining = ledger.available(self.db, project_cash_account(project_id))
                    if remaining > 0:
                        self.treasury.release_project_funds(
                            actor, project_id=project_id, amount_cents=remaining,
                            justification=f"Clôture du projet {proj['name']}")
                record_decision(self.db, actor, f"project_{status}", f"Projet {proj['name']} → {status}",
                                justification, subject_type="project", subject_id=project_id, mission_id=mission_id)

    def promote(self, actor: Actor, project_id: str, justification: str) -> None:
        """Passage du stade 'expérience' au stade 'actif' : uniquement si le projet est rentable."""
        proj = self.get(project_id)
        perf = self.performance(project_id)
        if perf["revenue_cents"] <= 0 or perf["net_profit_cents"] <= 0:
            raise PolicyViolation("project_not_profitable", "Promotion refusée : aucun bénéfice encaissé")
        with self.db.transaction():
            self.db.conn.execute("UPDATE projects SET stage='active', updated_at=? WHERE id=?", (self.db.now(), project_id))
            record_decision(self.db, actor, "project_promoted", f"Projet {proj['name']} rentable → stade actif",
                            justification, subject_type="project", subject_id=project_id, data=perf)

    def adjust_budget(self, actor: Actor, project_id: str, delta_cents: int, justification: str,
                      source: str = ENV_EXPERIMENTS, mission_id: str | None = None) -> str:
        if delta_cents == 0:
            raise ValidationError("Variation nulle")
        if delta_cents > 0:
            eid = self.treasury.allocate_to_project(actor, project_id=project_id, amount_cents=delta_cents,
                                                    source=source, justification=justification)
        else:
            eid = self.treasury.release_project_funds(actor, project_id=project_id, amount_cents=-delta_cents,
                                                      justification=justification)
        record_decision(self.db, actor, "project_budget_changed", f"Budget projet {delta_cents:+d} cents",
                        justification, subject_type="project", subject_id=project_id,
                        data={"delta_cents": delta_cents, "entry_id": eid}, mission_id=mission_id)
        return eid

    def performance(self, project_id: str) -> dict:
        db = self.db
        rev = int(db.scalar(
            """SELECT SUM(-l.amount_cents) FROM ledger_lines l JOIN journal_entries e ON e.id=l.entry_id
               JOIN accounts a ON a.code=l.account_code WHERE e.project_id=? AND a.type='revenue'""", (project_id,), 0))
        exp = int(db.scalar(
            """SELECT SUM(l.amount_cents) FROM ledger_lines l JOIN journal_entries e ON e.id=l.entry_id
               JOIN accounts a ON a.code=l.account_code WHERE e.project_id=? AND a.type='expense'""", (project_id,), 0))
        allocated = self.treasury.guard.project_allocated_total(project_id)
        cash = ledger.balance(db, project_cash_account(project_id))
        clients = int(db.scalar("SELECT COUNT(*) FROM contacts WHERE project_id=?", (project_id,), 0))
        unpaid = int(db.scalar("SELECT SUM(amount_cents) FROM invoices WHERE project_id=? AND status='issued'",
                               (project_id,), 0))
        return {
            "project_id": project_id,
            "revenue_cents": rev,
            "expenses_cents": exp,
            "net_profit_cents": rev - exp,
            "allocated_cents": allocated,
            "cash_cents": cash,
            "margin_bp": ((rev - exp) * 10000 // rev) if rev else None,
            "roi_on_allocation_bp": ((rev - exp) * 10000 // allocated) if allocated else None,
            "contacts": clients,
            "unpaid_invoices_cents": unpaid,
        }

    def list(self, status: str | None = None):
        if status:
            return self.db.all("SELECT * FROM projects WHERE status=? ORDER BY created_at", (status,))
        return self.db.all("SELECT * FROM projects ORDER BY created_at")
