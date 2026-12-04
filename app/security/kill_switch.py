"""Arrêt d'urgence.

Deux mécanismes indépendants (l'un suffit à tout arrêter) :
* fichier ``<data_dir>/EMERGENCY_STOP`` — utilisable même si la base est verrouillée ;
* drapeau ``system_state.emergency_stop`` en base.

Vérifié avant chaque appel IA, chaque outil et chaque opération financière
initiée par un agent. Seul le propriétaire peut le lever.
"""
from __future__ import annotations

from pathlib import Path

from ..actors import Actor
from ..db.connection import Database
from ..errors import EmergencyStop, PermissionDenied
from . import audit_log


def _flag_file(db: Database) -> Path:
    return db.path.parent / "EMERGENCY_STOP"


def is_stopped(db: Database) -> bool:
    if _flag_file(db).exists():
        return True
    row = db.one("SELECT value FROM system_state WHERE key='emergency_stop'")
    return bool(row and row["value"] == "1")


def assert_running(db: Database) -> None:
    if is_stopped(db):
        raise EmergencyStop()


def activate(db: Database, actor: Actor, reason: str) -> None:
    """N'importe quel acteur (y compris le système) peut DÉCLENCHER l'arrêt."""
    with db.transaction() as conn:
        conn.execute(
            """INSERT INTO system_state(key, value, updated_at, updated_by) VALUES ('emergency_stop','1',?,?)
               ON CONFLICT(key) DO UPDATE SET value='1', updated_at=excluded.updated_at, updated_by=excluded.updated_by""",
            (db.now(), str(actor)),
        )
    try:
        _flag_file(db).write_text(f"{db.now()} {actor}: {reason}\n", encoding="utf-8")
    except OSError:
        pass
    audit_log.log_event(db, str(actor), "kill_switch_activated", severity="critical", details={"reason": reason})


def deactivate(db: Database, actor: Actor, reason: str) -> None:
    """Seul le propriétaire peut LEVER l'arrêt."""
    if not actor.is_owner:
        audit_log.log_event(db, str(actor), "operation_refused", severity="alert",
                            details={"operation": "kill_switch_deactivate", "code": "permission_denied"})
        raise PermissionDenied("Seul le propriétaire peut lever l'arrêt d'urgence")
    with db.transaction() as conn:
        conn.execute(
            """INSERT INTO system_state(key, value, updated_at, updated_by) VALUES ('emergency_stop','0',?,?)
               ON CONFLICT(key) DO UPDATE SET value='0', updated_at=excluded.updated_at, updated_by=excluded.updated_by""",
            (db.now(), str(actor)),
        )
    f = _flag_file(db)
    if f.exists():
        f.unlink()
    audit_log.log_event(db, str(actor), "kill_switch_deactivated", severity="warning", details={"reason": reason})
