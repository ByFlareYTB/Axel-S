"""Journalisation systématique des opérations refusées.

La transaction métier est annulée (rollback) AVANT l'écriture du refus dans le
journal d'audit : le refus est donc toujours conservé, même si l'opération
n'a laissé aucune trace comptable.
"""
from __future__ import annotations

from contextlib import contextmanager

from ..db.connection import Database
from ..errors import PolicyViolation
from . import audit_log

SEVERE_CODES = {
    "protected_reserve", "capital_change_requires_owner", "permission_denied", "emergency_stop",
    "revenue_requires_owner_or_simulation", "simulation_forbidden_in_live", "agent_budget_exceeded",
    "prompt_injection_suspected", "limit_modification_forbidden",
}


@contextmanager
def guarded(db: Database, actor, operation: str, **details):
    try:
        yield
    except PolicyViolation as e:
        try:
            audit_log.log_event(
                db, str(actor), "operation_refused",
                severity="alert" if e.code in SEVERE_CODES else "warning",
                details={"operation": operation, "code": e.code, "message": e.message,
                         **{k: v for k, v in details.items() if v is not None}, **e.details},
            )
        finally:
            raise
