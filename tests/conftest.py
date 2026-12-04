"""Fixtures communes : chaque test travaille dans des répertoires temporaires
(données, espace de travail) — aucun test ne touche data/ ni la base réelle."""
from __future__ import annotations

import pytest

from app.bootstrap import build_context
from app.clock import SimulatedClock


@pytest.fixture(autouse=True)
def isolated_dirs(tmp_path, monkeypatch):
    monkeypatch.setenv("ENTREPRENEUR_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("ENTREPRENEUR_WORKSPACE_DIR", str(tmp_path / "ws"))
    import app.audit.common as common
    monkeypatch.setattr(common, "REPORTS_DIR", tmp_path / "reports")
    yield


@pytest.fixture
def clock():
    return SimulatedClock()


@pytest.fixture
def make_ctx(tmp_path, clock):
    def _make(environment: str = "test", llm=None, name: str | None = None, **kw):
        return build_context(environment, db_path=tmp_path / "data" / f"{name or environment}.db", llm=llm,
                             clock=kw.pop("clock", clock), workspace=tmp_path / "ws" / (name or environment), **kw)
    return _make


@pytest.fixture
def ctx(make_ctx):
    return make_ctx()
