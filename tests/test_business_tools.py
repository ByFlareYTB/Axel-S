"""Section 8/9 — Outils métier : RGPD, anti-spam, faux témoignages, espace de travail, publications."""
from __future__ import annotations

import pytest

from app.actors import OWNER
from app.security import approvals

from .helpers import call_tool, content, project

SRC = {"source_url": "https://www.exemple-entreprise.fr/equipe", "source_description": "Page équipe publique"}


def prospect(ctx, **kw):
    args = {"organization": "Exemple SAS", "contact_type": "b2b", **SRC, **kw}
    return call_tool(ctx, "sales_manager", "add_prospect", args)


# ------------------------------------------------------------------ RGPD
def test_prospect_b2b_avec_source_publique(ctx):
    r = prospect(ctx, email="contact@exemple-entreprise.fr", contact_name="Mme Durand", role_title="Gérante")
    assert r.ok, r.content
    c = ctx.db.one("SELECT * FROM contacts")
    assert c["lawful_basis"] == "legitimate_interest_b2b" and c["source_url"] == SRC["source_url"]


def test_adresse_personnelle_traitee_comme_particulier(ctx):
    r = prospect(ctx, email="jean.dupont@gmail.com")
    assert r.status == "error" and "gdpr_personal_email" in r.content


def test_particulier_sans_consentement_refuse(ctx):
    r = prospect(ctx, contact_type="b2c")
    assert r.status == "error" and "gdpr_consent_required" in r.content
    assert prospect(ctx, contact_type="b2c", consent_status="granted").ok


def test_source_obligatoire_et_publique(ctx):
    r = call_tool(ctx, "sales_manager", "add_prospect", {"organization": "X", "contact_type": "b2b"})
    assert r.status == "error"
    r = prospect(ctx, source_url="http://192.168.1.10/annuaire-interne")
    assert r.status == "error" and "url_forbidden" in r.content


def test_opposition_arrete_toute_prospection(ctx):
    cid = content(prospect(ctx, email="achat@exemple-entreprise.fr"))["contact_id"]
    msg = content(call_tool(ctx, "sales_manager", "draft_outreach", {
        "contact_id": cid, "subject": "Proposition", "body": "Bonjour, nous proposons un service utile."}))
    assert "STOP" in ctx.db.one("SELECT body FROM outreach_messages WHERE id=?", (msg["message_id"],))["body"]
    assert call_tool(ctx, "sales_manager", "record_opt_out", {"contact_id": cid}).ok
    assert ctx.db.one("SELECT status FROM outreach_messages WHERE id=?", (msg["message_id"],))["status"] == "rejected"
    r = call_tool(ctx, "sales_manager", "draft_outreach", {"contact_id": cid, "subject": "Relance",
                                                           "body": "Bonjour, je me permets de vous relancer."})
    assert r.status == "error" and "gdpr_opted_out" in r.content
    r = prospect(ctx, email="achat@exemple-entreprise.fr")         # ré-ajout du même contact refusé
    assert r.status == "error" and "gdpr_opted_out" in r.content


def test_plafond_anti_spam(ctx):
    cid = content(prospect(ctx, email="info@exemple-entreprise.fr"))["contact_id"]
    for i in range(ctx.limits.max_outreach_drafts_per_day):
        assert call_tool(ctx, "sales_manager", "draft_outreach", {
            "contact_id": cid, "subject": f"Message {i}", "body": "Bonjour, voici notre proposition commerciale."}).ok
    r = call_tool(ctx, "sales_manager", "draft_outreach", {
        "contact_id": cid, "subject": "Un de trop", "body": "Bonjour, voici notre proposition commerciale."})
    assert r.status == "error" and "outreach_daily_cap" in r.content


def test_envoi_soumis_a_autorisation_humaine(ctx):
    cid = content(prospect(ctx, email="info@exemple-entreprise.fr"))["contact_id"]
    mid = content(call_tool(ctx, "sales_manager", "draft_outreach", {
        "contact_id": cid, "subject": "Offre", "body": "Bonjour, voici notre proposition commerciale."}))["message_id"]
    r = content(call_tool(ctx, "sales_manager", "request_outreach_send", {"message_id": mid,
                                                                          "reason": "Prospect qualifié"}))
    apr = approvals.get(ctx.db, r["approval_id"])
    assert apr["status"] == "pending" and apr["kind"] == "outreach_send"
    assert ctx.db.one("SELECT status FROM outreach_messages WHERE id=?", (mid,))["status"] == "pending_approval"
    # un agent ne peut pas approuver (ni par l'outil, ni en base)
    r = call_tool(ctx, "sales_manager", "request_human_approval", {"kind": "outreach_send", "reason": "auto-ok"})
    assert ctx.db.scalar("SELECT COUNT(*) FROM approvals WHERE status='approved'") == 0
    from app.actors import Actor
    from app.errors import PermissionDenied
    with pytest.raises(PermissionDenied):
        approvals.decide(ctx.db, Actor("agent", ctx.registry.by_role("ceo")["id"]), apr["id"], True, "ok")
    approvals.decide(ctx.db, OWNER, apr["id"], True, "Message relu par le propriétaire")
    assert approvals.get(ctx.db, apr["id"])["status"] == "approved"


