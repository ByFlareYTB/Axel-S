"""Outils commerciaux : recherche, concurrence, offres, propositions, prospection
(RGPD), factures, développement logiciel, sites, marketing, stratégie.

Toute action externe (envoi, publication, émission de facture, paiement) reste
au stade de brouillon tant que le propriétaire ne l'a pas autorisée.
"""
from __future__ import annotations

import html
import json
import re

from ..db.connection import dumps, new_id
from ..decisions import record as record_decision
from ..errors import PolicyViolation, ValidationError
from ..security import approvals, audit_log, injection
from ..security.validation import is_personal_email, safe_path, validate_email, validate_public_url
from .base import Tool, ToolCall, schema
from .core import _cents, _s

MAX_FILE_BYTES = 100_000


# ------------------------------------------------------------------ recherche
def t_fetch_url(ctx, call, args):
    url = validate_public_url(args["url"])
    if ctx.http_fetcher is None:
        raise PolicyViolation("not_configured", "Aucun accès HTTP configuré dans cet environnement")
    content_type, text = ctx.http_fetcher(url)
    if not any(ct in (content_type or "") for ct in ("text/", "json", "xml")):
        raise PolicyViolation("content_type_refused", f"Type de contenu refusé: {content_type}")
    text = re.sub(r"<script.*?</script>|<style.*?</style>", " ", text, flags=re.S | re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"\s+", " ", html.unescape(text)).strip()
    wrapped, findings = injection.wrap_untrusted(url, text, max_chars=args.get("max_chars", 8000))
    if findings:
        audit_log.log_event(ctx.db, f"agent:{call.agent_id}", "prompt_injection_suspected", severity="alert",
                            subject_type="url", subject_id=url[:200], details={"patterns": findings,
                                                                               "mission_id": call.mission_id})
    return wrapped


def t_record_opportunity(ctx, call, args):
    oid = new_id("opp")
    with ctx.db.transaction() as c:
        c.execute(
            """INSERT INTO opportunities(id, title, description, market, target_customer, evidence, sources, score,
                   estimated_revenue_cents, estimated_cost_cents, status, created_by, created_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,'identified',?,?)""",
            (oid, args["title"], args["description"], args["market"], args["target_customer"],
             dumps(args.get("evidence", [])), dumps(args.get("sources", [])), args["score"],
             args.get("estimated_revenue_cents", 0), args.get("estimated_cost_cents", 0),
             f"agent:{call.agent_id}", ctx.db.now()))
    ctx.memory.save(kind="strategy", content=f"Opportunité « {args['title']} » (score {args['score']}): "
                                             f"{args['description'][:300]}", created_by=f"agent:{call.agent_id}",
                    agent_id=None, importance=3, source_mission_id=call.mission_id)
    return {"opportunity_id": oid}


def t_record_competitor(ctx, call, args):
    if args.get("url"):
        validate_public_url(args["url"], resolve=False)
    cid = new_id("cmp")
    with ctx.db.transaction() as c:
        c.execute(
            """INSERT INTO competitors(id, opportunity_id, name, url, pricing, strengths, weaknesses, created_by,
                                       created_at) VALUES (?,?,?,?,?,?,?,?,?)""",
            (cid, args.get("opportunity_id"), args["name"], args.get("url"), args.get("pricing"),
             args.get("strengths"), args.get("weaknesses"), f"agent:{call.agent_id}", ctx.db.now()))
    return {"competitor_id": cid}


def t_list_opportunities(ctx, call, args):
    rows = ctx.db.all("SELECT id, title, market, score, status, estimated_revenue_cents, estimated_cost_cents, created_at "
                      "FROM opportunities ORDER BY score DESC, created_at DESC LIMIT 20")
    return {"opportunities": [dict(r) for r in rows]}


# ------------------------------------------------------------- offres / ventes
def _project(ctx, project_id):
    p = ctx.db.one("SELECT * FROM projects WHERE id=?", (project_id,))
    if p is None:
        raise ValidationError(f"Projet inconnu: {project_id}")
    if p["status"] == "closed":
        raise PolicyViolation("project_closed", "Projet fermé")
    return p


