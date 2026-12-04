"""Test d'intégration avec l'API Anthropic RÉELLE — désactivé par défaut.

Il dépense de vrais crédits (quelques centimes au plus : plafond d'agent de
5 cents imposé par le test). Pour l'activer :

    ant auth login            # ou : export ANTHROPIC_API_KEY=...
    RUN_REAL_API_TESTS=1 python -m pytest -m real_api -q

Il utilise une base « live » TEMPORAIRE (jamais data/live.db) : les écritures
sont réelles (statut « posted ») mais isolées dans un répertoire de test.
"""
from __future__ import annotations

import os

import pytest

from app.actors import OWNER
from app.llm.anthropic_client import AnthropicLLM

pytestmark = [
    pytest.mark.real_api,
    pytest.mark.skipif(os.environ.get("RUN_REAL_API_TESTS") != "1",
                       reason="Test payant désactivé par défaut (RUN_REAL_API_TESTS=1 pour l'activer)"),
]


def test_mission_reelle_du_strategy_analyst(make_ctx):
    live = make_ctx("live")
    live.llm = AnthropicLLM(live.settings)
    sa = live.registry.by_role("strategy_analyst")["id"]
    live.registry.reduce_budget(OWNER, sa, 5, "Plafond minimal pour le test réel")
    res = live.runtime.run_mission(
        sa, "Test technique : sans utiliser d'autre outil, appelle immédiatement submit_result avec le statut "
            "success et un résumé d'une phrase confirmant que tu as bien reçu cette mission.",
        requested_by=OWNER, title="Test d'intégration API réelle")
    assert res["status"] == "completed", res
    u = live.db.one("SELECT * FROM api_usage")
    assert u["simulated"] == 0 and u["input_tokens"] > 0 and u["cost_micro_usd"] > 0
    assert live.treasury.guard.agent_spent_cents(sa) <= 5
    assert live.db.scalar("SELECT COUNT(*) FROM budget_holds WHERE status='active'") == 0
    assert live.treasury.summary()["equation_ok"]
