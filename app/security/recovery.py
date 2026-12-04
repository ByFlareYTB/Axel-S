"""Reprise après interruption (crash, coupure, arrêt brutal).

* Les transactions SQLite non validées sont annulées automatiquement par le
  moteur (journal WAL) : aucune écriture partielle n'est possible.
* Les missions/cycles restés « running » passent en « interrupted ».
* Les engagements IA restés « active » passent en « unreconciled » : ils
  continuent de bloquer le budget (prudence) jusqu'au rapprochement manuel.
"""
from __future__ import annotations

from ..actors import SYSTEM
from ..db.connection import Database
from ..finance.treasury import Treasury
from . import audit_log


def recover(db: Database, treasury: Treasury) -> dict:
    missions = [r["id"] for r in db.all("SELECT id FROM missions WHERE status='running'")]
    runs = [r["id"] for r in db.all("SELECT id FROM runs WHERE status='running'")]
    with db.transaction() as c:
        for mid in missions:
            c.execute("UPDATE missions SET status='interrupted', error='[interrupted] reprise après arrêt', "
                      "finished_at=? WHERE id=?", (db.now(), mid))
        for rid in runs:
            c.execute("UPDATE runs SET status='interrupted', finished_at=? WHERE id=?", (db.now(), rid))
    holds = treasury.recover_stale_holds(SYSTEM)
    if missions or runs or holds:
        audit_log.log_event(db, "system", "recovery", severity="warning",
                            details={"missions": missions, "runs": runs, "holds": holds})
    return {"missions_interrupted": missions, "runs_interrupted": runs, "holds_unreconciled": holds}
