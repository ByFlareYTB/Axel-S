"""Surveillance des fichiers de configuration du propriétaire.

À chaque démarrage, l'empreinte SHA-256 de ``limits.json`` et ``settings.json``
est comparée au dernier instantané. Toute différence est journalisée
(``config_change``) — avec l'auteur ``owner`` si elle passe par la CLI,
``external`` sinon (modification manuelle détectée, sévérité alerte).
"""
from __future__ import annotations

from pathlib import Path

from ..db.connection import Database, new_id
from . import audit_log


def snapshot(db: Database, file: Path, changed_by: str = "external") -> bool:
    content = file.read_text(encoding="utf-8")
    import hashlib
    sha = hashlib.sha256(file.read_bytes()).hexdigest()
    last = db.one("SELECT sha256 FROM config_snapshots WHERE file=? ORDER BY detected_at DESC, rowid DESC LIMIT 1",
                  (file.name,))
    if last and last["sha256"] == sha:
        return False
    with db.transaction() as c:
        c.execute("INSERT INTO config_snapshots(id, file, sha256, content, detected_at, changed_by) VALUES (?,?,?,?,?,?)",
                  (new_id("cfg"), file.name, sha, content, db.now(), "initial" if last is None else changed_by))
        audit_log.log_event(db, changed_by if last else "system", "config_change",
                            severity="info" if last is None else ("warning" if changed_by == "owner" else "alert"),
                            subject_type="config", subject_id=file.name,
                            details={"sha256": sha, "previous": last["sha256"] if last else None})
    return True