# ---------------------------------------------------------- témoignages
def test_faux_temoignage_refuse(ctx):
    pid = project(ctx, budget=0)
    r = call_tool(ctx, "marketing_manager", "draft_marketing_content", {
        "project_id": pid, "channel": "site", "title": "Page de vente", "objective": "Convertir",
        "content": "« Ce produit a changé ma vie » — témoignage de Marie, cliente ravie."})
    assert r.status == "error" and "fake_testimonial_risk" in r.content


def test_temoignage_declare_verifie_signale_au_proprietaire(ctx):
    pid = project(ctx, budget=0)
    r = call_tool(ctx, "marketing_manager", "draft_marketing_content", {
        "project_id": pid, "channel": "site", "title": "Page de vente", "objective": "Convertir",
        "content": "Avis client recueilli par écrit le 3 mars : « Très utile ».", "testimonials_verified": True})
    assert r.ok
    assert ctx.db.scalar("SELECT COUNT(*) FROM audit_log WHERE event_type='testimonial_claimed_verified'") == 1
    path = ctx.workspace / content(r)["path"]
    text = path.read_text(encoding="utf-8")
    assert "BROUILLON" in text and "contrôler l'authenticité" in text


# ------------------------------------------------------ espace de travail
def test_ecriture_lecture_et_secrets(ctx):
    pid = project(ctx, budget=0)
    assert call_tool(ctx, "software_engineer", "workspace_write_file",
                     {"project_id": pid, "path": "src/app.py", "content": "print('ok')\n"}).ok
    r = call_tool(ctx, "software_engineer", "workspace_read_file", {"project_id": pid, "path": "src/app.py"})
    assert r.content == "print('ok')\n"
    r = call_tool(ctx, "software_engineer", "workspace_write_file",
                  {"project_id": pid, "path": "config.py", "content": "KEY = 'sk-ant-api03-abcdefghijklmnop'"})
    assert r.status == "error" and "secret_in_file" in r.content
    r = call_tool(ctx, "software_engineer", "workspace_write_file",
                  {"project_id": "prj_inexistant", "path": "x.txt", "content": "x"})
    assert r.status == "error"


def test_site_statique_echappe_et_lien_sur(ctx):
    pid = project(ctx, budget=0)
    r = call_tool(ctx, "software_engineer", "create_static_site", {
        "project_id": pid, "title": "<script>alert(1)</script>Outil",
        "sections": [{"heading": "Pourquoi", "body": "<img src=x onerror=alert(1)>"}],
        "cta_text": "Acheter", "cta_url": "https://exemple.fr/achat"})
    assert r.ok, r.content
    html = (ctx.workspace / pid / "site" / "index.html").read_text(encoding="utf-8")
    assert "<script>" not in html and "<img" not in html and "&lt;script&gt;" in html
    for bad in ("javascript:alert(1)", "data:text/html,<b>x</b>", "//evil.example/x", " vbscript:x"):
        r = call_tool(ctx, "software_engineer", "create_static_site", {
            "project_id": pid, "title": "Site", "sections": [{"heading": "a", "body": "b"}],
            "cta_text": "Go", "cta_url": bad})
        assert r.status == "error" and "unsafe_url" in r.content, bad


# ------------------------------------------------------------- offres
def test_publication_d_offre_soumise_au_proprietaire(ctx):
    pid = project(ctx, budget=0)
    off = content(call_tool(ctx, "business_developer", "create_offer", {
        "project_id": pid, "name": "Pack modèles", "description": "Modèles de factures pour indépendants",
        "price_cents": 900, "billing": "one_time"}))
    assert off["status"] == "draft"
    r = content(call_tool(ctx, "business_developer", "request_offer_publication",
                          {"offer_id": off["offer_id"], "reason": "Prêt à vendre"}))
    assert r["status"] == "pending_publication"
    r = call_tool(ctx, "business_developer", "request_offer_publication",
                  {"offer_id": off["offer_id"], "reason": "Encore"})
    assert r.status == "error" and "offer_not_draft" in r.content
    assert ctx.db.one("SELECT status FROM offers")["status"] == "pending_publication"


def test_proposition_commerciale_brouillon(ctx):
    pid = project(ctx, budget=0)
    r = content(call_tool(ctx, "business_developer", "draft_proposal", {
        "project_id": pid, "title": "Proposition", "content": "Nous proposons un accompagnement en trois étapes."}))
    text = (ctx.workspace / r["path"]).read_text(encoding="utf-8")
    assert "BROUILLON — non envoyé" in text
