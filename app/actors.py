"""Identité de l'auteur d'une opération.

La frontière de sécurité est le processus : les agents n'agissent QUE via des
outils, qui construisent eux-mêmes un ``Actor(kind='agent')``. Aucun outil ne
permet de fabriquer un acteur ``owner``. Le propriétaire agit via la CLI.
"""
from __future__ import annotations

from dataclasses import dataclass

KINDS = ("owner", "agent", "system", "simulation", "genesis")


@dataclass(frozen=True)
class Actor:
    kind: str
    id: str = ""

    def __post_init__(self):
        if self.kind not in KINDS:
            raise ValueError(f"Type d'acteur inconnu: {self.kind}")
        if self.kind == "agent" and not self.id:
            raise ValueError("Un acteur agent doit avoir un identifiant")

    def __str__(self) -> str:
        return f"agent:{self.id}" if self.kind == "agent" else self.kind

    @property
    def is_owner(self) -> bool:
        return self.kind == "owner"

    @property
    def is_agent(self) -> bool:
        return self.kind == "agent"

    @property
    def ledger_origin(self) -> str:
        return str(self)


OWNER = Actor("owner")
SYSTEM = Actor("system")
SIMULATION = Actor("simulation")
GENESIS = Actor("genesis")


def agent(agent_id: str) -> Actor:
    return Actor("agent", agent_id)
