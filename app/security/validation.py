"""Validation des données externes : URL (anti-SSRF), e-mails, chemins de fichiers."""
from __future__ import annotations

import ipaddress
import re
import socket
from pathlib import Path
from urllib.parse import urlparse

from ..errors import PolicyViolation, ValidationError

PERSONAL_EMAIL_DOMAINS = {
    "gmail.com", "googlemail.com", "yahoo.com", "yahoo.fr", "hotmail.com", "hotmail.fr", "outlook.com",
    "outlook.fr", "live.com", "live.fr", "msn.com", "icloud.com", "me.com", "aol.com", "orange.fr", "wanadoo.fr",
    "free.fr", "sfr.fr", "laposte.net", "gmx.com", "gmx.fr", "proton.me", "protonmail.com", "yandex.com",
    "bbox.fr", "neuf.fr",
}
_EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+\-]{1,64}@[A-Za-z0-9.\-]{1,190}\.[A-Za-z]{2,24}$")


def validate_email(email: str) -> str:
    email = (email or "").strip().lower()
    if not _EMAIL_RE.match(email):
        raise ValidationError(f"Adresse e-mail invalide: {email!r}")
    return email


def is_personal_email(email: str) -> bool:
    return validate_email(email).split("@", 1)[1] in PERSONAL_EMAIL_DOMAINS


def _ip_is_public(ip: str) -> bool:
    addr = ipaddress.ip_address(ip)
    return not (addr.is_private or addr.is_loopback or addr.is_link_local or addr.is_multicast
                or addr.is_reserved or addr.is_unspecified)


def validate_public_url(url: str, *, resolve: bool = True) -> str:
    """Refuse : schémas non http(s), identifiants dans l'URL, ports exotiques,
    hôtes internes (SSRF : localhost, IP privées, métadonnées cloud)."""
    if not isinstance(url, str) or len(url) > 2000:
        raise ValidationError("URL invalide")
    p = urlparse(url.strip())
    if p.scheme not in ("http", "https"):
        raise PolicyViolation("url_forbidden", f"Schéma interdit: {p.scheme!r}")
    if p.username or p.password:
        raise PolicyViolation("url_forbidden", "Identifiants dans l'URL interdits")
    if p.port not in (None, 80, 443):
        raise PolicyViolation("url_forbidden", "Port non autorisé")
    host = (p.hostname or "").lower()
    if not host or host in ("localhost",) or host.endswith(".local") or host.endswith(".internal"):
        raise PolicyViolation("url_forbidden", f"Hôte interne interdit: {host!r}")
    try:
        ipaddress.ip_address(host)
        if not _ip_is_public(host):
            raise PolicyViolation("url_forbidden", f"Adresse IP non publique: {host}")
    except ValueError:
        if resolve:
            try:
                infos = socket.getaddrinfo(host, None)
            except socket.gaierror as e:
                raise ValidationError(f"Hôte introuvable: {host}") from e
            for info in infos:
                if not _ip_is_public(info[4][0]):
                    raise PolicyViolation("url_forbidden", f"{host} résout vers une adresse non publique")
    return url.strip()


_SAFE_PART = re.compile(r"^[A-Za-z0-9._\-]+$")


def safe_path(root: Path, relative: str) -> Path:
    """Résout ``relative`` sous ``root`` en refusant toute sortie (.., chemins absolus, liens)."""
    if not isinstance(relative, str) or not relative.strip() or len(relative) > 300:
        raise ValidationError("Chemin invalide")
    rel = relative.strip().replace("\\", "/")
    if rel.startswith("/") or ":" in rel:
        raise PolicyViolation("path_forbidden", "Chemin absolu interdit")
    parts = [p for p in rel.split("/") if p not in ("", ".")]
    if any(p == ".." or not _SAFE_PART.match(p) for p in parts):
        raise PolicyViolation("path_forbidden", f"Composant de chemin interdit dans {relative!r}")
    root = root.resolve()
    target = (root / "/".join(parts)).resolve()
    if root != target and root not in target.parents:
        raise PolicyViolation("path_forbidden", "Sortie de l'espace de travail interdite")
    return target
