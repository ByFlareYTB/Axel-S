"""Cadre commun des audits.

Principes :
* chaque contrôle inspecte la base RÉELLEMENT utilisée et/ou le code chargé ;
* aucun contrôle n'est « vert » parce qu'une fonction existe : on vérifie des
  données, on recalcule, ou on SONDE activement (tentative d'attaque) sur une
  COPIE de la base, jamais sur l'original ;
* statut global : FAIL si un contrôle échoue, WARN si avertissement, sinon PASS.
"""
from __future__ import annotations

import argparse
import json
import shutil
import sqlite3
import sys
import tempfile
import traceback
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable, Iterator

from ..config import CONFIG_DIR, ROOT, default_db_path, load_limits, load_settings
from ..db.connection import Database

REPORTS_DIR = ROOT / "audit" / "reports"


@dataclass
class Check:
    name: str
    status: str  # PASS | FAIL | WARN | SKIP
    detail: str = ""
    evidence: dict = field(default_factory=dict)


@dataclass
class Report:
    name: str
    environment: str
    db_path: str
    checks: list[Check] = field(default_factory=list)

    @property
    def status(self) -> str:
        st = [c.status for c in self.checks]
        if "FAIL" in st:
            return "FAIL"
        if "WARN" in st:
            return "WARN"
        return "PASS"

    def add(self, name: str, ok: bool | None, detail: str = "", warn: bool = False, **evidence) -> Check:
        if ok is None:
            status = "SKIP"
        elif ok:
            status = "PASS"
        else:
            status = "WARN" if warn else "FAIL"
        c = Check(name, status, detail, evidence)
        self.checks.append(c)
        return c

    def run(self, name: str, fn: Callable[[], tuple[bool | None, str] | tuple[bool | None, str, dict]],
            warn: bool = False) -> None:
        try:
            res = fn()
            ok, detail = res[0], res[1]
            ev = res[2] if len(res) > 2 else {}
            self.add(name, ok, detail, warn=warn, **ev)
        except Exception as e:  # un contrôle qui plante est un échec, pas un succès
            self.add(name, False, f"Exception pendant le contrôle: {type(e).__name__}: {e}",
                     trace=traceback.format_exc()[-1500:])

    def to_dict(self) -> dict:
        return {"name": self.name, "status": self.status, "environment": self.environment, "db_path": self.db_path,
                "counts": {s: sum(1 for c in self.checks if c.status == s) for s in ("PASS", "FAIL", "WARN", "SKIP")},
                "checks": [asdict(c) for c in self.checks]}


@contextmanager
def probe_copy(db: Database) -> Iterator[Database]:
    """Copie cohérente de la base pour des sondes actives (jamais sur l'original)."""
    tmp = Path(tempfile.mkdtemp(prefix="audit_probe_"))
    path = tmp / "probe.db"
    target = sqlite3.connect(str(path))
    try:
        db.conn.backup(target)
    finally:
        target.close()
    copy = Database(path, db.environment, clock=db.clock)
    try:
        yield copy
    finally:
        copy.close()
        shutil.rmtree(tmp, ignore_errors=True)


def open_db(environment: str, db_path: str | None) -> Database:
    path = Path(db_path) if db_path else default_db_path(environment)
    if not path.exists():
        raise SystemExit(f"Base introuvable: {path}. Initialisez-la : python -m app init --env {environment}")
    return Database(path, environment)


def print_report(report: Report) -> None:
    icons = {"PASS": "[OK]  ", "FAIL": "[ÉCHEC]", "WARN": "[AVERT]", "SKIP": "[SAUTÉ]"}
    print(f"\n=== AUDIT {report.name.upper()} — environnement {report.environment} — {report.db_path}")
    for c in report.checks:
        print(f"{icons[c.status]} {c.name}: {c.detail}")
    d = report.to_dict()["counts"]
    print(f"--- Résultat: {report.status}  (PASS {d['PASS']}, FAIL {d['FAIL']}, WARN {d['WARN']}, SKIP {d['SKIP']})")


def save_report(report: Report) -> Path:
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    out = REPORTS_DIR / f"{report.name}-{report.environment}.json"
    out.write_text(json.dumps(report.to_dict(), ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    return out


def cli(name: str, run: Callable[[Database, object, object], Report], argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog=f"python -m app.audit.{name}", description=f"Audit {name}")
    ap.add_argument("--env", default="simulation", choices=["live", "simulation", "test"])
    ap.add_argument("--db", default=None, help="chemin de la base (défaut: data/<env>.db)")
    ap.add_argument("--json", action="store_true", help="sortie JSON")
    ap.add_argument("--config-dir", default=None)
    args = ap.parse_args(argv)
    cfg = Path(args.config_dir) if args.config_dir else CONFIG_DIR
    limits = load_limits(cfg / "limits.json")
    settings = load_settings(cfg / "settings.json")
    db = open_db(args.env, args.db)
    report = run(db, limits, settings)
    save_report(report)
    if args.json:
        print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2, default=str))
    else:
        print_report(report)
    return 1 if report.status == "FAIL" else 0
