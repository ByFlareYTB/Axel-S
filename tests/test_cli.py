"""Ligne de commande : commandes générales et opérations du propriétaire."""
from __future__ import annotations

import json
import shutil

import pytest

import app.bootstrap as bootstrap
import app.cli as cli
from app.bootstrap import build_context
from app.config import CONFIG_DIR
from app.finance import ledger

from .helpers import call_tool, content


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    """Copie de la configuration : les tests ne modifient jamais config/ du dépôt."""
    d = tmp_path / "config"
    shutil.copytree(CONFIG_DIR, d)
    monkeypatch.setattr(cli, "CONFIG_DIR", d)
    monkeypatch.setattr(bootstrap, "CONFIG_DIR", d)
    return d


def run(capsys, *argv):
    code = cli.main(list(argv))
    out = capsys.readouterr()
    return code, out.out + out.err


def db_args(tmp_path, env="simulation"):
    return ["--env", env, "--db", str(tmp_path / f"{env}.db")]


def test_init_et_status(tmp_path, capsys, cfg):
    code, out = run(capsys, "init", *db_args(tmp_path))
    assert code == 0 and "50.00 USD" in out and "CEO" in out
    code, out = run(capsys, "status", *db_args(tmp_path), "--json")
    st = json.loads(out)
    assert code == 0 and st["treasury"]["total_cash_cents"] == 5000 and len(st["agents"]) == 8


def test_cycle_demo_et_live_refuse_sans_client_reel(tmp_path, capsys, cfg, monkeypatch):
    code, out = run(capsys, "run-cycle", *db_args(tmp_path), "--llm", "demo")
    assert code == 0 and "completed" in out
    code, out = run(capsys, "run-cycle", *db_args(tmp_path, "live"), "--llm", "demo")
    assert code == 2 and "client IA réel" in out
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_AUTH_TOKEN", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))            # aucun profil `ant auth login`
    monkeypatch.setenv("ANTHROPIC_CONFIG_DIR", str(tmp_path / "home" / ".ant"))
    code, out = run(capsys, "run-cycle", *db_args(tmp_path, "live"), "--llm", "anthropic")
    assert code == 2 and "ant auth login" in out
    assert not (tmp_path / "live.db").exists()          # refus AVANT toute ouverture de la base réelle


def test_arret_et_reprise(tmp_path, capsys, cfg):
    run(capsys, "init", *db_args(tmp_path))
    code, out = run(capsys, "stop", *db_args(tmp_path), "--reason", "test d'arrêt")
    assert code == 0 and "ARRÊT" in out
    code, out = run(capsys, "run-cycle", *db_args(tmp_path), "--llm", "demo")
    assert code == 3 and "emergency_stop" in out
    code, _ = run(capsys, "resume", *db_args(tmp_path), "--reason", "reprise contrôlée")
    assert code == 0


def test_operations_du_proprietaire(tmp_path, capsys, cfg):
    run(capsys, "init", *db_args(tmp_path))
    code, out = run(capsys, "owner", "create-project", *db_args(tmp_path), "--name", "Boutique",
                    "--activity", "Vente de modèles", "--justification", "Test de la CLI propriétaire",
                    "--budget", "3.00")
    assert code == 0
    pid = out.strip().split()[-1]
    code, out = run(capsys, "owner", "record-revenue", *db_args(tmp_path), "--project", pid, "--amount", "12,50",
                    "--ref", "STRIPE-ch_9", "--description", "Vente")
    assert code == 0
    code, out = run(capsys, "owner", "record-revenue", *db_args(tmp_path), "--project", pid, "--amount", "12.50",
                    "--ref", "STRIPE-ch_9", "--description", "Doublon")
    assert code == 3 and "duplicate_transaction" in out
    code, out = run(capsys, "owner", "transfer", *db_args(tmp_path), "--source", ledger.RESERVE_PROTECTED,
                    "--destination", ledger.ENV_TOOLS, "--amount", "1", "--reason", "Décision du propriétaire")
    assert code == 0
    code, out = run(capsys, "owner", "set-agent-budget", *db_args(tmp_path), "agt_inconnu", "--cents", "10",
                    "--reason", "test")
    assert code == 3
    ctx = build_context("simulation", db_path=tmp_path / "simulation.db", config_dir=cfg)
    s = ctx.treasury.summary()
    assert s["revenue_cents"] == 1250 and s["reserve_protected_cents"] == 1400


def test_approbation_d_une_demande_d_agent(tmp_path, capsys, cfg):
    path = tmp_path / "simulation.db"
    ctx = build_context("simulation", db_path=path, config_dir=cfg)
    ma = ctx.registry.by_role("market_analyst")["id"]
    r = call_tool(ctx, "ceo", "reduce_agent_budget", {"agent_id": ma, "new_cap_cents": 50,
                                                     "justification": "Libérer du budget pour le test"})
    assert r.ok
    aid = content(call_tool(ctx, "ceo", "request_agent_budget_increase", {
        "agent_id": ma, "new_cap_cents": 80, "justification": "Besoin de recherches supplémentaires"}))["approval_id"]
    ctx.db.close()
    code, out = run(capsys, "owner", "approvals", "--env", "simulation", "--db", str(path))
    assert aid in out and "agent_budget_increase" in out
    code, out = run(capsys, "owner", "approve", aid, "--env", "simulation", "--db", str(path))
    assert code == 0
    ctx = build_context("simulation", db_path=path, config_dir=cfg)
    assert ctx.registry.get(ma)["budget_cap_cents"] == 80
    code, out = run(capsys, "owner", "approve", aid, "--env", "simulation", "--db", str(path))
    assert code == 3 and "approval_not_pending" in out


