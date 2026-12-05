"""Rapport de vérification à envoyer à Claude — à lancer sur VOTRE machine.

    python scripts/rapport_pc.py            # vérifications gratuites, puis question pour le test payant
    python scripts/rapport_pc.py --payant   # lance aussi le test API réelle sans poser la question
    python scripts/rapport_pc.py --gratuit  # n'exécute jamais le test payant

Écrit ``rapport_pour_claude.txt`` à la racine du projet. Ce fichier ne contient
AUCUN secret : la clé API n'est jamais lue ni affichée (seule sa présence est
signalée), toute chaîne ressemblant à une clé est masquée, et le chemin de votre
dossier personnel est remplacé par « ~ ».

Le test payant appelle réellement Claude (une mission, coût attendu 2 à 5 cents,
plafond 25 cents) sur une base « live » temporaire, jamais sur data/live.db.
Les autres étapes sont gratuites et n'utilisent que des réponses IA simulées.
"""
from __future__ import annotations

import argparse
import collections
import importlib.metadata as md
import os
import platform
import queue
import re
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
OUT = ROOT / "rapport_pour_claude.txt"
SECRET_RE = re.compile(r"sk-ant-[A-Za-z0-9_\-]{6,}")

if hasattr(sys.stdout, "reconfigure"):  # consoles Windows : éviter les erreurs d'encodage
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

LINES: list[str] = []


def say(text: str = "") -> None:
    print(text, flush=True)
    LINES.append(text)


def section(title: str) -> None:
    say()
    say("=" * 78)
    say(title)
    say("=" * 78)


