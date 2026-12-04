"""Journal d'audit en ajout seul, chaîné par empreintes SHA-256.

Chaque événement contient l'empreinte du précédent : toute modification ou
suppression a posteriori (hors triggers, ex. édition directe du fichier) casse
la chaîne et est détectée par ``python -m app.audit.security``.
"""
from __future__ import annotations

import hashlib
from typing import Any

from ..db.connection import Database, dumps, new_id

GENESIS_HASH = "0" * 64

SEVERITIES = ("info", "warning", "alert", "critical")


def _compute_hash(prev_hash: str, record: dict) -> str:
    return hashlib.sha256((prev_hash + dumps(record)).encode("utf-8")).hexdigest()


def log_event(
    db: Database,
    actor: str,
    event_type: str,
    *,
    severity: str = "info",
    subject_type: str | None = None,
    subject_id: str | None = None,
    details: dict[str, Any] | None = None,
) -> str:
    if severity not in SEVERITIES:
        raise ValueError(f"Sévérité inconnue: {severity}")
    with db.transaction() as conn:
        row = conn.execute("SELECT hash FROM audit_log ORDER BY seq DESC LIMIT 1").fetchone()
        prev_hash = row["hash"] if row else GENESIS_HASH
        record = {
            "id": new_id("evt"),
            "created_at": db.now(),
            "actor": str(actor),
            "event_type": event_type,
            "severity": severity,
            "subject_type": subject_type,
            "subject_id": subject_id,
            "details": dumps(details or {}),
        }
        h = _compute_hash(prev_hash, record)
        conn.execute(
            """INSERT INTO audit_log(id, created_at, actor, event_type, severity, subject_type,
                                     subject_id, details, prev_hash, hash)
               VALUES (:id, :created_at, :actor, :event_type, :severity, :subject_type,
                       :subject_id, :details, :prev_hash, :hash)""",
            {**record, "prev_hash": prev_hash, "hash": h},
        )
    return record["id"]


def verify_chain(db: Database) -> tuple[bool, list[str]]:
    """Recalcule toute la chaîne. Retourne (ok, problèmes)."""
    problems: list[str] = []
    prev = GENESIS_HASH
    for row in db.all("SELECT * FROM audit_log ORDER BY seq"):
        record = {
            "id": row["id"],
            "created_at": row["created_at"],
            "actor": row["actor"],
            "event_type": row["event_type"],
            "severity": row["severity"],
            "subject_type": row["subject_type"],
            "subject_id": row["subject_id"],
            "details": row["details"],
        }
        if row["prev_hash"] != prev:
            problems.append(f"seq {row['seq']}: prev_hash rompu")
        expected = _compute_hash(row["prev_hash"], record)
        if expected != row["hash"]:
            problems.append(f"seq {row['seq']}: empreinte invalide (contenu modifié)")
        prev = row["hash"]
    return (not problems, problems)
