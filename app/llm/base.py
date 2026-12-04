"""Interface commune des clients IA (réel Anthropic, simulé)."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol


@dataclass
class IterationUsage:
    model: str | None
    input_tokens: int = 0
    output_tokens: int = 0
    cache_creation_input_tokens: int = 0
    cache_read_input_tokens: int = 0


@dataclass
class LLMResponse:
    blocks: list[dict]              # blocs normalisés (text / tool_use / autres types conservés)
    raw_content: Any                # contenu à renvoyer tel quel à l'API (blocs de réflexion inclus)
    stop_reason: str | None
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    cache_creation_input_tokens: int = 0
    cache_read_input_tokens: int = 0
    web_search_requests: int = 0
    iterations: list[IterationUsage] = field(default_factory=list)
    request_id: str | None = None
    stop_details: dict | None = None
    simulated: bool = True

    def text(self) -> str:
        return "\n".join(b.get("text", "") for b in self.blocks if b.get("type") == "text").strip()

    def tool_uses(self) -> list[dict]:
        return [b for b in self.blocks if b.get("type") == "tool_use"]


class LLMClient(Protocol):
    simulated: bool
    name: str

    def create(self, *, model: str, system: str, messages: list, tools: list, max_tokens: int,
               effort: str) -> LLMResponse: ...

    def count_input_tokens(self, *, model: str, system: str, messages: list, tools: list) -> int | None: ...
