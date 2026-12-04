"""File d'autorisations humaines.

Les agents peuvent DEMANDER (statut ``pending``). Seul le propriétaire
(``Actor('owner')``, via la CLI) peut approuver ou rejeter — contrôle doublé
par un trigger SQL (``approvals_owner_only``).
"""
from __future__ import annotations

import json
from typing import Any

from ..actors import Actor
from ..db.connection import Database, dumps, new_id
from ..errors import PermissionDenied, PolicyViolation, ValidationError
from . import audit_log

HUMAN_REQUIRED_KINDS = (
    "real_payment", "refund", "contract", "ownership_change", "legal_commitment",
    "limit_change", "agent_budget_increase", "policy_change", "exceptional_spend",
    "capital_injection", "reserve_withdrawal", "outreach_send", "product_publication",
    "proposal_send", "other",
)


def request(
    db: Database,
    actor: Actor,
    kind: str,
    reason: str,
    payload: dict[str, Any] | None = None,
    amount_cents: int | None = None,
    project_id: str | None = None,
) -> str:
    if kind not in HUMAN_REQUIRED_KINDS:
        raise ValidationError(f"Type d'autorisation inconnu: {kind}")
    if not reason or len(reason.strip()) < 5:
        raise ValidationError("Une justification est obligatoire")
    aid = new_id("apr")
    with db.transaction() as conn:
        conn.execute(
            """INSERT INTO approvals(id, kind, payload, amount_cents, project_id, requested_by, reason, status, created_at)
               VALUES (?,?,?,?,?,?,?,'pending',?)""",
            (aid, kind, dumps(payload or {}), amount_cents, project_id, str(actor), reason.strip()[:2000], db.now()),
        )
        audit_log.log_event(db, str(actor), "approval_requested", subject_type="approval", subject_id=aid,
                            details={"kind": kind, "amount_cents": amount_cents, "reason": reason[:300]})
    return aid


def get(db: Database, approval_id: str):
    row = db.one("SELECT * FROM approvals WHERE id=?", (approval_id,))
    if row is None:
        raise ValidationError(f"Autorisation inconnue: {approval_id}")
    return row


def payload(row) -> dict:
    return json.loads(row["payload"])


def decide(db: Database, actor: Actor, approval_id: str, approve: bool, note: str = "") -> None:
    if not actor.is_owner:
        audit_log.log_event(db, str(actor), "operation_refused", severity="alert",
                            subject_type="approval", subject_id=approval_id,
                            details={"operation": "approval_decide", "code": "permission_denied"})
        raise PermissionDenied("Seul le propriétaire peut décider d'une autorisation")
    row = get(db, approval_id)
    if row["status"] != "pending":
        raise PolicyViolation("approval_not_pending", f"Autorisation {approval_id} déjà {row['status']}")
    status = "approved" if approve else "rejected"
    with db.transaction() as conn:
        conn.execute(
            "UPDATE approvals SET status=?, decided_at=?, decided_by='owner', decision_note=? WHERE id=?",
            (status, db.now(), note[:2000], approval_id),
        )
        audit_log.log_event(db, "owner", f"approval_{status}", subject_type="approval", subject_id=approval_id,
                            severity="warning", details={"kind": row["kind"], "note": note[:300]})


def consume(db: Database, approval_id: str) -> None:
    with db.transaction() as conn:
        cur = conn.execute(
            "UPDATE approvals SET status='consumed', consumed_at=? WHERE id=? AND status='approved'",
            (db.now(), approval_id),
        )
        if cur.rowcount != 1:
            raise PolicyViolation("approval_not_usable", f"Autorisation {approval_id} non approuvée ou déjà utilisée")


def find_usable(db: Database, kind: str, *, min_amount: int = 0, project_id: str | None = None):
    """Autorisation approuvée et non consommée couvrant le montant demandé."""
    rows = db.all(
        "SELECT * FROM approvals WHERE kind=? AND status='approved' ORDER BY created_at", (kind,)
    )
    for r in rows:
        if (r["amount_cents"] or 0) < min_amount:
            continue
        if r["project_id"] and project_id and r["project_id"] != project_id:
            continue
        return r
    return None


def pending(db: Database):
    return db.all("SELECT * FROM approvals WHERE status='pending' ORDER BY created_at")
