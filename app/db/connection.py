"""Accès SQLite : connexions par thread, transactions atomiques (BEGIN IMMEDIATE),
points de sauvegarde imbriqués, séparation stricte des environnements.

Choix techniques :
* ``journal_mode=WAL`` + ``synchronous=FULL`` : durabilité après coupure.
* ``BEGIN IMMEDIATE`` : le verrou d'écriture est pris AVANT les contrôles
  budgétaires, ce qui sérialise les dépenses concurrentes (pas de course
  "lecture du solde / écriture").
* ``foreign_keys=ON`` avec contraintes différées sur les lignes d'écriture.
"""
from __future__ import annotations

import json
import secrets
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from ..clock import Clock, SystemClock
from ..config import ENVIRONMENTS
from ..errors import EnvironmentMismatch

SCHEMA_PATH = Path(__file__).with_name("schema.sql")
SCHEMA_VERSION = "1"


def new_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(8)}"


def dumps(obj: Any) -> str:
    """JSON canonique (clés triées) — utilisé pour les empreintes."""
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)


class Database:
    def __init__(self, path: str | Path, environment: str, clock: Clock | None = None):
        if environment not in ENVIRONMENTS:
            raise EnvironmentMismatch(f"Environnement inconnu: {environment}")
        self.path = Path(path)
        self.environment = environment
        self.clock = clock or SystemClock()
        self._local = threading.local()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    # ------------------------------------------------------------ connexions
    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.path), timeout=30, isolation_level=None, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=FULL")
        conn.execute("PRAGMA busy_timeout=30000")
        return conn

    @property
    def conn(self) -> sqlite3.Connection:
        c = getattr(self._local, "conn", None)
        if c is None:
            c = self._connect()
            self._local.conn = c
        return c

    def close(self) -> None:
        c = getattr(self._local, "conn", None)
        if c is not None:
            c.close()
            self._local.conn = None

    def _init_schema(self) -> None:
        conn = self.conn
        conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
        row = conn.execute("SELECT value FROM meta WHERE key='environment'").fetchone()
        if row is None:
            with self.transaction():
                conn.execute("INSERT INTO meta(key, value) VALUES ('environment', ?)", (self.environment,))
                conn.execute("INSERT INTO meta(key, value) VALUES ('schema_version', ?)", (SCHEMA_VERSION,))
                conn.execute("INSERT INTO meta(key, value) VALUES ('created_at', ?)", (self.clock.now_iso(),))
        elif row["value"] != self.environment:
            raise EnvironmentMismatch(
                f"La base {self.path} appartient à l'environnement '{row['value']}', "
                f"pas à '{self.environment}'. Les transactions de test ne doivent jamais être mélangées."
            )

    # ---------------------------------------------------------- transactions
    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """Transaction atomique. Imbriquable (SAVEPOINT)."""
        conn = self.conn
        if conn.in_transaction:
            name = f"sp_{secrets.token_hex(4)}"
            conn.execute(f"SAVEPOINT {name}")
            try:
                yield conn
            except BaseException:
                conn.execute(f"ROLLBACK TO {name}")
                conn.execute(f"RELEASE {name}")
                raise
            else:
                conn.execute(f"RELEASE {name}")
        else:
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
            except BaseException:
                conn.execute("ROLLBACK")
                raise
            else:
                conn.execute("COMMIT")

    # ------------------------------------------------------------- helpers
    def one(self, sql: str, params: tuple | dict = ()) -> sqlite3.Row | None:
        return self.conn.execute(sql, params).fetchone()

    def all(self, sql: str, params: tuple | dict = ()) -> list[sqlite3.Row]:
        return self.conn.execute(sql, params).fetchall()

    def scalar(self, sql: str, params: tuple | dict = (), default: Any = None) -> Any:
        row = self.conn.execute(sql, params).fetchone()
        if row is None or row[0] is None:
            return default
        return row[0]

    def meta(self, key: str) -> str | None:
        row = self.one("SELECT value FROM meta WHERE key=?", (key,))
        return row["value"] if row else None

    def set_meta(self, key: str, value: str) -> None:
        with self.transaction() as c:
            c.execute(
                "INSERT INTO meta(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, value),
            )

    def now(self) -> str:
        return self.clock.now_iso()

    def today(self) -> str:
        return self.clock.today()