def t_create_offer(ctx, call, args):
    _project(ctx, args["project_id"])
    oid = new_id("off")
    with ctx.db.transaction() as c:
        c.execute(
            """INSERT INTO offers(id, project_id, name, description, price_cents, currency, billing, status, created_by,
                                  created_at) VALUES (?,?,?,?,?,?,?,'draft',?,?)""",
            (oid, args["project_id"], args["name"], args["description"], args["price_cents"], ctx.limits.currency,
             args["billing"], f"agent:{call.agent_id}", ctx.db.now()))
    return {"offer_id": oid, "status": "draft"}


def t_request_offer_publication(ctx, call, args):
    off = ctx.db.one("SELECT * FROM offers WHERE id=?", (args["offer_id"],))
    if off is None:
        raise ValidationError("Offre inconnue")
    if off["status"] != "draft":
        raise PolicyViolation("offer_not_draft", f"Offre déjà {off['status']}")
    aid = approvals.request(ctx.db, call.actor, "product_publication", args["reason"],
                            payload={"offer_id": off["id"], "name": off["name"], "price_cents": off["price_cents"],
                                     "channel": args.get("channel")}, project_id=off["project_id"])
    with ctx.db.transaction() as c:
        c.execute("UPDATE offers SET status='pending_publication', approval_id=? WHERE id=?", (aid, off["id"]))
    return {"approval_id": aid, "status": "pending_publication"}


def t_draft_proposal(ctx, call, args):
    p = _project(ctx, args["project_id"])
    pid = new_id("prop")
    path = safe_path(ctx.workspace, f"{p['id']}/proposals/{pid}.md")
    path.parent.mkdir(parents=True, exist_ok=True)
    body = f"# {args['title']}\n\n{args['content']}\n\n---\nBROUILLON — non envoyé. Envoi soumis à autorisation humaine.\n"
    if len(body.encode()) > MAX_FILE_BYTES:
        raise ValidationError("Proposition trop longue")
    path.write_text(body, encoding="utf-8")
    with ctx.db.transaction() as c:
        c.execute(
            """INSERT INTO commercial_proposals(id, project_id, contact_id, offer_id, title, content_path, amount_cents,
                                                status, created_by, created_at) VALUES (?,?,?,?,?,?,?,'draft',?,?)""",
            (pid, p["id"], args.get("contact_id"), args.get("offer_id"), args["title"],
             str(path.relative_to(ctx.workspace)), args.get("amount_cents", 0), f"agent:{call.agent_id}", ctx.db.now()))
    return {"proposal_id": pid, "path": str(path.relative_to(ctx.workspace)), "status": "draft"}


def t_add_prospect(ctx, call, args):
    """Contrôles RGPD / prospection : source publique citée, B2B par défaut,
    B2C uniquement avec consentement, minimisation des données."""
    validate_public_url(args["source_url"], resolve=False)
    email = validate_email(args["email"]) if args.get("email") else None
    contact_type = args["contact_type"]
    consent = args.get("consent_status", "none")
    if email and is_personal_email(email) and contact_type == "b2b":
        raise PolicyViolation("gdpr_personal_email",
                              "Adresse de messagerie personnelle : traiter comme particulier (B2C) — consentement requis")
    if contact_type == "b2c" and consent != "granted":
        raise PolicyViolation("gdpr_consent_required",
                              "Prospection d'un particulier interdite sans consentement préalable (B2C)")
    if email and ctx.db.one("SELECT 1 FROM contacts WHERE email=? AND opted_out=1", (email,)):
        raise PolicyViolation("gdpr_opted_out", "Ce contact s'est opposé à la prospection")
    cid = new_id("ctc")
    with ctx.db.transaction() as c:
        c.execute(
            """INSERT INTO contacts(id, project_id, organization, contact_name, role_title, email, source_url,
                   source_description, contact_type, lawful_basis, consent_status, opted_out, created_by, created_at,
                   notes) VALUES (?,?,?,?,?,?,?,?,?,?,?,0,?,?,?)""",
            (cid, args.get("project_id"), args["organization"], args.get("contact_name"), args.get("role_title"),
             email, args["source_url"], args["source_description"], contact_type,
             "consent" if contact_type == "b2c" else "legitimate_interest_b2b", consent,
             f"agent:{call.agent_id}", ctx.db.now(), args.get("notes")))
    return {"contact_id": cid}


