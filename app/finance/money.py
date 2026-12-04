"""Montants monétaires en centimes entiers. Aucun float dans la comptabilité."""
from __future__ import annotations

import re

from ..errors import ValidationError

_AMOUNT_RE = re.compile(r"^\s*(-)?(\d+)(?:[.,](\d{1,2}))?\s*$")


def to_cents(value) -> int:
    """Convertit '12.34', '12,34', 12 (unités) en centimes. Refuse les floats ambigus."""
    if isinstance(value, bool):
        raise ValidationError("Montant booléen refusé")
    if isinstance(value, int):
        return value * 100
    if isinstance(value, float):
        raise ValidationError("Les montants float sont refusés : utilisez des centimes entiers ou une chaîne '12.34'")
    m = _AMOUNT_RE.match(str(value))
    if not m:
        raise ValidationError(f"Montant invalide: {value!r}")
    sign, units, frac = m.groups()
    cents = int(units) * 100 + int((frac or "0").ljust(2, "0"))
    return -cents if sign else cents


def require_cents(value, *, positive: bool = True, field: str = "amount_cents") -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError(f"{field} doit être un entier de centimes (reçu {type(value).__name__})")
    if positive and value <= 0:
        raise ValidationError(f"{field} doit être strictement positif")
    return value


def fmt(cents: int | None, currency: str = "USD") -> str:
    if cents is None:
        return "—"
    sign = "-" if cents < 0 else ""
    c = abs(int(cents))
    return f"{sign}{c // 100}.{c % 100:02d} {currency}"


def micro_usd_to_cents_ceil(micro: int) -> int:
    """Arrondi prudent (vers le haut) de micro-USD vers centimes."""
    return -(-int(micro) // 10_000)


def split_by_bp(total: int, shares_bp: dict[str, int], remainder_to: str) -> dict[str, int]:
    """Répartit ``total`` centimes selon des points de base (somme 10000).
    Arrondi vers le bas pour chaque part, le reliquat va à ``remainder_to``
    (la réserve : choix prudent). La somme est exactement ``total``."""
    if sum(shares_bp.values()) != 10000:
        raise ValidationError("Les parts doivent totaliser 10000 points de base")
    out = {k: (total * bp) // 10000 for k, bp in shares_bp.items()}
    out[remainder_to] += total - sum(out.values())
    return out
