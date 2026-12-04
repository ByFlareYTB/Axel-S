"""Exécute la suite de tests et produit des résultats VÉRIFIABLES.

    python scripts/run_tests.py            # toute la suite (le test API réel reste désactivé)
    python scripts/run_tests.py -k finance # arguments transmis à pytest

Sorties :
* audit/reports/tests.json  — résumé machine (lu par l'audit complet et le tableau de bord) ;
* audit/TEST_RESULTS.md     — rapport lisible, GÉNÉRÉ à partir du rapport JUnit de pytest
                               (aucun chiffre n'est écrit à la main).
Code de sortie = celui de pytest.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import platform
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REPORTS = ROOT / "audit" / "reports"
MD = ROOT / "audit" / "TEST_RESULTS.md"

SECTIONS = {
    "test_finance.py": "Section 14 — Trésorerie",
    "test_agents.py": "Section 13 — Multi-agents",
    "test_reinvestment.py": "Sections 6 et 15 — Réinvestissement et scénario",
    "test_adversarial.py": "Section 16 — Tests adverses",
    "test_business_tools.py": "Sections 7 à 9 — Outils métier, conformité, sécurité",
    "test_audit_commands.py": "Section 12 — Commandes d'audit",
    "test_dashboard.py": "Section 11 — Tableau de bord",
    "test_cli.py": "Ligne de commande (propriétaire)",
    "test_real_api.py": "Intégration API Anthropic réelle (payant, désactivé par défaut)",
}


def _case_file(case: ET.Element) -> str:
    cls = case.get("classname", "")
    mod = cls.split(".")[1] if cls.startswith("tests.") else cls.split(".")[0]
    return f"{mod}.py"


def parse(junit: Path) -> dict:
    root = ET.parse(junit).getroot()
    suites = [root] if root.tag == "testsuite" else list(root.iter("testsuite"))
    cases = []
    for s in suites:
        for c in s.iter("testcase"):
            status, message = "passed", ""
            for tag in ("failure", "error", "skipped"):
                el = c.find(tag)
                if el is not None:
                    status = {"failure": "failed", "error": "error", "skipped": "skipped"}[tag]
                    message = (el.get("message") or el.text or "").strip()
                    break
            cases.append({"file": _case_file(c), "name": c.get("name"), "status": status,
                          "time": float(c.get("time", 0) or 0), "message": message[:1000],
                          "nodeid": f"tests/{_case_file(c)}::{c.get('name')}"})
    count = lambda st: sum(1 for c in cases if c["status"] == st)  # noqa: E731
    return {"total": len(cases), "passed": count("passed"), "failed": count("failed"), "errors": count("error"),
            "skipped": count("skipped"), "cases": cases,
            "failures": [{"nodeid": c["nodeid"], "message": c["message"]} for c in cases
                         if c["status"] in ("failed", "error")]}


def write_markdown(summary: dict) -> None:
    icon = {"passed": "✅", "failed": "❌", "error": "💥", "skipped": "⏭️"}
    lines = [
        "# Résultats des tests",
        "",
        "> Fichier GÉNÉRÉ par `python scripts/run_tests.py` à partir du rapport JUnit de pytest.",
        "> Ne pas éditer à la main : relancer la commande pour le mettre à jour.",
        "",
        f"- Exécution : {summary['finished_at']} (durée {summary['duration_s']:.1f} s)",
        f"- Environnement : Python {summary['python']}, SQLite {summary['sqlite']}, {summary['platform']}",
        f"- Commande : `{summary['command']}`",
        f"- **Total {summary['total']} — réussis {summary['passed']}, échoués {summary['failed']}, "
        f"erreurs {summary['errors']}, ignorés {summary['skipped']}**",
        "",
        "Tous les appels IA de la suite sont SIMULÉS (clients scriptés ou factices) : aucun crédit n'est dépensé.",
        "Le seul test qui appelle l'API réelle est ignoré par défaut (voir la dernière section).",
        "",
    ]
    if summary["failures"]:
        lines += ["## Échecs", ""]
        for f in summary["failures"]:
            lines.append(f"- `{f['nodeid']}` — {f['message'][:300].replace('|', '/')}")
        lines.append("")
    by_file: dict[str, list] = {}
    for c in summary["cases"]:
        by_file.setdefault(c["file"], []).append(c)
    lines += ["## Synthèse par domaine", "", "| Fichier | Domaine | Réussis | Échoués | Ignorés |", "|---|---|---:|---:|---:|"]
    for f in sorted(by_file, key=lambda x: list(SECTIONS).index(x) if x in SECTIONS else 99):
        cs = by_file[f]
        lines.append(f"| `tests/{f}` | {SECTIONS.get(f, '—')} | {sum(c['status'] == 'passed' for c in cs)} | "
                     f"{sum(c['status'] in ('failed', 'error') for c in cs)} | {sum(c['status'] == 'skipped' for c in cs)} |")
    lines.append("")
    for f in sorted(by_file, key=lambda x: list(SECTIONS).index(x) if x in SECTIONS else 99):
        lines += [f"## {SECTIONS.get(f, f)} — `tests/{f}`", ""]
        for c in by_file[f]:
            extra = f" — {c['message'][:200]}" if c["status"] != "passed" and c["message"] else ""
            lines.append(f"- {icon[c['status']]} `{c['name']}` ({c['time']:.2f} s){extra}")
        lines.append("")
    MD.write_text("\n".join(lines), encoding="utf-8")


def main(argv: list[str]) -> int:
    import sqlite3
    REPORTS.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="entrepreneur_tests_") as d:
        junit = Path(d) / "junit.xml"
        cmd = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", f"--junitxml={junit}", *argv]
        env = dict(os.environ)
        # les tests s'isolent eux-mêmes (répertoires temporaires) ; ceci est une sécurité supplémentaire
        env.setdefault("ENTREPRENEUR_DATA_DIR", str(Path(d) / "data"))
        env.setdefault("ENTREPRENEUR_WORKSPACE_DIR", str(Path(d) / "ws"))
        start = dt.datetime.now(dt.timezone.utc)
        proc = subprocess.run(cmd, cwd=ROOT, env=env)
        end = dt.datetime.now(dt.timezone.utc)
        if not junit.exists():
            print("pytest n'a produit aucun rapport JUnit", file=sys.stderr)
            return proc.returncode or 1
        summary = parse(junit)
    summary.update(finished_at=end.isoformat(timespec="seconds"), duration_s=(end - start).total_seconds(),
                   exit_code=proc.returncode, python=platform.python_version(), sqlite=sqlite3.sqlite_version,
                   platform=platform.platform(terse=True),
                   command="python scripts/run_tests.py" + (" " + " ".join(argv) if argv else ""),
                   partial=bool(argv))
    (REPORTS / "tests.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    if not argv:  # le rapport public ne reflète que des exécutions COMPLÈTES
        write_markdown(summary)
    print(f"\nTests : {summary['passed']} réussis, {summary['failed']} échoués, {summary['errors']} erreurs, "
          f"{summary['skipped']} ignorés (total {summary['total']}). Rapport : "
          f"{'audit/TEST_RESULTS.md' if not argv else 'audit/reports/tests.json (exécution partielle)'}")
    return proc.returncode


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
