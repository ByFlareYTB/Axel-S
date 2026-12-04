"""Grand livre en partie double.

* Une écriture (``journal_entries``) + au moins deux lignes (``ledger_lines``)
  dont la somme est nulle (débit > 0, crédit < 0).
* Écritures immuables (triggers SQL) ; correction = écriture d'extourne.
* Clé d'idempotence unique : une même opération ne peut être enregistrée deux fois.
* Chaîne d'empreintes SHA-256 sur les écritures (inviolabilité vérifiable).
"""
from __future__ import annotations

import hashlib
import sqlite3
from dataclasses import dataclass
from typing import Iterable

from ..actors import Actor
from ..db.connection import Database, dumps, new_id
from ..errors import DuplicateTransaction, PolicyViolation, ValidationError
from .money import require_cents

GENESIS_HASH = "0" * 64

# ------------------------------------------------------------ plan comptable
CASH_UNALLOCATED = "asset:cash:unallocated"
ENV_AI = "asset:cash:envelope:ai"
ENV_TOOLS = "asset:cash:envelope:tools"
ENV_EXPERIMENTS = "asset:cash:envelope:experiments"
RESERVE_PROTECTED = "asset:cash:reserve:protected"
RESERVE_PROFIT = "asset:cash:reserve:profit"
FUND_GROWTH = "asset:cash:fund:growth"
FUND_NEW_VENTURES = "asset:cash:fund:new_ventures"
FUND_AGENTS = "asset:cash:fund:agents"
EQUITY_CAPITAL = "equity:capital"
REVENUE_SALES = "revenue:sales"

EXPENSE_CATEGORIES = ("api", "tools", "infrastructure", "marketing", "fees", "refunds", "other")

BASE_ACCOUNTS: list[tuple[str, str, str, int]] = [
    # code, nom, type, protégé
    (CASH_UNALLOCATED, "Trésorerie non allouée", "asset", 0),
    (ENV_AI, "Enveloppe IA et API", "asset", 0),
    (ENV_TOOLS, "Enveloppe outils et infrastructure", "asset", 0),
    (ENV_EXPERIMENTS, "Enveloppe expériences commerciales", "asset", 0),
    (RESERVE_PROTECTED, "Réserve initiale protégée", "asset", 1),
    (RESERVE_PROFIT, "Réserve constituée sur bénéfices (protégée)", "asset", 1),
    (FUND_GROWTH, "Fonds développement des entreprises rentables", "asset", 0),
    (FUND_NEW_VENTURES, "Fonds création de nouvelles entreprises", "asset", 0),
    (FUND_AGENTS, "Fonds recrutement et fonctionnement des agents", "asset", 0),
    (EQUITY_CAPITAL, "Capital social", "equity", 0),
    (REVENUE_SALES, "Ventes encaissées", "revenue", 0),
] + [(f"expense:{c}", f"Charges — {c}", "expense", 0) for c in EXPENSE_CATEGORIES]

SPEND_KINDS = ("expense", "api_usage", "fee", "refund")
INTERNAL_KINDS = ("allocation", "investment", "profit_allocation", "transfer")


def project_cash_account(project_id: str) -> str:
    return f"asset:cash:project:{project_id}"


def expense_account(category: str) -> str:
    if category not in EXPENSE_CATEGORIES:
        raise ValidationError(f"Catégorie de dépense inconnue: {category}. Autorisées: {EXPENSE_CATEGORIES}")
    return f"expense:{category}"


@dataclass(frozen=True)
class Line:
    account: str
    amount_cents: int  # > 0 débit, < 0 crédit


def ensure_base_accounts(db: Database) -> None:
    with db.transaction() as conn:
        for code, name, typ, protected in BASE_ACCOUNTS:
            conn.execute(
                "INSERT OR IGNORE INTO accounts(code, name, type, protected, created_at) VALUES (?,?,?,?,?)",
                (code, name, typ, protected, db.now()),
            )


def ensure_project_account(db: Database, project_id: str, project_name: str) -> str:
    code = project_cash_account(project_id)
    with db.transaction() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO accounts(code, name, type, project_id, created_at) VALUES (?,?,?,?,?)",
            (code, f"Trésorerie projet {project_name}", "asset", project_id, db.now()),
        )
    return code


