"""Sauvegardes cohérentes de la base (API de sauvegarde SQLite, à chaud)."""
from __future__ import annotations

import sqlite3
from pathlib import Path

from ..db.connection import Database
from . import audit_log


def backup(db: Database, dest_dir: Path | None = None, label: str = "manual") -> Path:
    dest_dir = Path(dest_dir or db.path.parent / "backups")
    dest_dir.mkdir(parents=True, exist_ok=True)
    stamp = db.now().replace(":", "").replace("-", "").replace(".", "")[:15]
    dest = dest_dir / f"{db.environment}-{stamp}-{label}.db"
    target = sqlite3.connect(str(dest))
    try:
        db.conn.backup(target)
    finally:
        target.close()
    audit_log.log_event(db, "system", "backup_created", details={"path": str(dest), "label": label})
    return dest


def latest_backup(db: Database) -> Path | None:
    d = db.path.parent / "backups"
    files = sorted(d.glob(f"{db.environment}-*.db")) if d.exists() else []
    return files[-1] if files else None
