"""Audit complet : python -m app.audit.full [--env ...] [--db ...] [--with-tests]

Exécute les audits système, finance, agents, réinvestissement et sécurité sur
la même base, puis (option ``--with-tests``) la suite de tests complète.
Statut global = le pire des statuts. Rapport : audit/reports/full-<env>.json."""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

from ..config import CONFIG_DIR, ROOT, load_limits, load_settings
from . import agents, finance, reinvestment, security, system
from .common import REPORTS_DIR, open_db, print_report, save_report

SECTIONS = [("system", system), ("finance", finance), ("agents", agents), ("reinvestment", reinvestment),
            ("security", security)]
ORDER = {"PASS": 0, "SKIP": 0, "WARN": 1, "FAIL": 2}


def run_tests() -> dict:
    """Lance scripts/run_tests.py (pytest) et retourne son résumé JSON."""
    proc = subprocess.run([sys.executable, str(ROOT / "scripts" / "run_tests.py")], cwd=ROOT,
                          capture_output=True, text=True)
    summary_file = ROOT / "audit" / "reports" / "tests.json"
    summary = json.loads(summary_file.read_text(encoding="utf-8")) if summary_file.exists() else {}
    summary["exit_code"] = proc.returncode
    summary["status"] = "PASS" if proc.returncode == 0 else "FAIL"
    return summary


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m app.audit.full", description="Audit complet")
    ap.add_argument("--env", default="simulation", choices=["live", "simulation", "test"])
    ap.add_argument("--db", default=None)
    ap.add_argument("--with-tests", action="store_true", help="exécuter aussi la suite de tests")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    limits = load_limits(CONFIG_DIR / "limits.json")
    settings = load_settings(CONFIG_DIR / "settings.json")
    db = open_db(args.env, args.db)
    results = {}
    worst = "PASS"
    for name, mod in SECTIONS:
        rep = mod.run_checks(db, limits, settings)
        save_report(rep)
        if not args.json:
            print_report(rep)
        results[name] = rep.to_dict()
        if ORDER[rep.status] > ORDER[worst]:
            worst = rep.status
    if args.with_tests:
        t = run_tests()
        results["tests"] = t
        if t["status"] == "FAIL":
            worst = "FAIL"
        if not args.json:
            print(f"\n=== TESTS — {t.get('passed', '?')} réussis, {t.get('failed', '?')} échoués, "
                  f"{t.get('skipped', '?')} ignorés → {t['status']}")
    out = {"environment": db.environment, "db_path": str(db.path), "status": worst,
           "sections": {k: {"status": v["status"], "counts": v.get("counts")} for k, v in results.items()},
           "details": results}
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    (REPORTS_DIR / f"full-{db.environment}.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    if args.json:
        print(json.dumps(out, ensure_ascii=False, indent=2, default=str))
    else:
        print("\n=== SYNTHÈSE DE L'AUDIT COMPLET")
        for k, v in out["sections"].items():
            print(f"  {k:<13} {v['status']}  {v.get('counts') or ''}")
        print(f"--- STATUT GLOBAL: {worst}")
    return 1 if worst == "FAIL" else 0


if __name__ == "__main__":
    sys.exit(main())
