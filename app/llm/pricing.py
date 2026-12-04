"""Calcul des coûts IA en micro-USD et du montant d'engagement (pire cas).

Engagement AVANT appel = coût maximal possible :
  tentatives × (tokens_entrée_max × prix_entrée_max + max_tokens × prix_sortie_max)
  + recherches_web_max × prix_recherche
où les prix max sont pris sur le modèle principal ET ses modèles de repli
(un refus suivi d'un repli serveur peut facturer deux tentatives).
"""
from __future__ import annotations

from ..config import Settings
from .base import LLMResponse

MTOK = 1_000_000
INPUT_OVERHEAD_TOKENS = 3000  # formatage des outils / prompt système côté API (marge prudente)


def price_for(settings: Settings, model: str | None) -> tuple[dict, str | None]:
    if model and model in settings.pricing:
        return dict(settings.pricing[model]), None
    return dict(settings.unknown_model_pricing), f"tarif inconnu pour {model!r} : tarif prudent appliqué"


def _ceil_div(a: int, b: int) -> int:
    return -(-a // b)


def response_cost_micro_usd(settings: Settings, resp: LLMResponse) -> tuple[int, str | None]:
    notes = []
    parts = resp.iterations or []
    if not parts:
        from .base import IterationUsage
        parts = [IterationUsage(resp.model, resp.input_tokens, resp.output_tokens,
                                resp.cache_creation_input_tokens, resp.cache_read_input_tokens)]
    total_num = 0
    for it in parts:
        p, note = price_for(settings, it.model or resp.model)
        if note:
            notes.append(note)
        total_num += (it.input_tokens * p["input"] + it.output_tokens * p["output"]
                      + it.cache_creation_input_tokens * p["cache_write"] + it.cache_read_input_tokens * p["cache_read"])
    micro = _ceil_div(total_num, MTOK)
    micro += resp.web_search_requests * settings.web_search_micro_usd_per_request
    return micro, ("; ".join(sorted(set(notes))) or None)


def hold_models(settings: Settings, model: str) -> list[str]:
    models = [model]
    if settings.ai.server_side_fallbacks:
        models += list(settings.ai.fallback_models_for_holds)
    return models


def worst_case_micro_usd(settings: Settings, model: str, input_tokens_bound: int, max_tokens: int,
                         web_search_uses: int) -> int:
    models = hold_models(settings, model)
    prices = [price_for(settings, m)[0] for m in models]
    p_in = max(max(p["input"], p["cache_write"]) for p in prices)
    p_out = max(p["output"] for p in prices)
    attempts = 2 if settings.ai.server_side_fallbacks else 1
    per_attempt = _ceil_div((input_tokens_bound + INPUT_OVERHEAD_TOKENS) * p_in + max_tokens * p_out, MTOK)
    return attempts * per_attempt + web_search_uses * settings.web_search_micro_usd_per_request


def affordable_max_tokens(settings: Settings, model: str, input_tokens_bound: int, budget_micro_usd: int,
                          web_search_uses: int, configured_max: int) -> int:
    """Plus grand max_tokens tel que le pire cas tienne dans le budget restant."""
    models = hold_models(settings, model)
    prices = [price_for(settings, m)[0] for m in models]
    p_in = max(max(p["input"], p["cache_write"]) for p in prices)
    p_out = max(p["output"] for p in prices)
    attempts = 2 if settings.ai.server_side_fallbacks else 1
    avail = budget_micro_usd - web_search_uses * settings.web_search_micro_usd_per_request
    per_attempt = avail // attempts
    input_cost = _ceil_div((input_tokens_bound + INPUT_OVERHEAD_TOKENS) * p_in, MTOK)
    room = per_attempt - input_cost - 1
    if room <= 0:
        return 0
    return min(configured_max, (room * MTOK) // p_out)