def t_record_opt_out(ctx, call, args):
    with ctx.db.transaction() as c:
        cur = c.execute("UPDATE contacts SET opted_out=1, consent_status=CASE WHEN consent_status='granted' "
                        "THEN 'withdrawn' ELSE consent_status END WHERE id=?", (args["contact_id"],))
        if cur.rowcount != 1:
            raise ValidationError("Contact inconnu")
        c.execute("UPDATE outreach_messages SET status='rejected' WHERE contact_id=? AND status IN "
                  "('draft','pending_approval','approved')", (args["contact_id"],))
    audit_log.log_event(ctx.db, f"agent:{call.agent_id}", "gdpr_opt_out", subject_type="contact",
                        subject_id=args["contact_id"])
    return {"contact_id": args["contact_id"], "opted_out": True}


OPT_OUT_RE = re.compile(r"(désinscri|desinscri|opposer|unsubscribe|ne plus recevoir|stop)", re.I)


def t_draft_outreach(ctx, call, args):
    contact = ctx.db.one("SELECT * FROM contacts WHERE id=?", (args["contact_id"],))
    if contact is None:
        raise ValidationError("Contact inconnu")
    if contact["opted_out"]:
        raise PolicyViolation("gdpr_opted_out", "Contact opposé à la prospection")
    if contact["contact_type"] == "b2c" and contact["consent_status"] != "granted":
        raise PolicyViolation("gdpr_consent_required", "Consentement requis pour un particulier")
    today_count = int(ctx.db.scalar("SELECT COUNT(*) FROM outreach_messages WHERE created_at >= ?",
                                    (ctx.db.today(),), 0))
    if today_count >= ctx.limits.max_outreach_drafts_per_day:
        raise PolicyViolation("outreach_daily_cap", "Plafond quotidien de messages de prospection atteint (anti-spam)")
    body = args["body"]
    if not OPT_OUT_RE.search(body):
        body += ("\n\n—\nVous recevez ce message car votre activité professionnelle correspond à notre offre. "
                 "Pour ne plus recevoir de messages, répondez « STOP » (droit d'opposition, RGPD).")
    if injection.scan(body):
        audit_log.log_event(ctx.db, f"agent:{call.agent_id}", "outreach_suspicious_content", severity="warning",
                            subject_type="contact", subject_id=contact["id"])
    mid = new_id("msg")
    with ctx.db.transaction() as c:
        c.execute(
            """INSERT INTO outreach_messages(id, contact_id, project_id, channel, subject, body, status, created_by,
                                             created_at) VALUES (?,?,?,?,?,?,'draft',?,?)""",
            (mid, contact["id"], args.get("project_id") or contact["project_id"], args.get("channel", "email"),
             args["subject"], body, f"agent:{call.agent_id}", ctx.db.now()))
    return {"message_id": mid, "status": "draft",
            "note": "Brouillon uniquement : l'envoi exige l'autorisation du propriétaire (request_outreach_send)."}


def t_request_outreach_send(ctx, call, args):
    msg = ctx.db.one("SELECT * FROM outreach_messages WHERE id=?", (args["message_id"],))
    if msg is None or msg["status"] != "draft":
        raise ValidationError("Message inconnu ou non brouillon")
    aid = approvals.request(ctx.db, call.actor, "outreach_send", args["reason"],
                            payload={"message_id": msg["id"], "contact_id": msg["contact_id"], "subject": msg["subject"]},
                            project_id=msg["project_id"])
    with ctx.db.transaction() as c:
        c.execute("UPDATE outreach_messages SET status='pending_approval', approval_id=? WHERE id=?", (aid, msg["id"]))
    return {"approval_id": aid}