def _entry_hash(prev_hash: str, header: dict, lines: list[Line]) -> str:
    payload = {
        "header": {k: header[k] for k in sorted(header) if k not in ("hash", "prev_hash")},
        "lines": sorted([[l.account, l.amount_cents] for l in lines]),
    }
    return hashlib.sha256((prev_hash + dumps(payload)).encode("utf-8")).hexdigest()


def post_entry(
    db: Database,
    *,
    kind: str,
    category: str,
    description: str,
    lines: Iterable[Line],
    actor: Actor | str,
    idempotency_key: str,
    project_id: str | None = None,
    agent_id: str | None = None,
    mission_id: str | None = None,
    status: str | None = None,
    external_ref: str | None = None,
    reverses_entry_id: str | None = None,
    approval_id: str | None = None,
    currency: str = "USD",
) -> str:
    """Enregistre une écriture équilibrée de façon atomique. Retourne son id."""
    lines = [l for l in lines]
    if len(lines) < 2:
        raise ValidationError("Une écriture comporte au moins deux lignes")
    for l in lines:
        require_cents(l.amount_cents, positive=False, field=f"ligne {l.account}")
        if l.amount_cents == 0:
            raise ValidationError("Ligne nulle interdite")
    if sum(l.amount_cents for l in lines) != 0:
        raise ValidationError("Écriture déséquilibrée (somme des débits != somme des crédits)")
    if not description or not description.strip():
        raise ValidationError("Description obligatoire")
    if not idempotency_key:
        raise ValidationError("Clé d'idempotence obligatoire")
    amount = sum(l.amount_cents for l in lines if l.amount_cents > 0)
    origin = actor if isinstance(actor, str) else actor.ledger_origin
    if status is None:
        status = "posted" if db.environment == "live" else "simulated"

    with db.transaction() as conn:
        existing = conn.execute(
            "SELECT id FROM journal_entries WHERE idempotency_key=?", (idempotency_key,)
        ).fetchone()
        if existing:
            raise DuplicateTransaction(
                f"Opération déjà enregistrée (clé {idempotency_key})", existing_entry_id=existing["id"]
            )
        for l in lines:
            if conn.execute("SELECT 1 FROM accounts WHERE code=?", (l.account,)).fetchone() is None:
                raise ValidationError(f"Compte inconnu: {l.account}")
        last = conn.execute("SELECT seq, hash FROM journal_entries ORDER BY seq DESC LIMIT 1").fetchone()
        seq = (last["seq"] + 1) if last else 1
        prev_hash = last["hash"] if last else GENESIS_HASH
        header = {
            "id": new_id("je"),
            "seq": seq,
            "created_at": db.now(),
            "effective_date": db.today(),
            "kind": kind,
            "category": category,
            "description": description.strip()[:1000],
            "amount_cents": amount,
            "currency": currency,
            "project_id": project_id,
            "agent_id": agent_id,
            "mission_id": mission_id,
            "origin": origin,
            "status": status,
            "external_ref": external_ref,
            "idempotency_key": idempotency_key,
            "reverses_entry_id": reverses_entry_id,
            "approval_id": approval_id,
            "environment": db.environment,
        }
        header["prev_hash"] = prev_hash
        header["hash"] = _entry_hash(prev_hash, header, lines)
        try:
            for l in lines:
                conn.execute(
                    "INSERT INTO ledger_lines(entry_id, account_code, amount_cents) VALUES (?,?,?)",
                    (header["id"], l.account, l.amount_cents),
                )
            cols = ",".join(header)
            conn.execute(
                f"INSERT INTO journal_entries({cols}) VALUES ({','.join(':' + k for k in header)})", header
            )
        except sqlite3.IntegrityError as e:
            raise _translate_integrity(e) from e
    return header["id"]