def test_paiement_reel_par_la_cli(tmp_path, capsys, cfg):
    path = tmp_path / "live.db"
    live = build_context("live", db_path=path, config_dir=cfg)
    mm = live.registry.by_role("marketing_manager")["id"]
    from app.actors import Actor
    res = live.treasury.request_expense(Actor("agent", mm), amount_cents=120, category="tools",
                                        description="Nom de domaine")
    live.db.close()
    args = ["--env", "live", "--db", str(path)]
    code, out = run(capsys, "owner", "approve", res["approval_id"], *args)
    assert code == 2 and "owner pay" in out                      # un paiement ne s'« approuve » pas à l'aveugle
    code, out = run(capsys, "owner", "pay", res["approval_id"], *args, "--ref", "CB-2026-0001", "--amount", "1.15")
    assert code == 0
    live = build_context("live", db_path=path, config_dir=cfg)
    e = live.db.one("SELECT * FROM journal_entries WHERE kind='expense'")
    assert e["amount_cents"] == 115 and e["status"] == "posted" and e["external_ref"] == "CB-2026-0001"


def test_modification_d_une_limite_validee_et_journalisee(tmp_path, capsys, cfg):
    run(capsys, "init", *db_args(tmp_path))
    code, out = run(capsys, "owner", "set-limit", *db_args(tmp_path), "daily_spend_limit_cents", "300",
                    "--reason", "Plus de marge pour une campagne")
    assert code == 0
    assert json.loads((cfg / "limits.json").read_text())["daily_spend_limit_cents"] == 300
    code, out = run(capsys, "owner", "set-limit", *db_args(tmp_path), "initial_capital_cents", "9000",
                    "--reason", "Incohérent avec la répartition")
    assert code == 4                                              # refusé : configuration incohérente
    assert json.loads((cfg / "limits.json").read_text())["initial_capital_cents"] == 5000
    code, out = run(capsys, "owner", "set-limit", *db_args(tmp_path), "initial_allocation_cents", "1",
                    "--reason", "Clé structurée")
    assert code == 3
    ctx = build_context("simulation", db_path=tmp_path / "simulation.db", config_dir=cfg)
    assert ctx.db.scalar("SELECT COUNT(*) FROM audit_log WHERE event_type='limit_changed'") == 1
    assert ctx.db.scalar("SELECT COUNT(*) FROM config_snapshots WHERE changed_by='owner'") == 1
    # le fichier de configuration du dépôt n'a pas été touché
    assert json.loads((CONFIG_DIR / "limits.json").read_text())["daily_spend_limit_cents"] == 200


def test_scenario_par_la_cli(tmp_path, capsys):
    code, out = run(capsys, "scenario", "--db", str(tmp_path / "sc.db"), "--no-report")
    assert code == 0 and "PASS (13/13" in out


def test_sauvegarde_coherente_et_restaurable(tmp_path, capsys, cfg):
    run(capsys, "init", *db_args(tmp_path))
    code, out = run(capsys, "backup", *db_args(tmp_path))
    assert code == 0
    path = out.strip().split(": ", 1)[1]
    from app.db.connection import Database
    orig = Database(tmp_path / "simulation.db", "simulation")
    copy = Database(path, "simulation")
    assert ledger.all_balances(copy) == ledger.all_balances(orig)
    assert ledger.verify_journal_chain(copy)[0]
    assert copy.scalar("SELECT COUNT(*) FROM agents") == 8


def test_modification_manuelle_de_la_configuration_detectee(tmp_path, cfg):
    path = tmp_path / "simulation.db"
    build_context("simulation", db_path=path, config_dir=cfg).db.close()
    raw = json.loads((cfg / "limits.json").read_text())
    raw["daily_spend_limit_cents"] = 150                 # modification faite hors de la CLI
    (cfg / "limits.json").write_text(json.dumps(raw), encoding="utf-8")
    ctx = build_context("simulation", db_path=path, config_dir=cfg)
    ev = ctx.db.one("SELECT * FROM audit_log WHERE event_type='config_change' ORDER BY seq DESC LIMIT 1")
    assert ev["actor"] == "external" and ev["severity"] == "alert"
    assert ctx.limits.daily_spend_limit_cents == 150


def test_sauvegardes_propres_a_chaque_base(tmp_path, capsys, cfg):
    from app.db.connection import Database
    from app.security import backup
    run(capsys, "init", *db_args(tmp_path))
    run(capsys, "backup", *db_args(tmp_path))
    other = build_context("simulation", db_path=tmp_path / "autre.db", config_dir=cfg)
    assert backup.latest_backup(other.db) is None           # la sauvegarde de simulation.db ne compte pas
    assert backup.latest_backup(Database(tmp_path / "simulation.db", "simulation")) is not None
