"""Chargement de la configuration du propriétaire.

* ``config/limits.json`` : plafonds financiers et garde-fous. Objet gelé
  (``frozen=True``) : aucun code agent ne peut le modifier en mémoire.
* ``config/settings.json`` : modèle IA et tarifs.

Certaines règles ne sont PAS configurables, même par le fichier :
pas de dette, pas de recharge automatique, réserve initiale protégée.
"""
from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import Mapping

from .errors import ConfigError

ROOT = Path(__file__).resolve().parent.parent
CONFIG_DIR = Path(os.environ.get("ENTREPRENEUR_CONFIG_DIR", ROOT / "config"))

# Règles codées en dur : jamais lues depuis un fichier, jamais modifiables.
ALLOW_DEBT = False
ALLOW_AUTO_TOPUP = False
FORBIDDEN_LIMIT_KEYS = {"allow_debt", "allow_auto_topup", "auto_topup", "allow_overdraft"}

ENVIRONMENTS = ("live", "simulation", "test")


@dataclass(frozen=True)
class Limits:
    currency: str
    initial_capital_cents: int
    initial_allocation_cents: Mapping[str, int]
    daily_spend_limit_cents: int
    max_per_experiment_cents: int
    max_single_investment_cents: int
    min_reserve_share_bp: int
    ceo_budget_cents: int
    agent_default_budget_cents: int
    max_tool_iterations_per_mission: int
    max_delegation_depth: int
    max_missions_per_run: int
    max_api_calls_per_run: int
    min_max_tokens: int
    max_outreach_drafts_per_day: int
    default_reinvestment_policy_bp: Mapping[str, int]
    sha256: str = field(default="", compare=False)
    source: str = field(default="", compare=False)

    @property
    def protected_reserve_cents(self) -> int:
        return int(self.initial_allocation_cents["reserve"])


@dataclass(frozen=True)
class AISettings:
    model: str
    effort: str
    max_tokens: int
    server_side_fallbacks: bool
    fallback_models_for_holds: tuple[str, ...]
    web_search_max_uses: int
    request_timeout_seconds: float


@dataclass(frozen=True)
class Settings:
    ai: AISettings
    pricing: Mapping[str, Mapping[str, int]]
    unknown_model_pricing: Mapping[str, int]
    web_search_micro_usd_per_request: int
    web_fetch_micro_usd_per_request: int
    sha256: str = field(default="", compare=False)


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _require_int(d: dict, key: str, minimum: int = 0) -> int:
    v = d.get(key)
    if not isinstance(v, int) or isinstance(v, bool) or v < minimum:
        raise ConfigError(f"limits.{key} doit être un entier >= {minimum} (reçu {v!r})")
    return v


