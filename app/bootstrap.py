"""Construction d'un contexte prêt à l'emploi (base, configuration, trésorerie, agents)."""
from __future__ import annotations

import os
from pathlib import Path

from .actors import GENESIS
from .clock import Clock
from .config import CONFIG_DIR, default_db_path, load_limits, load_settings
from .context import Context
from .db.connection import Database
from .errors import ConfigError, LLMNotConfigured
from .security import config_guard


def make_llm(mode: str, settings, environment: str):
    if mode == "anthropic":
        if environment != "live":
            raise ConfigError("Le client IA réel (payant) n'est autorisé qu'en environnement live")
        from .llm.anthropic_client import AnthropicLLM
        return AnthropicLLM(settings)
    if mode == "demo":
        if environment == "live":
            raise ConfigError("Le client IA de démonstration est interdit en environnement live")
        from .llm.mock import DemoLLM
        return DemoLLM()
    if mode == "none":
        return None
    raise ConfigError(f"Mode IA inconnu: {mode}")


def _safe_redirect_handler():
    """Chaque redirection est revalidée (anti-SSRF) : une page publique ne peut pas
    rediriger vers localhost, une IP privée ou un service de métadonnées."""
    import urllib.request

    from .security.validation import validate_public_url

    class SafeRedirect(urllib.request.HTTPRedirectHandler):
        max_redirections = 3

        def redirect_request(self, req, fp, code, msg, headers, newurl):
            validate_public_url(newurl)
            return super().redirect_request(req, fp, code, msg, headers, newurl)

    return SafeRedirect()


def default_http_fetcher(url: str) -> tuple[str, str]:
    import urllib.request
    opener = urllib.request.build_opener(_safe_redirect_handler())
    req = urllib.request.Request(url, headers={"User-Agent": "entrepreneur-research-bot/0.3"})
    with opener.open(req, timeout=15) as r:  # nosec - URL validée (anti-SSRF) en amont et à chaque redirection
        ctype = r.headers.get("Content-Type", "")
        data = r.read(500_000)
    return ctype, data.decode("utf-8", errors="replace")


def build_context(environment: str = "simulation", *, db_path: str | Path | None = None, llm_mode: str = "none",
                  llm=None, clock: Clock | None = None, config_dir: Path | None = None,
                  workspace: Path | None = None, seed_agents: bool = True, http_fetcher=None) -> Context:
    cfg = Path(config_dir or CONFIG_DIR)
    limits = load_limits(cfg / "limits.json")
    settings = load_settings(cfg / "settings.json")
    db = Database(db_path or default_db_path(environment), environment, clock=clock)
    config_guard.snapshot(db, cfg / "limits.json")
    config_guard.snapshot(db, cfg / "settings.json")
    if llm is None and llm_mode != "none":
        llm = make_llm(llm_mode, settings, environment)
    ctx = Context(db, limits, settings, llm=llm, workspace=workspace,
                  http_fetcher=http_fetcher if http_fetcher is not None else
                  (default_http_fetcher if environment == "live" else None))
    ctx.treasury.initialize()
    if seed_agents:
        ctx.registry.seed_defaults(GENESIS)
    return ctx
