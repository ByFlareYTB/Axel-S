"""Audit système : python -m app.audit.system [--env ...] [--db ...]

Vérifie l'environnement d'exécution (Python, SQLite, dépendances), la
configuration du propriétaire, l'importabilité de chaque module, le catalogue
d'outils (schémas et permissions), la base (schéma, environnement,
initialisation) et l'état de configuration de l'API IA — sans aucun appel réseau."""
from __future__ import annotations

import importlib
import importlib.metadata as md
import os
import pkgutil
import sqlite3
import sys
from pathlib import Path

from ..config import CONFIG_DIR, ROOT, Limits, data_dir, load_limits, load_settings
from ..db.connection import SCHEMA_VERSION, Database
from .common import Report, cli

REQUIRED_TABLES = [
    "meta", "system_state", "projects", "accounts", "journal_entries", "ledger_lines", "budget_holds", "api_usage",
    "approvals", "agents", "agent_permissions", "agent_events", "runs", "missions", "tool_calls", "decisions",
    "memories", "reinvestment_policies", "profit_distributions", "investments", "opportunities", "competitors",
    "offers", "contacts", "outreach_messages", "commercial_proposals", "invoices", "audit_log", "config_snapshots",
]
DEPENDENCIES = {"anthropic": "2.17", "jsonschema": "4.20", "Jinja2": "3.1", "pytest": "8"}


def _version_tuple(v: str) -> tuple:
    out = []
    for part in v.split("."):
        num = "".join(ch for ch in part if ch.isdigit())
        out.append(int(num) if num else 0)
    return tuple(out)


def api_credentials_status() -> tuple[bool, str]:
    """Détecte la présence d'identifiants Anthropic sans les afficher ni les utiliser."""
    if os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"):
        return True, "variable d'environnement présente"
    candidates = [Path.home() / ".config" / "anthropic", Path.home() / ".anthropic"]
    for var, sub in (("ANTHROPIC_CONFIG_DIR", ""), ("APPDATA", "Anthropic")):  # Windows : %APPDATA%\Anthropic
        if os.environ.get(var):
            candidates.append(Path(os.environ[var]) / sub if sub else Path(os.environ[var]))
    for p in candidates:
        if p.exists() and any(p.rglob("*")):
            return True, f"profil d'authentification local détecté ({p})"
    return False, "aucune clé (ANTHROPIC_API_KEY) ni profil `ant auth login` détecté"


