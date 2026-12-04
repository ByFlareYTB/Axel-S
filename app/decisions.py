"""Registre immuable des décisions (qui, quoi, pourquoi)."""
from __future__ import annotations

from typing import Any

from .db.connection import Database, dumps, new_id
from .errors import ValidationError


def record(db: Database, actor, decision_type: str, summary: str, justification: str, *,
           subject_type: str | None = None, subject_id: str | None = None,
           data: dict[str, Any] | None = None, mission_id: str | None = None) -> str:
    if not justification or len(justification.strip()) < 10:
        raise ValidationError("Toute décision doit être justifiée (10 caractères minimum)")
    did = new_id("dec")
    with db.transaction() as conn:
        conn.execute(
            """INSERT INTO decisions(id, actor, decision_type, subject_type, subject_id, summary, justification,
                                     data, mission_id, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)""",
            (did, str(actor), decision_type, subject_type, subject_id, summary.strip()[:500],
             justification.strip()[:4000], dumps(data or {}), mission_id, db.now()))
    return did