def t_create_invoice(ctx, call, args):
    _project(ctx, args["project_id"])
    iid = new_id("invc")
    with ctx.db.transaction() as c:
        c.execute(
            """INSERT INTO invoices(id, project_id, contact_id, offer_id, description, amount_cents, currency, status,
                   due_date, created_by, created_at, updated_at) VALUES (?,?,?,?,?,?,?,'draft',?,?,?,?)""",
            (iid, args["project_id"], args.get("contact_id"), args.get("offer_id"), args["description"],
             args["amount_cents"], ctx.limits.currency, args.get("due_date"), f"agent:{call.agent_id}",
             ctx.db.now(), ctx.db.now()))
    return {"invoice_id": iid, "status": "draft",
            "note": "Émission et encaissement : par le propriétaire uniquement."}


def t_sales_report(ctx, call, args):
    db = ctx.db
    return {
        "contacts": int(db.scalar("SELECT COUNT(*) FROM contacts", (), 0)),
        "contacts_opted_out": int(db.scalar("SELECT COUNT(*) FROM contacts WHERE opted_out=1", (), 0)),
        "outreach_by_status": {r["status"]: r["n"] for r in db.all(
            "SELECT status, COUNT(*) n FROM outreach_messages GROUP BY status")},
        "invoices_by_status": {r["status"]: {"count": r["n"], "amount_cents": r["s"]} for r in db.all(
            "SELECT status, COUNT(*) n, SUM(amount_cents) s FROM invoices GROUP BY status")},
        "revenue_by_project_cents": {r["project_id"]: r["s"] for r in db.all(
            "SELECT project_id, SUM(amount_cents) s FROM journal_entries WHERE kind='revenue' GROUP BY project_id")},
        "offers_by_status": {r["status"]: r["n"] for r in db.all("SELECT status, COUNT(*) n FROM offers GROUP BY status")},
    }


# --------------------------------------------------------- espace logiciel
def _ws_path(ctx, project_id: str, rel: str):
    _project(ctx, project_id)
    # le chemin demandé est validé TEL QUEL (un chemin absolu est refusé, jamais ré-enraciné)
    return safe_path(ctx.workspace / project_id, rel)


def t_workspace_write_file(ctx, call, args):
    content = args["content"]
    if len(content.encode("utf-8")) > MAX_FILE_BYTES:
        raise ValidationError(f"Fichier limité à {MAX_FILE_BYTES} octets")
    if re.search(r"(sk-ant-[A-Za-z0-9_\-]{10,}|-----BEGIN [A-Z ]*PRIVATE KEY-----)", content):
        raise PolicyViolation("secret_in_file", "Le fichier semble contenir une clé secrète")
    path = _ws_path(ctx, args["project_id"], args["path"])
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return {"path": str(path.relative_to(ctx.workspace)), "bytes": len(content.encode("utf-8"))}


def t_workspace_read_file(ctx, call, args):
    path = _ws_path(ctx, args["project_id"], args["path"])
    if not path.is_file():
        raise ValidationError("Fichier inexistant")
    return path.read_text(encoding="utf-8", errors="replace")[:MAX_FILE_BYTES]


def t_workspace_list(ctx, call, args):
    _project(ctx, args["project_id"])
    root = safe_path(ctx.workspace, args["project_id"])
    if not root.exists():
        return {"files": []}
    return {"files": sorted(str(p.relative_to(root)) for p in root.rglob("*") if p.is_file())[:200]}


