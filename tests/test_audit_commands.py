"""Section 12 — Les commandes d'audit vérifient la base et le code RÉELLEMENT utilisés.

Un audit ne doit jamais être vert « parce qu'une fonction existe » : ces tests
cassent volontairement la base ou le code et exigent que l'audit le détecte."""
from __future__ import annotations

import json

import pytest

import app.audit.common as common
import app.audit.full as full
from app.actors import OWNER
from app.audit import agents as audit_agents
from app.audit import finance as audit_finance
from app.audit import reinvestment as audit_reinv
from app.audit import security as audit_security
from app.audit import system as audit_system
from app.bootstrap import build_context
from app.llm.mock import DemoLLM
from app.orchestrator import run_cycle
from app.simulation.scenario import run_scenario

from .helpers import actor, project

MODULES = {"system": audit_system, "finance": audit_finance, "agents": audit_agents,
           "reinvestment": audit_reinv, "security": audit_security}


def failing(rep):
    return {c.name: c.detail for c in rep.checks if c.status == "FAIL"}


@pytest.fixture
def demo_db(make_ctx):
    ctx = make_ctx("simulation", llm=DemoLLM())
    run_cycle(ctx, "Trouver un premier revenu", make_backup=False)
    pid = project(ctx, budget=300)
    ctx.treasury.record_revenue(OWNER, project_id=pid, amount_cents=900, external_ref="PAY-1", description="Vente")
    ctx.reinvestment.distribute(actor(ctx, "ceo"))
    return ctx


@pytest.mark.parametrize("name", list(MODULES))
def test_chaque_commande_d_audit_sur_base_reelle(demo_db, name, capsys):
    code = MODULES[name].main(["--env", "simulation", "--db", str(demo_db.db.path)])
    out = capsys.readouterr().out
    assert code == 0, out
    saved = json.loads((common.REPORTS_DIR / f"{name}-simulation.json").read_text(encoding="utf-8"))
    assert saved["db_path"] == str(demo_db.db.path) and saved["status"] in ("PASS", "WARN")
    assert saved["counts"]["FAIL"] == 0 and saved["counts"]["PASS"] >= 5


def test_audit_systeme_signale_les_identifiants_manquants(demo_db, monkeypatch):
    monkeypatch.setattr(audit_system, "api_credentials_status", lambda: (False, "aucune clé"))
    rep = audit_system.run_checks(demo_db.db, demo_db.limits)
    c = next(c for c in rep.checks if c.name == "identifiants_api_ia")
    assert c.status == "SKIP" and "EN ATTENTE DE CONFIGURATION" in c.detail


def test_audit_systeme_live_sans_identifiants_signale(make_ctx, monkeypatch):
    live = make_ctx("live")
    monkeypatch.setattr(audit_system, "api_credentials_status", lambda: (False, "aucune clé"))
    rep = audit_system.run_checks(live.db, live.limits)
    c = next(c for c in rep.checks if c.name == "identifiants_api_ia")
    assert c.status == "WARN" and "ant auth login" in c.detail     # jamais « vert » sans identifiants en live


