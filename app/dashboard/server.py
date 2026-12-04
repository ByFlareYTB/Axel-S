"""Tableau de bord web (français), en LECTURE SEULE.

* Serveur HTTP de la bibliothèque standard (aucune dépendance web lourde).
* Écoute par défaut sur 127.0.0.1 uniquement (pas d'exposition réseau).
* Méthodes GET/HEAD seulement : aucune action ne peut être déclenchée depuis
  le navigateur (les décisions passent par la CLI du propriétaire).
* Gabarits Jinja2 avec échappement HTML automatique (les contenus produits par
  les agents ou issus du Web ne peuvent pas injecter de script).
* En-têtes de sécurité : CSP sans script, interdiction d'iframe, no-referrer.

Lancement : python -m app dashboard --env simulation [--port 8765]
"""
from __future__ import annotations

import json
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

from jinja2 import Environment, FileSystemLoader, select_autoescape

from ..config import Limits
from ..db.connection import Database
from ..finance.money import fmt
from . import data

TEMPLATES = Path(__file__).with_name("templates")

PAGES = {
    "/": ("overview", "overview.html", "A. Vue globale"),
    "/portefeuille": ("portfolio", "portfolio.html", "B. Portefeuille"),
    "/agents": ("agents", "agents.html", "C. Multi-agents"),
    "/tresorerie": ("treasury", "treasury.html", "D. Trésorerie"),
    "/reinvestissements": ("reinvestments", "reinvestments.html", "E. Réinvestissements"),
    "/audit": ("audit", "audit.html", "F. Audit"),
}

SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; img-src 'self' data:; "
                               "form-action 'none'; frame-ancestors 'none'; base-uri 'none'",
    "X-Frame-Options": "DENY",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}


def _micro(v) -> str:
    v = int(v or 0)
    return f"{v / 1_000_000:.4f} USD"


def _bp(v) -> str:
    if v is None:
        return "—"
    return f"{int(v) / 100:.2f} %"


def _dt(v) -> str:
    if not v:
        return "—"
    return str(v).replace("T", " ")[:19]


def _short(v, n: int = 140) -> str:
    s = "" if v is None else str(v)
    return s if len(s) <= n else s[: n - 1] + "…"


def _jsonpretty(v) -> str:
    try:
        return json.dumps(json.loads(v) if isinstance(v, str) else v, ensure_ascii=False, indent=1)
    except (TypeError, ValueError):
        return str(v)


def make_env() -> Environment:
    env = Environment(loader=FileSystemLoader(str(TEMPLATES)), autoescape=select_autoescape(["html"]),
                      trim_blocks=True, lstrip_blocks=True)
    env.filters.update(usd=lambda c: fmt(c), micro=_micro, bp=_bp, dt=_dt, short=_short, jsonpretty=_jsonpretty)
    return env


def render(db: Database, limits: Limits, path: str, env: Environment | None = None) -> tuple[int, str]:
    env = env or make_env()
    page = PAGES.get(path)
    if page is None:
        return 404, env.get_template("base.html").render(title="Page introuvable", pages=PAGES, current=path,
                                                         environment=db.environment, not_found=True)
    key, template, title = page
    ctx = data.VIEWS[key](db, limits)
    return 200, env.get_template(template).render(title=title, pages=PAGES, current=path,
                                                  environment=db.environment, d=ctx, limits=limits)


def make_handler(db_path: Path, environment: str, limits: Limits):
    env = make_env()

    class Handler(BaseHTTPRequestHandler):
        server_version = "EntrepreneurDashboard/0.3"

        def _send(self, status: int, body: str, ctype: str = "text/html; charset=utf-8") -> None:
            raw = body.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(raw)))
            for k, v in SECURITY_HEADERS.items():
                self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(raw)

        def do_GET(self):  # noqa: N802
            path = urlparse(self.path).path.rstrip("/") or "/"
            db = None
            try:
                db = Database(db_path, environment)
                if path == "/api/summary":
                    s = data.overview(db, limits)["summary"]
                    self._send(200, json.dumps(s, ensure_ascii=False, default=str), "application/json; charset=utf-8")
                    return
                status, body = render(db, limits, path, env)
                self._send(status, body)
            except Exception as e:  # noqa: BLE001 - aucune trace interne envoyée au navigateur
                self._send(500, f"<h1>Erreur interne</h1><p>{type(e).__name__}</p>")
            finally:
                if db is not None:
                    db.close()

        def do_HEAD(self):  # noqa: N802
            self.do_GET()

        def _refuse(self):
            self._send(HTTPStatus.METHOD_NOT_ALLOWED, "<h1>405</h1><p>Tableau de bord en lecture seule.</p>")

        do_POST = do_PUT = do_DELETE = do_PATCH = _refuse  # noqa: N815

        def log_message(self, format, *args):  # noqa: A002 - silence des journaux d'accès
            pass

    return Handler


def serve(db_path: Path, environment: str, limits: Limits, host: str = "127.0.0.1", port: int = 8765) -> None:
    if not Path(db_path).exists():
        raise SystemExit(f"Base introuvable: {db_path}. Initialisez-la : python -m app init --env {environment}")
    if host not in ("127.0.0.1", "localhost", "::1"):
        print("ATTENTION : le tableau de bord n'a pas d'authentification ; ne l'exposez pas sur un réseau.")
    httpd = ThreadingHTTPServer((host, port), make_handler(Path(db_path), environment, limits))
    print(f"Tableau de bord ({environment}) : http://{host}:{port}/  — Ctrl+C pour arrêter")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
