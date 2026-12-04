"""Contexte d'exécution : regroupe la base, la configuration et les services."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from .config import Limits, Settings, workspace_dir
from .db.connection import Database


@dataclass
class RunState:
    run_id: str | None = None
    missions: int = 0
    api_calls: int = 0


class Context:
    def __init__(self, db: Database, limits: Limits, settings: Settings, llm=None,
                 workspace: Path | None = None, http_fetcher: Callable[[str], tuple[str, str]] | None = None):
        from .agents.registry import AgentRegistry
        from .agents.runtime import AgentRuntime
        from .finance.treasury import Treasury
        from .memory.store import MemoryStore
        from .projects.service import ProjectService
        from .reinvestment.service import ReinvestmentService
        from .tools.catalog import build_registry

        self.db = db
        self.limits = limits
        self.settings = settings
        self.treasury = Treasury(db, limits)
        self.projects = ProjectService(db, limits, self.treasury)
        self.reinvestment = ReinvestmentService(db, limits, self.treasury)
        self.registry = AgentRegistry(db, limits)
        self.memory = MemoryStore(db)
        self.tools = build_registry()
        self.llm = llm
        self.run = RunState()
        self.workspace = Path(workspace or (workspace_dir() / db.environment))
        self.workspace.mkdir(parents=True, exist_ok=True)
        self.http_fetcher = http_fetcher
        self.runtime = AgentRuntime(self)

    def reset_run(self, run_id: str | None = None) -> None:
        self.run = RunState(run_id=run_id)