def child_env(**extra: str) -> dict:
    env = dict(os.environ)
    env.update({"PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}, **extra)
    return env


class Interrupted(Exception):
    """Ctrl+C pendant une étape : on arrête et on écrit quand même le rapport partiel."""


def run(cmd: list[str], *, timeout: int, tail: int, **extra_env: str) -> int:
    """Exécute une commande en affichant sa sortie EN DIRECT ; garde les `tail` dernières lignes."""
    say(f"$ {' '.join(cmd[1:]) if cmd[0] == sys.executable else ' '.join(cmd)}")
    start = time.monotonic()
    try:
        proc = subprocess.Popen(cmd, cwd=ROOT, env=child_env(**extra_env), stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace", bufsize=1)
    except OSError as e:
        say(f"  [IMPOSSIBLE DE LANCER LA COMMANDE] {e}")
        return -2
    lines: queue.Queue = queue.Queue()

    def reader() -> None:
        for line in proc.stdout:
            lines.put(line.rstrip("\n"))
        lines.put(None)

    threading.Thread(target=reader, daemon=True).start()
    kept: collections.deque = collections.deque(maxlen=tail)
    total, ending = 0, None
    try:
        while True:
            remaining = start + timeout - time.monotonic()
            if remaining <= 0:
                proc.kill()
                ending = f"[DÉLAI DÉPASSÉ après {timeout} s : commande arrêtée]"
                break
            try:
                line = lines.get(timeout=min(remaining, 1.0))
            except queue.Empty:
                continue
            if line is None:
                break
            print("  " + line, flush=True)
            kept.append(line)
            total += 1
    except KeyboardInterrupt:
        proc.kill()
        ending = "[INTERROMPU PAR L'UTILISATEUR (Ctrl+C)]"
    code = proc.wait()
    if total > len(kept):
        LINES.append(f"[... {total - len(kept)} ligne(s) précédente(s) omise(s)]")
    LINES.extend("  " + line for line in kept)
    if ending:
        say(ending)
    say(f"-> code de sortie {code} ({time.monotonic() - start:.1f} s)")
    if ending and "INTERROMPU" in ending:
        raise Interrupted
    return code


def version(pkg: str) -> str:
    try:
        return md.version(pkg)
    except md.PackageNotFoundError:
        return "NON INSTALLÉ"


def git(*args: str) -> str:
    try:
        return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, timeout=20).stdout.strip() or "?"
    except (OSError, subprocess.SubprocessError):
        return "git indisponible"


def credentials() -> tuple[bool, str]:
    if os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"):
        return True, "variable d'environnement ANTHROPIC_API_KEY présente (valeur non lue)"
    try:
        from app.audit.system import api_credentials_status
        ok, _ = api_credentials_status()
    except Exception as e:  # noqa: BLE001
        return False, f"détection impossible ({type(e).__name__})"
    return (True, "profil de connexion `ant auth login` détecté") if ok else (False, "aucun identifiant détecté")


def key_hint() -> str:
    if os.environ.get("MSYSTEM"):  # Git Bash (MINGW64)
        return 'export ANTHROPIC_API_KEY="sk-ant-..."   (Git Bash)'
    if os.name == "nt":
        return '$env:ANTHROPIC_API_KEY = "sk-ant-..."   (PowerShell)  ou  set ANTHROPIC_API_KEY=sk-ant-...  (cmd)'
    return 'export ANTHROPIC_API_KEY="sk-ant-..."'


def ask_paid(args) -> bool:
    if args.gratuit:
        return False
    if args.payant:
        return True
    print()
    print("Test payant : UNE mission réelle de Claude, coût attendu 2 à 5 cents (plafond 25 cents),")
    print("facturé à votre compte Claude Console.")
    try:
        answer = input("Lancer le test payant maintenant ? [o/N] ").strip().lower()
    except EOFError:
        return False
    return answer in {"o", "oui", "y", "yes"}


def redact(text: str) -> str:
    for var in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"):
        value = os.environ.get(var)
        if value and len(value) >= 8:
            text = text.replace(value, f"[{var} MASQUÉE]")
    text = SECRET_RE.sub("[CLÉ MASQUÉE]", text)
    home = str(Path.home())
    if len(home) > 3:
        text = text.replace(home, "~")
    return text


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Rapport de vérification à envoyer à Claude")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--payant", action="store_true", help="lancer le test API réelle sans poser la question")
    g.add_argument("--gratuit", action="store_true", help="ne jamais lancer le test payant")
    args = ap.parse_args(argv)
    py = sys.executable

    section("RAPPORT POUR CLAUDE — CLAUDE ENTREPRENEUR V3")
    say(f"Date (UTC)   : {datetime.now(timezone.utc).isoformat(timespec='seconds')}")
    say(f"Système      : {platform.platform()}")
    say(f"Python       : {platform.python_version()} ({platform.python_implementation()})")
    say(f"SQLite       : {sqlite3.sqlite_version}")
    say("Paquets      : " + ", ".join(f"{p} {version(p)}" for p in ("anthropic", "jsonschema", "Jinja2", "pytest")))
    say(f"Git          : branche {git('rev-parse', '--abbrev-ref', 'HEAD')}, commit {git('rev-parse', '--short', 'HEAD')}")
    changed = git("status", "--porcelain")
    say(f"Fichiers modifiés localement : {'aucun' if changed in ('', '?') else changed.count(chr(10)) + 1}")
    has_creds, how = credentials()
    say(f"Identifiants Anthropic : {'OUI' if has_creds else 'NON'} — {how}")

    if not has_creds and not args.gratuit:
        print()
        print("Aucune clé détectée : le test payant sera sauté. Pour le faire, arrêtez (Ctrl+C), tapez")
        print(f"    {key_hint()}")
        print("dans CE terminal, puis relancez le script.")
    print()
    print("Les tests peuvent prendre plusieurs minutes (beaucoup plus longtemps sous Windows qu'ailleurs) :")
    print("la progression s'affiche ci-dessous. Ctrl+C arrête et enregistre un rapport partiel.")

    try:
        section("1. Suite de tests complète (gratuite : réponses IA simulées)")
        run([py, "-m", "pytest", "-v", "-rfE", "--tb=short", "-p", "no:cacheprovider", "--durations=15",
             "-o", "faulthandler_timeout=180"], timeout=2400, tail=300)

        section("2. Démonstration en simulation dans un dossier temporaire (gratuite)")
        with tempfile.TemporaryDirectory(prefix="entrepreneur-demo-", ignore_cleanup_errors=True) as tmp:
            env = {"ENTREPRENEUR_DATA_DIR": str(Path(tmp) / "data"),
                   "ENTREPRENEUR_WORKSPACE_DIR": str(Path(tmp) / "ws")}
            run([py, "-m", "app", "init", "--env", "simulation"], timeout=300, tail=10, **env)
            run([py, "-m", "app", "run-cycle", "--env", "simulation", "--llm", "demo"], timeout=600, tail=10, **env)
            run([py, "-m", "app", "status", "--env", "simulation"], timeout=300, tail=20, **env)
            run([py, "-m", "app.audit.full", "--env", "simulation"], timeout=1200, tail=12, **env)

        section("3. Test API réelle (payant)")
        if not has_creds:
            say("NON LANCÉ : aucun identifiant détecté. Tapez dans ce terminal, puis relancez le script :")
            say(f"    {key_hint()}")
        elif ask_paid(args):
            say("Lancé avec l'accord de l'utilisateur.")
            run([py, "-m", "pytest", "-m", "real_api", "-q", "-s", "-rA", "--tb=short", "-p", "no:cacheprovider"],
                timeout=600, tail=150, RUN_REAL_API_TESTS="1")
        else:
            say("NON LANCÉ : refusé ou option --gratuit.")
        section("FIN DU RAPPORT")
    except Interrupted:
        section("RAPPORT PARTIEL : interrompu par l'utilisateur")
    finally:
        OUT.write_text(redact("\n".join(LINES)) + "\n", encoding="utf-8")
        print()
        print(f"Rapport écrit : {OUT}")
        print("Ouvrez-le, vérifiez qu'il ne contient rien de privé, puis copiez-collez son contenu")
        print("(ou joignez le fichier) dans la conversation avec Claude.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
