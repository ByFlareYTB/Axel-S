"""Mémoire persistante (SQLite) : décisions, missions, résultats, stratégies,
projets, agents, clients, transactions, erreurs, apprentissages, objectifs.

Portée : mémoire privée d'un agent (``agent_id``) ou partagée (``agent_id`` NULL).
Un agent ne lit que sa mémoire privée + la mémoire partagée.
"""
from __future__ import annotations

import re

from ..db.connection import Database, new_id
from ..errors import ValidationError

KINDS = ("decision", "mission", "result", "strategy", "project", "agent", "client", "transaction", "error",
         "learning", "objective")


class MemoryStore:
    def __init__(self, db: Database):
        self.db = db

    def save(self, *, kind: str, content: str, created_by: str, agent_id: str | None = None,
             project_id: str | None = None, tags: list[str] | None = None, importance: int = 3,
             source_mission_id: str | None = None) -> str:
        if kind not in KINDS:
            raise ValidationError(f"Type de mémoire inconnu: {kind}")
        if not content or not content.strip():
            raise ValidationError("Mémoire vide")
        if not (1 <= int(importance) <= 5):
            raise ValidationError("Importance entre 1 et 5")
        mid = new_id("mem")
        with self.db.transaction() as conn:
            conn.execute(
                """INSERT INTO memories(id, agent_id, project_id, kind, content, tags, importance, source_mission_id,
                                        created_by, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (mid, agent_id, project_id, kind, content.strip()[:4000], ",".join(tags or []), int(importance),
                 source_mission_id, created_by, self.db.now()))
        return mid

    def search(self, agent_id: str | None, query: str = "", kind: str | None = None, limit: int = 10) -> list[dict]:
        words = [w for w in re.findall(r"\w{4,}", (query or "").lower())][:8]
        sql = "SELECT * FROM memories WHERE (agent_id IS NULL OR agent_id = ?)"
        params: list = [agent_id]
        if kind:
            sql += " AND kind = ?"
            params.append(kind)
        if words:
            sql += " AND (" + " OR ".join(["lower(content) LIKE ? OR lower(tags) LIKE ?"] * len(words)) + ")"
            for w in words:
                params += [f"%{w}%", f"%{w}%"]
        sql += " ORDER BY importance DESC, created_at DESC LIMIT ?"
        params.append(int(limit))
        return [dict(r) for r in self.db.all(sql, tuple(params))]

    def context_for(self, agent_id: str, instructions: str, limit: int = 8) -> str:
        """Contexte injecté au début de chaque mission : missions récentes + mémoires pertinentes."""
        recent = self.db.all(
            """SELECT title, status, summary, finished_at FROM missions WHERE agent_id=? AND status != 'running'
               ORDER BY created_at DESC LIMIT 5""", (agent_id,))
        relevant = self.search(agent_id, instructions, limit=limit)
        important = [dict(r) for r in self.db.all(
            """SELECT * FROM memories WHERE (agent_id IS NULL OR agent_id=?) AND importance >= 4
               ORDER BY created_at DESC LIMIT 5""", (agent_id,))]
        seen = set()
        lines = []
        if recent:
            lines.append("### Tes dernières missions")
            for r in recent:
                lines.append(f"- [{r['status']}] {r['title']}: {(r['summary'] or '')[:300]}")
        mems = []
        for m in important + relevant:
            if m["id"] not in seen:
                seen.add(m["id"])
                mems.append(m)
        if mems:
            lines.append("### Mémoire (privée et partagée)")
            for m in mems[:limit]:
                scope = "partagée" if m["agent_id"] is None else "privée"
                lines.append(f"- ({m['kind']}, {scope}, importance {m['importance']}) {m['content'][:400]}")
        return "\n".join(lines) if lines else "(aucune mémoire antérieure)"