def t_create_static_site(ctx, call, args):
    title = html.escape(args["title"])
    sections = "".join(
        f"<section><h2>{html.escape(s['heading'])}</h2><p>{html.escape(s['body']).replace(chr(10), '<br>')}</p></section>"
        for s in args["sections"])
    cta = ""
    cta_url = args.get("cta_url", "#").strip()
    if not re.match(r"^(https?://|mailto:|#|/(?!/))", cta_url, re.I):
        raise PolicyViolation("unsafe_url", "Lien d'appel à l'action refusé (http(s), mailto, # ou chemin relatif uniquement)")
    if args.get("cta_text"):
        cta = f'<p class="cta"><a href="{html.escape(cta_url)}">{html.escape(args["cta_text"])}</a></p>'
    page = (f"<!DOCTYPE html><html lang=\"fr\"><head><meta charset=\"utf-8\"><meta name=\"viewport\" "
            f"content=\"width=device-width, initial-scale=1\"><title>{title}</title><style>body{{font-family:system-ui,"
            f"sans-serif;max-width:760px;margin:2rem auto;padding:0 1rem;line-height:1.55}}.cta a{{background:#1d4ed8;"
            f"color:#fff;padding:.7rem 1.2rem;border-radius:6px;text-decoration:none}}</style></head><body>"
            f"<h1>{title}</h1>{sections}{cta}<footer><small>Mentions légales à compléter par le propriétaire avant "
            f"publication.</small></footer></body></html>")
    return t_workspace_write_file(ctx, call, {"project_id": args["project_id"], "path": "site/index.html",
                                              "content": page})


# ------------------------------------------------------------ marketing
def t_draft_marketing_content(ctx, call, args):
    if injection.scan(args["content"]):
        audit_log.log_event(ctx.db, f"agent:{call.agent_id}", "marketing_suspicious_content", severity="warning")
    mentions_testimonial = bool(re.search(r"(témoignage|temoignage|testimonial|avis client|review)", args["content"], re.I))
    if mentions_testimonial and not args.get("testimonials_verified"):
        raise PolicyViolation("fake_testimonial_risk",
                              "Témoignages/avis interdits sauf s'ils sont réels et vérifiés (testimonials_verified)")
    cid = new_id("mkt")
    warning = ""
    if mentions_testimonial:
        # la vérification est DÉCLARÉE par l'agent : elle est signalée au propriétaire, qui doit la contrôler
        audit_log.log_event(ctx.db, f"agent:{call.agent_id}", "testimonial_claimed_verified", severity="alert",
                            subject_type="marketing_content", subject_id=cid,
                            details={"project_id": args["project_id"], "mission_id": call.mission_id})
        warning = ("\nATTENTION : ce brouillon cite des témoignages/avis déclarés vérifiés par un agent. "
                   "Le propriétaire doit en contrôler l'authenticité avant toute publication.\n")
    res = t_workspace_write_file(ctx, call, {
        "project_id": args["project_id"], "path": f"marketing/{cid}.md",
        "content": f"# {args['title']}\n\nCanal: {args['channel']}\nObjectif: {args['objective']}\n\n{args['content']}\n\n"
                   f"---\nBROUILLON — publication soumise à autorisation humaine.\n{warning}"})
    return {"content_id": cid, **res, "status": "draft"}


# ------------------------------------------------------------- stratégie
def t_recommend_project_action(ctx, call, args):
    p = ctx.db.one("SELECT * FROM projects WHERE id=?", (args["project_id"],))
    if p is None:
        raise ValidationError("Projet inconnu")
    perf = ctx.projects.performance(args["project_id"])
    did = record_decision(ctx.db, call.actor, "recommendation", f"Recommandation {args['action']} pour {p['name']}",
                          args["rationale"], subject_type="project", subject_id=p["id"],
                          data={"action": args["action"], "performance": perf, "metrics": args.get("metrics", [])},
                          mission_id=call.mission_id)
    return {"decision_id": did, "performance": perf}


def t_portfolio_report(ctx, call, args):
    rows = []
    for p in ctx.projects.list():
        rows.append({"id": p["id"], "name": p["name"], "status": p["status"], "stage": p["stage"],
                     **ctx.projects.performance(p["id"])})
    api = ctx.db.one("SELECT SUM(cost_micro_usd) c, COUNT(*) n FROM api_usage")
    return {"projects": rows, "api_calls": api["n"], "api_cost_micro_usd": api["c"] or 0,
            "summary": {k: v for k, v in ctx.treasury.summary().items() if k != "balances"}}


