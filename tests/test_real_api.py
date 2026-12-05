"""Test d'intégration avec l'API Anthropic RÉELLE — désactivé par défaut.

Il dépense de vrais crédits : quelques centimes attendus (2 à 5), plafond d'agent de
25 cents imposé par le test. Ce plafond couvre l'engagement « pire cas » que le système
réserve avant chaque appel (deux tentatives avec repli serveur, tarif maximal) : avec
5 cents, la mission était refusée avant tout appel (vérifié par
tests/test_agents.py::test_plafond_du_test_reel_suffisant). Pour l'activer :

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

REAL_TEST_CAP_CENTS = 25

pytestmark = [
    pytest.mark.real_api,
    pytest.mark.skipif(os.environ.get("RUN_REAL_API_TESTS") != "1",
                       reason="Test payant désactivé par défaut (RUN_REAL_API_TESTS=1 pour l'activer)"),
]


def test_mission_reelle_du_strategy_analyst(make_ctx):
    live = make_ctx("live")
    live.llm = AnthropicLLM(live.settings)
    sa = live.registry.by_role("strategy_analyst")["id"]
    live.registry.reduce_budget(OWNER, sa, REAL_TEST_CAP_CENTS, "Plafond minimal pour le test réel")
    res = live.runtime.run_mission(
        sa, "Test technique : sans utiliser d'autre outil, appelle immédiatement submit_result avec le statut "
            "success et un résumé d'une phrase confirmant que tu as bien reçu cette mission.",
        requested_by=OWNER, title="Test d'intégration API réelle")
    # Détails affichés (pytest -s) pour le rapport : aucun secret, uniquement des métriques.
    print("\n=== DÉTAIL DU TEST API RÉELLE")
    print(f"statut mission : {res['status']} | erreur : {res.get('error')}")
    print(f"résultat : {str(res.get('result'))[:400]}")
    for row in live.db.all("SELECT model, input_tokens, output_tokens, cache_read_input_tokens, "
                           "cost_micro_usd, stop_reason, simulated FROM api_usage ORDER BY created_at"):
        print(f"appel : modèle={row['model']} entrée={row['input_tokens']} sortie={row['output_tokens']} "
              f"cache_lu={row['cache_read_input_tokens']} coût={row['cost_micro_usd'] / 1e6:.4f} USD "
              f"fin={row['stop_reason']} simulé={row['simulated']}")
    print(f"débité à l'agent : {live.treasury.guard.agent_spent_cents(sa)} cent(s) (plafond {REAL_TEST_CAP_CENTS})")
    assert res["status"] == "completed", res
    u = live.db.one("SELECT * FROM api_usage")
    assert u["simulated"] == 0 and u["input_tokens"] > 0 and u["cost_micro_usd"] > 0
    assert live.treasury.guard.agent_spent_cents(sa) <= REAL_TEST_CAP_CENTS
    assert live.db.scalar("SELECT COUNT(*) FROM budget_holds WHERE status='active'") == 0
    assert live.treasury.summary()["equation_ok"]
