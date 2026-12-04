"""Section 11 — Tableau de bord (lecture seule, français, échappement)."""
from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import pytest

from app.actors import OWNER
from app.dashboard.server import PAGES, SECURITY_HEADERS, make_handler, render
from app.llm.mock import DemoLLM
from app.orchestrator import run_cycle

from .helpers import actor, call_tool, project

XSS = "<script>alert('xss')</script>"


@pytest.fixture
def busy(make_ctx):
    ctx = make_ctx("simulation", llm=DemoLLM())
    run_cycle(ctx, "Trouver un premier revenu", make_backup=False)
    pid = project(ctx, name="Boutique " + XSS, budget=300)
    ctx.treasury.record_revenue(OWNER, project_id=pid, amount_cents=1200, external_ref="PAY-1", description=XSS)
    ctx.reinvestment.distribute(actor(ctx, "ceo"))
    call_tool(ctx, "market_analyst", "record_opportunity", {
        "title": "Opportunité " + XSS, "description": "Contenu issu du Web <img src=x onerror=alert(1)>",
        "market": "PME", "target_customer": "Indépendants", "score": 50})
    call_tool(ctx, "ceo", "set_agent_status", {"agent_id": "agt_inexistant", "status": "suspended",
                                               "justification": "Refus attendu pour le journal"})
    return ctx


def test_toutes_les_sections_s_affichent(busy):
    titles = {"/": "Vue globale", "/portefeuille": "Portefeuille", "/agents": "Multi-agents",
              "/tresorerie": "Trésorerie", "/reinvestissements": "Réinvestissements", "/audit": "Audit"}
    assert set(titles) == set(PAGES)
    for path, title in titles.items():
        status, html = render(busy.db, busy.limits, path)
        assert status == 200 and title in html, path
        assert 'lang="fr"' in html


def test_vue_globale_contient_les_indicateurs(busy):
    _, html = render(busy.db, busy.limits, "/")
    for label in ("Capital initial", "Trésorerie disponible", "Bénéfice net", "Revenus", "Dépenses"):
        assert label in html, label
    assert "50.00 USD" in html


def test_contenu_non_fiable_echappe(busy):
    for path in PAGES:
        _, html = render(busy.db, busy.limits, path)
        assert "<script>alert" not in html and "<img src=x" not in html, path
    _, html = render(busy.db, busy.limits, "/portefeuille")
    assert "&lt;script&gt;" in html


def test_page_inconnue(busy):
    status, html = render(busy.db, busy.limits, "/admin")
    assert status == 404


def test_lecture_seule(busy):
    counts = lambda: {t: busy.db.scalar(f"SELECT COUNT(*) FROM {t}")  # noqa: E731
                      for t in ("journal_entries", "audit_log", "missions", "approvals", "memories")}
    before = counts()
    for path in PAGES:
        render(busy.db, busy.limits, path)
    assert counts() == before


def test_serveur_http(busy):
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(busy.db.path, "simulation", busy.limits))
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))   # jamais via un proxy
    try:
        with opener.open(base + "/tresorerie") as r:
            assert r.status == 200
            for k, v in SECURITY_HEADERS.items():
                assert r.headers[k] == v
        with opener.open(base + "/api/summary") as r:
            s = json.loads(r.read())
            assert s["initial_capital_cents"] == 5000 and s["equation_ok"] is True
        req = urllib.request.Request(base + "/", data=b"x=1", method="POST")
        with pytest.raises(urllib.error.HTTPError) as e:
            opener.open(req)
        assert e.value.code == 405
        with pytest.raises(urllib.error.HTTPError) as e:
            opener.open(base + "/nexiste-pas")
        assert e.value.code == 404
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_serveur_refuse_une_base_d_un_autre_environnement(busy):
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(busy.db.path, "live", busy.limits))
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with pytest.raises(urllib.error.HTTPError) as e:
            opener.open(f"http://127.0.0.1:{httpd.server_address[1]}/")
        assert e.value.code == 500 and "EnvironmentMismatch" in e.value.read().decode()
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_rapports_d_audit_d_une_autre_base_non_affiches(busy, tmp_path):
    """La page Audit ne doit afficher que les rapports portant sur la base affichée."""
    from app.audit import common
    from app.audit.finance import run_checks

    common.REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    autre = {"name": "security", "status": "WARN", "environment": "simulation",
             "db_path": str(tmp_path / "autre-base.db"), "counts": {"PASS": 22, "WARN": 1},
             "checks": [{"name": "sauvegardes", "status": "WARN", "detail": "AUTRE BASE"}]}
    (common.REPORTS_DIR / "security-simulation.json").write_text(json.dumps(autre), encoding="utf-8")
    (common.REPORTS_DIR / "full-simulation.json").write_text(
        json.dumps({**autre, "name": "full"}), encoding="utf-8")
    common.save_report(run_checks(busy.db, busy.limits, active_probes=False))  # rapport réel sur cette base

    status, html = render(busy.db, busy.limits, "/audit")
    assert status == 200
    assert "AUTRE BASE" not in html
    assert "autre base (" in html and "autre-base.db" in html
    assert "non exécuté sur cette base" in html
    assert "triggers_de_protection_presents" in html  # le rapport finance porte bien sur cette base