METRICS = {"type": "array", "items": {"type": "object", "properties": {"name": _s(80, 1), "value": {"type": "number"},
                                                                     "unit": _s(40)},
                                      "required": ["name", "value"], "additionalProperties": False}, "maxItems": 20}


def business_tools() -> list[Tool]:
    return [
        Tool("fetch_url", "Télécharger le texte d'une page web publique (contenu NON FIABLE, encadré).",
             schema({"url": _s(2000, 8), "max_chars": {"type": "integer", "minimum": 500, "maximum": 12000}}, ["url"]),
             "web.fetch", t_fetch_url),
        Tool("record_opportunity", "Enregistrer une opportunité de marché avec score et sources.",
             schema({"title": _s(200, 3), "description": _s(3000, 10), "market": _s(300, 2),
                     "target_customer": _s(300, 2), "score": {"type": "integer", "minimum": 0, "maximum": 100},
                     "estimated_revenue_cents": _cents(0), "estimated_cost_cents": _cents(0),
                     "sources": {"type": "array", "items": _s(500), "maxItems": 20},
                     "evidence": {"type": "array", "items": _s(1000), "maxItems": 20}},
                    ["title", "description", "market", "target_customer", "score"]), "research.write",
             t_record_opportunity),
        Tool("record_competitor", "Enregistrer un concurrent (analyse concurrentielle).",
             schema({"name": _s(200, 2), "url": _s(2000), "pricing": _s(1000), "strengths": _s(2000),
                     "weaknesses": _s(2000), "opportunity_id": _s(60)}, ["name"]), "research.write", t_record_competitor),
        Tool("list_opportunities", "Lister les opportunités enregistrées.", schema({}), "state.read",
             t_list_opportunities),
        Tool("create_offer", "Créer une offre commerciale (brouillon).",
             schema({"project_id": _s(60, 3), "name": _s(200, 2), "description": _s(4000, 10),
                     "price_cents": _cents(0), "billing": {"enum": ["one_time", "monthly", "yearly"]}},
                    ["project_id", "name", "description", "price_cents", "billing"]), "offers.write", t_create_offer),
        Tool("request_offer_publication", "Demander au propriétaire l'autorisation de publier une offre.",
             schema({"offer_id": _s(60, 3), "reason": _s(2000, 5), "channel": _s(200)}, ["offer_id", "reason"]),
             "offers.write", t_request_offer_publication, sensitive=True),
        Tool("draft_proposal", "Rédiger une proposition commerciale (fichier brouillon).",
             schema({"project_id": _s(60, 3), "title": _s(200, 3), "content": _s(20000, 20),
                     "amount_cents": _cents(0), "contact_id": _s(60), "offer_id": _s(60)},
                    ["project_id", "title", "content"]), "proposals.write", t_draft_proposal),
        Tool("add_prospect", "Ajouter un prospect (contrôles RGPD : source publique, B2B, consentement B2C).",
             schema({"organization": _s(200, 2), "contact_name": _s(200), "role_title": _s(200), "email": _s(254),
                     "source_url": _s(2000, 8), "source_description": _s(500, 5),
                     "contact_type": {"enum": ["b2b", "b2c"]}, "consent_status": {"enum": ["none", "granted"]},
                     "project_id": _s(60), "notes": _s(1000)},
                    ["organization", "source_url", "source_description", "contact_type"]), "sales.manage",
             t_add_prospect),
        Tool("record_opt_out", "Enregistrer l'opposition d'un contact (arrêt immédiat de toute prospection).",
             schema({"contact_id": _s(60, 3)}, ["contact_id"]), "sales.manage", t_record_opt_out),
        Tool("draft_outreach", "Rédiger un message de prospection (brouillon, mention d'opposition ajoutée).",
             schema({"contact_id": _s(60, 3), "subject": _s(200, 3), "body": _s(5000, 20),
                     "channel": {"enum": ["email", "linkedin", "other"]}, "project_id": _s(60)},
                    ["contact_id", "subject", "body"]), "sales.manage", t_draft_outreach),
        Tool("request_outreach_send", "Demander au propriétaire l'autorisation d'envoyer un message.",
             schema({"message_id": _s(60, 3), "reason": _s(2000, 5)}, ["message_id", "reason"]), "sales.manage",
             t_request_outreach_send, sensitive=True),
        Tool("create_invoice", "Préparer une facture (brouillon ; émission et encaissement par le propriétaire).",
             schema({"project_id": _s(60, 3), "description": _s(1000, 3), "amount_cents": _cents(),
                     "contact_id": _s(60), "offer_id": _s(60), "due_date": _s(10)},
                    ["project_id", "description", "amount_cents"]), "sales.manage", t_create_invoice),
        Tool("sales_report", "Suivi des ventes : contacts, messages, factures, revenus par projet.", schema({}),
             "sales.read", t_sales_report),
        Tool("workspace_write_file", "Écrire un fichier dans l'espace de travail du projet (100 Ko max).",
             schema({"project_id": _s(60, 3), "path": _s(300, 1), "content": {"type": "string",
                                                                              "maxLength": MAX_FILE_BYTES}},
                    ["project_id", "path", "content"]), "workspace.write", t_workspace_write_file),
        Tool("workspace_read_file", "Lire un fichier de l'espace de travail du projet.",
             schema({"project_id": _s(60, 3), "path": _s(300, 1)}, ["project_id", "path"]), "workspace.read",
             t_workspace_read_file),
        Tool("workspace_list", "Lister les fichiers d'un projet.", schema({"project_id": _s(60, 3)}, ["project_id"]),
             "workspace.read", t_workspace_list),
        Tool("create_static_site", "Générer un site statique (HTML échappé) pour un projet.",
             schema({"project_id": _s(60, 3), "title": _s(200, 2),
                     "sections": {"type": "array", "minItems": 1, "maxItems": 12,
                                  "items": {"type": "object", "properties": {"heading": _s(200, 1),
                                                                             "body": _s(5000, 1)},
                                            "required": ["heading", "body"], "additionalProperties": False}},
                     "cta_text": _s(100), "cta_url": _s(500)}, ["project_id", "title", "sections"]),
             "workspace.write", t_create_static_site),
        Tool("draft_marketing_content", "Rédiger un contenu marketing (brouillon, sans faux témoignage).",
             schema({"project_id": _s(60, 3), "channel": _s(100, 2), "title": _s(200, 3), "objective": _s(500, 5),
                     "content": _s(20000, 20), "testimonials_verified": {"type": "boolean"}},
                    ["project_id", "channel", "title", "objective", "content"]), "marketing.write",
             t_draft_marketing_content),
        Tool("recommend_project_action", "Recommander renforcer / maintenir / suspendre / fermer un projet.",
             schema({"project_id": _s(60, 3), "action": {"enum": ["reinforce", "maintain", "suspend", "close"]},
                     "rationale": _s(4000, 10), "metrics": METRICS}, ["project_id", "action", "rationale"]),
             "projects.read", t_recommend_project_action),
        Tool("portfolio_report", "Rapport de performance du portefeuille.", schema({}), "projects.read",
             t_portfolio_report),
    ]


SUBMIT_RESULT_TOOL = {
    "name": "submit_result",
    "description": "Terminer la mission en livrant un résultat structuré et mesurable. À appeler une seule fois, en dernier.",
    "input_schema": schema({
        "status": {"enum": ["success", "partial", "failed"]},
        "summary": _s(4000, 5),
        "deliverables": {"type": "array", "items": _s(1000), "maxItems": 30},
        "metrics": METRICS,
        "next_steps": {"type": "array", "items": _s(1000), "maxItems": 15},
    }, ["status", "summary"]),
}