def test_audit_complet(demo_db, monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(full, "REPORTS_DIR", tmp_path / "reports")
    code = full.main(["--env", "simulation", "--db", str(demo_db.db.path)])
    out = capsys.readouterr().out
    assert code == 0 and "STATUT GLOBAL" in out
    rep = json.loads((tmp_path / "reports" / "full-simulation.json").read_text(encoding="utf-8"))
    assert set(rep["sections"]) == set(MODULES) and rep["status"] in ("PASS", "WARN")


def test_audit_sur_scenario_section_15(tmp_path):
    from app.db.connection import Database
    run_scenario(tmp_path / "sc.db", write_report=False)
    db = Database(tmp_path / "sc.db", "simulation")
    from app.config import load_limits
    limits = load_limits()
    for name in ("finance", "agents", "reinvestment", "security"):
        rep = MODULES[name].run_checks(db, limits)
        assert rep.status in ("PASS", "WARN"), (name, failing(rep))


# --------------------------------------------------- l'audit détecte les fautes
def test_finance_detecte_un_declencheur_supprime(ctx):
    ctx.db.conn.execute("DROP TRIGGER je_protected_reserve")
    rep = audit_finance.run_checks(ctx.db, ctx.limits)
    assert "triggers_de_protection_presents" in failing(rep)


def test_finance_detecte_une_ecriture_desequilibree(ctx):
    ctx.db.conn.execute("DROP TRIGGER ll_no_update")
    ctx.db.conn.execute("UPDATE ledger_lines SET amount_cents = amount_cents + 1 WHERE rowid = "
                        "(SELECT MIN(rowid) FROM ledger_lines)")
    f = failing(audit_finance.run_checks(ctx.db, ctx.limits))
    assert "ecritures_equilibrees" in f and "balance_generale_nulle" in f


def test_finance_detecte_un_revenu_d_origine_interdite(ctx):
    """Écriture directe en base (comme un code défaillant contournant ledger.post_entry)."""
    import hashlib
    from app.db.connection import new_id
    from app.finance import ledger
    pid = project(ctx, budget=0)
    for trig in ("je_revenue_origin", "je_revenue_shape", "je_balanced"):
        ctx.db.conn.execute(f"DROP TRIGGER {trig}")
    prev = ctx.db.scalar("SELECT hash FROM journal_entries ORDER BY seq DESC LIMIT 1")
    cols = {r[1]: r for r in ctx.db.all("PRAGMA table_info(journal_entries)")}
    values = {"id": new_id("je"), "seq": ctx.db.scalar("SELECT MAX(seq) FROM journal_entries") + 1,
              "created_at": ctx.db.now(), "effective_date": ctx.db.today(), "kind": "revenue",
              "category": "sales", "description": "revenu inventé", "amount_cents": 100, "currency": "USD",
              "project_id": pid, "agent_id": None, "actor": "agent:x", "origin": "agent", "status": "simulated",
              "idempotency_key": "fake-rev", "environment": "test", "prev_hash": prev,
              "hash": hashlib.sha256(b"x").hexdigest()}
    values = {k: v for k, v in values.items() if k in cols}
    ctx.db.conn.execute(f"INSERT INTO journal_entries({', '.join(values)}) VALUES ({', '.join('?' * len(values))})",
                        tuple(values.values()))
    ctx.db.conn.execute("INSERT INTO ledger_lines(entry_id, account_code, amount_cents) VALUES (?,?,?)",
                        (values["id"], ledger.project_cash_account(pid), 100))
    ctx.db.conn.execute("INSERT INTO ledger_lines(entry_id, account_code, amount_cents) VALUES (?,?,?)",
                        (values["id"], ledger.REVENUE_SALES, -100))
    f = failing(audit_finance.run_checks(ctx.db, ctx.limits))
    assert "revenus_origine_autorisee" in f and "chaine_empreintes_journal" in f


def test_reinvestissement_detecte_une_politique_non_adoptee(ctx):
    ctx.db.conn.execute("DROP TRIGGER policies_owner_only")
    ctx.db.conn.execute("INSERT INTO reinvestment_policies(id, version, growth_bp, new_ventures_bp, agents_bp, "
                        "reserve_bp, approved_by, approval_id, created_at) VALUES ('pol_x', 2, 9000, 1000, 0, 0, "
                        "'agent:ceo', NULL, ?)", (ctx.db.now(),))
    f = failing(audit_reinv.run_checks(ctx.db, ctx.limits))
    assert "politique_valide_et_adoptee_par_le_proprietaire" in f


def test_securite_detecte_une_permission_contournee(ctx, monkeypatch):
    """Si le code cessait de vérifier les permissions, la sonde active doit échouer."""
    from app.agents.registry import AgentRegistry
    monkeypatch.setattr(AgentRegistry, "has_permission", lambda self, agent_id, permission: True)
    f = failing(audit_security.run_checks(ctx.db, ctx.limits))
    assert "sonde_permissions_des_outils" in f


def test_securite_detecte_une_detection_d_injection_desactivee(ctx, monkeypatch):
    from app.security import injection
    monkeypatch.setattr(injection, "scan", lambda text: [])
    f = failing(audit_security.run_checks(ctx.db, ctx.limits))
    assert "sonde_detection_injection" in f


def test_agents_detecte_un_agent_hors_permissions(ctx):
    """Un appel d'outil réussi sans la permission correspondante doit être signalé."""
    from app.db.connection import new_id
    ma = ctx.registry.by_role("market_analyst")["id"]
    ctx.db.conn.execute("INSERT INTO tool_calls(id, mission_id, agent_id, tool_name, input_json, output_json, status, "
                        "error, created_at) VALUES (?, 'msn_x', ?, 'distribute_profits', '{}', '{}', 'ok', NULL, ?)",
                        (new_id("tc"), ma, ctx.db.now()))
    f = failing(audit_agents.run_checks(ctx.db, ctx.limits))
    assert "outils_conformes_aux_permissions" in f


def test_agents_detecte_un_agent_fondateur_manquant(ctx):
    ma = ctx.registry.by_role("market_analyst")["id"]
    ctx.registry.set_status(OWNER, ma, "terminated", "Arrêt définitif pour le test d'audit")
    rep = audit_agents.run_checks(ctx.db, ctx.limits)
    c = next(c for c in rep.checks if c.name == "ceo_et_7_agents_presents")
    assert c.status != "PASS"


def test_audit_ne_modifie_pas_la_base_auditee(demo_db):
    before = {t: demo_db.db.scalar(f"SELECT COUNT(*) FROM {t}")
              for t in ("journal_entries", "ledger_lines", "missions", "tool_calls", "approvals", "agents")}
    for mod in MODULES.values():
        mod.run_checks(demo_db.db, demo_db.limits)
    after = {t: demo_db.db.scalar(f"SELECT COUNT(*) FROM {t}") for t in before}
    assert before == after