def run_checks(db: Database, limits: Limits, settings=None, active_probes: bool = True) -> Report:
    r = Report("system", db.environment, str(db.path))

    r.run("python", lambda: (sys.version_info >= (3, 11), f"Python {sys.version.split()[0]} (minimum 3.11)"))
    r.run("sqlite", lambda: (sqlite3.sqlite_version_info >= (3, 35),
                             f"SQLite {sqlite3.sqlite_version} (minimum 3.35)"))

    def deps():
        missing, versions = [], {}
        for name, minimum in DEPENDENCIES.items():
            try:
                v = md.version(name)
                versions[name] = v
                if _version_tuple(v) < _version_tuple(minimum):
                    missing.append(f"{name} {v} < {minimum}")
            except md.PackageNotFoundError:
                missing.append(f"{name} absent")
        return not missing, f"Dépendances: {versions} ; manquantes/obsolètes: {missing or 'aucune'}"
    r.run("dependances", deps)

    def config():
        lim = load_limits(CONFIG_DIR / "limits.json")
        st = load_settings(CONFIG_DIR / "settings.json")
        alloc = dict(lim.initial_allocation_cents)
        ok = (lim.initial_capital_cents == 5000 and alloc == {"ai": 1000, "tools": 500, "experiments": 2000,
                                                             "reserve": 1500}
              and lim.daily_spend_limit_cents == 200 and lim.max_per_experiment_cents == 500)
        unknown_price = st.ai.model not in st.pricing
        detail = (f"Capital {lim.initial_capital_cents} c, répartition {alloc}, plafond/jour "
                  f"{lim.daily_spend_limit_cents} c, plafond/expérience {lim.max_per_experiment_cents} c ; modèle "
                  f"{st.ai.model} (effort {st.ai.effort}, replis serveur {'activés' if st.ai.server_side_fallbacks else 'désactivés'})")
        if unknown_price:
            detail += " ; ATTENTION tarif du modèle inconnu (tarif prudent appliqué)"
        return ok and not unknown_price, detail
    r.run("configuration_conforme_au_cahier_des_charges", config, warn=True)

    def modules():
        import app
        failed = []
        count = 0
        for m in pkgutil.walk_packages(app.__path__, "app."):
            if m.name.endswith("__main__"):
                continue
            count += 1
            try:
                importlib.import_module(m.name)
            except Exception as e:  # noqa: BLE001
                failed.append(f"{m.name}: {type(e).__name__}: {e}")
        return not failed, f"{count} modules importés ; échecs: {len(failed)}", {"failed": failed}
    r.run("modules_importables", modules)

    def tools():
        import jsonschema
        from ..agents.registry import PERMISSIONS, ROLE_TEMPLATES
        from ..tools.catalog import build_registry
        reg = build_registry()
        bad = []
        for t in reg.all():
            if t.permission and t.permission not in PERMISSIONS:
                bad.append(f"{t.name}: permission inconnue {t.permission}")
            try:
                jsonschema.Draft202012Validator.check_schema(t.input_schema)
            except jsonschema.SchemaError as e:
                bad.append(f"{t.name}: schéma invalide {e.message}")
            if len(t.description) < 10:
                bad.append(f"{t.name}: description trop courte")
        perms_used = {t.permission for t in reg.all() if t.permission}
        unused = sorted(set(PERMISSIONS) - perms_used - {"web.search"})
        roles_without_tools = [role for role, tpl in ROLE_TEMPLATES.items()
                               if not reg.tools_for(set(tpl["permissions"]))]
        ok = not bad and not unused and not roles_without_tools
        return ok, (f"{len(reg.names())} outils ; problèmes {len(bad)} ; permissions sans outil {unused or 'aucune'} "
                    f"(web.search = outil serveur Anthropic)"), {"problems": bad, "tools": reg.names()}
    r.run("catalogue_outils", tools)

    def prompts():
        from ..agents.registry import DEFAULT_ROLES, PROMPTS_DIR
        missing = [role for role in DEFAULT_ROLES if not (PROMPTS_DIR / f"{role}.md").exists()]
        tagged = [role for role in DEFAULT_ROLES if (PROMPTS_DIR / f"{role}.md").exists()
                  and f"ROLE: {role}" not in (PROMPTS_DIR / f"{role}.md").read_text(encoding="utf-8")]
        return not missing and not tagged, f"Prompts manquants: {missing or 'aucun'} ; sans marqueur de rôle: {tagged or 'aucun'}"
    r.run("prompts_des_agents", prompts)

    def schema():
        tables = {row["name"] for row in db.all("SELECT name FROM sqlite_master WHERE type='table'")}
        missing = [t for t in REQUIRED_TABLES if t not in tables]
        version = db.meta("schema_version")
        return (not missing and version == SCHEMA_VERSION,
                f"{len(REQUIRED_TABLES) - len(missing)}/{len(REQUIRED_TABLES)} tables ; version de schéma {version}")
    r.run("schema_base", schema)

    def initialized():
        init = db.meta("initialized_at")
        journal_mode = db.scalar("PRAGMA journal_mode", (), "?")
        return bool(init), f"Initialisée le {init} ; journal_mode={journal_mode} ; fichier {db.path}"
    r.run("base_initialisee", initialized)

    def writable():
        d = data_dir()
        probe = d / ".write_probe"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        return True, f"Répertoire de données accessible en écriture: {d}"
    r.run("repertoire_donnees", writable)

    def separation():
        others = []
        for env in ("live", "simulation", "test"):
            p = data_dir() / f"{env}.db"
            if p.exists() and env != db.environment and p.resolve() == db.path.resolve():
                others.append(env)
        return not others, f"Une base par environnement (base courante: {db.environment})"
    r.run("bases_separees_par_environnement", separation)

    def api():
        ok, detail = api_credentials_status()
        if ok:
            return True, f"Identifiants Anthropic: {detail}"
        if db.environment == "live":
            return False, f"EN ATTENTE DE CONFIGURATION — {detail}. Exécutez `ant auth login` ou définissez ANTHROPIC_API_KEY."
        return None, f"EN ATTENTE DE CONFIGURATION — {detail} (non requis en simulation : client IA simulé)"
    r.run("identifiants_api_ia", api, warn=True)

    def root_files():
        required = ["README.md", "FINAL_STATUS.md", "audit/ARCHITECTURE.md", "audit/AGENT_AUDIT.md",
                    "audit/FINANCIAL_AUDIT.md", "audit/REINVESTMENT_AUDIT.md", "audit/SECURITY_AUDIT.md",
                    "audit/TEST_RESULTS.md", "audit/KNOWN_LIMITATIONS.md"]
        missing = [f for f in required if not (ROOT / f).exists()]
        return not missing, f"Documents d'audit manquants: {missing or 'aucun'}"
    r.run("documents_audit_presents", root_files, warn=True)
    return r


def main(argv=None) -> int:
    return cli("system", lambda db, limits, settings: run_checks(db, limits, settings), argv)


if __name__ == "__main__":
    sys.exit(main())