def load_limits(path: Path | None = None) -> Limits:
    path = Path(path or CONFIG_DIR / "limits.json")
    raw = json.loads(path.read_text(encoding="utf-8"))
    forbidden = FORBIDDEN_LIMIT_KEYS.intersection(raw)
    if forbidden:
        raise ConfigError(
            f"Clés interdites dans {path.name}: {sorted(forbidden)}. "
            "La dette et la recharge automatique sont interdites par le code."
        )
    alloc = raw.get("initial_allocation_cents") or {}
    if set(alloc) != {"ai", "tools", "experiments", "reserve"}:
        raise ConfigError("initial_allocation_cents doit contenir exactement ai, tools, experiments, reserve")
    for k, v in alloc.items():
        if not isinstance(v, int) or v < 0:
            raise ConfigError(f"Allocation {k} invalide")
    capital = _require_int(raw, "initial_capital_cents", 1)
    if sum(alloc.values()) != capital:
        raise ConfigError(
            f"La somme des allocations ({sum(alloc.values())}) doit égaler le capital ({capital})"
        )
    policy = raw.get("default_reinvestment_policy_bp") or {}
    if set(policy) != {"growth", "new_ventures", "agents", "reserve"} or sum(policy.values()) != 10000:
        raise ConfigError("default_reinvestment_policy_bp doit couvrir growth/new_ventures/agents/reserve et totaliser 10000 bp")
    min_res = _require_int(raw, "min_reserve_share_bp")
    if policy["reserve"] < min_res:
        raise ConfigError("La politique par défaut viole la part minimale de réserve")
    limits = Limits(
        currency=str(raw.get("currency", "USD")),
        initial_capital_cents=capital,
        initial_allocation_cents=MappingProxyType(dict(alloc)),
        daily_spend_limit_cents=_require_int(raw, "daily_spend_limit_cents", 1),
        max_per_experiment_cents=_require_int(raw, "max_per_experiment_cents", 1),
        max_single_investment_cents=_require_int(raw, "max_single_investment_cents", 1),
        min_reserve_share_bp=min_res,
        ceo_budget_cents=_require_int(raw, "ceo_budget_cents"),
        agent_default_budget_cents=_require_int(raw, "agent_default_budget_cents"),
        max_tool_iterations_per_mission=_require_int(raw, "max_tool_iterations_per_mission", 1),
        max_delegation_depth=_require_int(raw, "max_delegation_depth", 0),
        max_missions_per_run=_require_int(raw, "max_missions_per_run", 1),
        max_api_calls_per_run=_require_int(raw, "max_api_calls_per_run", 1),
        min_max_tokens=_require_int(raw, "min_max_tokens", 256),
        max_outreach_drafts_per_day=_require_int(raw, "max_outreach_drafts_per_day", 0),
        default_reinvestment_policy_bp=MappingProxyType(dict(policy)),
        sha256=_sha256_file(path),
        source=str(path),
    )
    if limits.ceo_budget_cents + 7 * limits.agent_default_budget_cents > alloc["ai"]:
        raise ConfigError("Les budgets IA initiaux des 8 agents dépassent l'enveloppe IA")
    return limits


def load_settings(path: Path | None = None) -> Settings:
    path = Path(path or CONFIG_DIR / "settings.json")
    raw = json.loads(path.read_text(encoding="utf-8"))
    ai = raw["ai"]
    if ai.get("effort") not in ("low", "medium", "high", "xhigh", "max"):
        raise ConfigError("ai.effort invalide")
    pricing = {k: MappingProxyType(dict(v)) for k, v in raw["pricing_micro_usd_per_mtok"].items()}
    for model, p in pricing.items():
        for key in ("input", "output", "cache_write", "cache_read"):
            if not isinstance(p.get(key), int) or p[key] < 0:
                raise ConfigError(f"Tarif {model}.{key} invalide")
    return Settings(
        ai=AISettings(
            model=str(ai["model"]),
            effort=str(ai["effort"]),
            max_tokens=int(ai["max_tokens"]),
            server_side_fallbacks=bool(ai.get("server_side_fallbacks", True)),
            fallback_models_for_holds=tuple(ai.get("fallback_models_for_holds", [])),
            web_search_max_uses=int(ai.get("web_search_max_uses", 0)),
            request_timeout_seconds=float(ai.get("request_timeout_seconds", 120)),
        ),
        pricing=MappingProxyType(pricing),
        unknown_model_pricing=MappingProxyType(dict(raw["unknown_model_pricing"])),
        web_search_micro_usd_per_request=int(raw.get("web_search_micro_usd_per_request", 10000)),
        web_fetch_micro_usd_per_request=int(raw.get("web_fetch_micro_usd_per_request", 0)),
        sha256=_sha256_file(path),
    )


def data_dir() -> Path:
    d = Path(os.environ.get("ENTREPRENEUR_DATA_DIR", ROOT / "data"))
    d.mkdir(parents=True, exist_ok=True)
    return d


def workspace_dir() -> Path:
    d = Path(os.environ.get("ENTREPRENEUR_WORKSPACE_DIR", ROOT / "workspace"))
    d.mkdir(parents=True, exist_ok=True)
    return d


def default_db_path(environment: str) -> Path:
    if environment not in ENVIRONMENTS:
        raise ConfigError(f"Environnement inconnu: {environment}")
    return data_dir() / f"{environment}.db"
