"""Client réel : SDK officiel Anthropic (Messages API, boucle d'outils gérée par
l'orchestrateur Python pour pouvoir engager le budget AVANT chaque appel).

* Réflexion adaptative (Claude Opus 5.5 : toujours active ; profondeur via ``effort``).
* Repli serveur en cas de refus (``fallbacks: "default"``, bêta
  ``server-side-fallback-2026-07-01``) — désactivable dans ``config/settings.json``.
* Le contenu de la réponse est renvoyé tel quel à l'API au tour suivant
  (les blocs de réflexion doivent rester inchangés).
"""
from __future__ import annotations

from typing import Any

from ..config import Settings
from ..errors import LLMNotConfigured, LLMUnavailable
from .base import IterationUsage, LLMResponse

FALLBACK_BETA = "server-side-fallback-2026-07-01"


def _block_to_dict(block: Any) -> dict:
    t = getattr(block, "type", None)
    if t == "text":
        return {"type": "text", "text": block.text}
    if t == "tool_use":
        return {"type": "tool_use", "id": block.id, "name": block.name, "input": block.input}
    if t == "fallback":
        frm = getattr(block, "from_", None)
        to = getattr(block, "to", None)
        return {"type": "fallback", "from": getattr(frm, "model", None), "to": getattr(to, "model", None)}
    return {"type": t or "unknown"}


class AnthropicLLM:
    simulated = False
    name = "anthropic"

    def __init__(self, settings: Settings, client: Any | None = None):
        self.settings = settings
        if client is None:
            try:
                import anthropic
            except ImportError as e:  # pragma: no cover
                raise LLMNotConfigured("Le paquet 'anthropic' n'est pas installé (pip install -r requirements.txt)") from e
            client = anthropic.Anthropic(timeout=settings.ai.request_timeout_seconds, max_retries=2)
        self.client = client

    def _use_fallbacks(self, model: str) -> bool:
        return self.settings.ai.server_side_fallbacks and not model.startswith("claude-haiku")

    def create(self, *, model: str, system: str, messages: list, tools: list, max_tokens: int,
               effort: str) -> LLMResponse:
        import anthropic

        kwargs: dict[str, Any] = dict(
            model=model, max_tokens=max_tokens, system=system, messages=messages, tools=tools,
            thinking={"type": "adaptive"}, output_config={"effort": effort},
        )
        try:
            if self._use_fallbacks(model):
                resp = self.client.beta.messages.create(betas=[FALLBACK_BETA], fallbacks="default", **kwargs)
            else:
                resp = self.client.messages.create(**kwargs)
        except TypeError as e:
            if "authentication" in str(e).lower():
                raise LLMNotConfigured(
                    "Aucune authentification Anthropic : exécutez `ant auth login` ou définissez ANTHROPIC_API_KEY"
                ) from e
            raise
        except anthropic.AuthenticationError as e:
            raise LLMNotConfigured(f"Clé API refusée: {e}") from e
        except anthropic.RateLimitError as e:
            raise LLMUnavailable(f"Limite de débit atteinte après relances: {e}") from e
        except anthropic.BadRequestError as e:
            raise LLMUnavailable(f"Requête refusée par l'API (400): {e}") from e
        except anthropic.APIStatusError as e:
            raise LLMUnavailable(f"Erreur API {e.status_code}: {e}") from e
        except anthropic.APIConnectionError as e:
            raise LLMUnavailable(f"API injoignable: {e}") from e
        return self._normalize(resp)

    def _normalize(self, resp: Any) -> LLMResponse:
        usage = resp.usage
        iterations = []
        for it in (getattr(usage, "iterations", None) or []):
            iterations.append(IterationUsage(
                model=getattr(it, "model", None),
                input_tokens=getattr(it, "input_tokens", 0) or 0,
                output_tokens=getattr(it, "output_tokens", 0) or 0,
                cache_creation_input_tokens=getattr(it, "cache_creation_input_tokens", 0) or 0,
                cache_read_input_tokens=getattr(it, "cache_read_input_tokens", 0) or 0,
            ))
        stu = getattr(usage, "server_tool_use", None)
        sd = getattr(resp, "stop_details", None)
        return LLMResponse(
            blocks=[_block_to_dict(b) for b in resp.content],
            raw_content=resp.content,
            stop_reason=resp.stop_reason,
            model=resp.model,
            input_tokens=usage.input_tokens or 0,
            output_tokens=usage.output_tokens or 0,
            cache_creation_input_tokens=getattr(usage, "cache_creation_input_tokens", 0) or 0,
            cache_read_input_tokens=getattr(usage, "cache_read_input_tokens", 0) or 0,
            web_search_requests=(getattr(stu, "web_search_requests", 0) or 0) if stu else 0,
            iterations=iterations,
            request_id=getattr(resp, "_request_id", None) or getattr(resp, "id", None),
            stop_details={"category": getattr(sd, "category", None), "explanation": getattr(sd, "explanation", None)}
            if sd else None,
            simulated=False,
        )

    def count_input_tokens(self, *, model: str, system: str, messages: list, tools: list) -> int | None:
        """Comptage exact des tokens d'entrée (endpoint gratuit). None si indisponible."""
        try:
            client_tools = [t for t in tools if "input_schema" in t]
            r = self.client.messages.count_tokens(model=model, system=system, messages=messages, tools=client_tools)
            return int(r.input_tokens)
        except Exception:
            return None