def _translate_integrity(e: sqlite3.IntegrityError) -> PolicyViolation:
    msg = str(e)
    known = {
        "negative_balance_forbidden": "Solde négatif interdit (aucune dette)",
        "protected_reserve": "La réserve protégée ne peut être débloquée que par le propriétaire",
        "capital_change_requires_owner": "Seul le propriétaire peut modifier le capital (aucune recharge automatique)",
        "revenue_requires_owner_or_simulation": "Un revenu ne peut être enregistré que par le propriétaire (ou la simulation)",
        "internal_transfer_cannot_touch_pnl": "Un transfert interne ne peut pas être comptabilisé en revenu ou charge",
        "simulation_forbidden_in_live": "Transaction simulée interdite dans la base réelle",
        "environment_mismatch": "Environnement de la transaction incorrect",
        "unbalanced_entry": "Écriture déséquilibrée",
        "genesis_already_done": "Initialisation du capital déjà effectuée",
        "revenue_entry_must_credit_revenue": "Une écriture de revenu doit créditer un compte de revenu",
    }
    for code, text in known.items():
        if code in msg:
            return PolicyViolation(code, text)
    if "UNIQUE constraint failed: journal_entries.idempotency_key" in msg:
        return DuplicateTransaction("Opération déjà enregistrée")
    return PolicyViolation("integrity_error", msg)


# ------------------------------------------------------------------ lectures
def balance(db: Database, account: str) -> int:
    """Solde brut (débit positif). Pour un actif : montant détenu."""
    return int(db.scalar("SELECT SUM(amount_cents) FROM ledger_lines WHERE account_code=?", (account,), 0))


def holds_total(db: Database, account: str) -> int:
    return int(
        db.scalar(
            "SELECT SUM(amount_cents) FROM budget_holds WHERE account_code=? AND status IN ('active','unreconciled')",
            (account,),
            0,
        )
    )


def available(db: Database, account: str) -> int:
    return balance(db, account) - holds_total(db, account)


def account_exists(db: Database, account: str) -> bool:
    return db.one("SELECT 1 FROM accounts WHERE code=?", (account,)) is not None


def account_row(db: Database, account: str):
    return db.one("SELECT * FROM accounts WHERE code=?", (account,))


def all_balances(db: Database) -> dict[str, int]:
    rows = db.all(
        """SELECT a.code, COALESCE(SUM(l.amount_cents),0) AS bal
           FROM accounts a LEFT JOIN ledger_lines l ON l.account_code = a.code
           GROUP BY a.code ORDER BY a.code"""
    )
    return {r["code"]: int(r["bal"]) for r in rows}


def entry_lines(db: Database, entry_id: str) -> list[Line]:
    return [
        Line(r["account_code"], r["amount_cents"])
        for r in db.all("SELECT account_code, amount_cents FROM ledger_lines WHERE entry_id=? ORDER BY id", (entry_id,))
    ]


def reverse_entry(db: Database, entry_id: str, actor: Actor, reason: str) -> str:
    """Correction par écriture compensatrice (jamais par modification)."""
    original = db.one("SELECT * FROM journal_entries WHERE id=?", (entry_id,))
    if original is None:
        raise ValidationError(f"Écriture inconnue: {entry_id}")
    if original["kind"] == "reversal":
        raise PolicyViolation("reversal_of_reversal", "On n'extourne pas une extourne : passer une nouvelle écriture")
    lines = [Line(l.account, -l.amount_cents) for l in entry_lines(db, entry_id)]
    return post_entry(
        db,
        kind="reversal",
        category=original["category"],
        description=f"Extourne de {entry_id}: {reason}",
        lines=lines,
        actor=actor,
        idempotency_key=f"reversal:{entry_id}",
        project_id=original["project_id"],
        agent_id=original["agent_id"],
        reverses_entry_id=entry_id,
    )


def verify_journal_chain(db: Database) -> tuple[bool, list[str]]:
    problems: list[str] = []
    prev = GENESIS_HASH
    for row in db.all("SELECT * FROM journal_entries ORDER BY seq"):
        header = {k: row[k] for k in row.keys() if k not in ("hash", "prev_hash")}
        lines = entry_lines(db, row["id"])
        if row["prev_hash"] != prev:
            problems.append(f"écriture seq {row['seq']}: chaînage rompu")
        if _entry_hash(row["prev_hash"], header, lines) != row["hash"]:
            problems.append(f"écriture seq {row['seq']}: empreinte invalide")
        prev = row["hash"]
    return (not problems, problems)
