"""Orchestrateur : un « cycle » = une mission du CEO (qui délègue à la demande).

Les agents ne tournent jamais en permanence : un cycle est lancé explicitement
(CLI, tâche planifiée), borné en missions et en appels IA, puis s'arrête.
"""
from __future__ import annotations

import json

from .actors import OWNER, Actor
from .context import Context
from .db.connection import dumps, new_id
from .errors import EmergencyStop
from .security import audit_log, backup, kill_switch, recovery
from .tools.core import holding_state


def run_cycle(ctx: Context, objective: str, *, requested_by: Actor = OWNER, make_backup: bool = True) -> dict:
    kill_switch.assert_running(ctx.db)
    rec = recovery.recover(ctx.db, ctx.treasury)
    if make_backup:
        backup.backup(ctx.db, label="pre-cycle")
    run_id = new_id("run")
    ctx.reset_run(run_id)
    with ctx.db.transaction() as c:
        c.execute("INSERT INTO runs(id, objective, llm_mode, status, started_at) VALUES (?,?,?,'running',?)",
                  (run_id, objective[:2000], getattr(ctx.llm, "name", "none"), ctx.db.now()))
    audit_log.log_event(ctx.db, str(requested_by), "run_started", subject_type="run", subject_id=run_id,
                        details={"objective": objective[:300], "recovery": rec})
    ceo = ctx.registry.by_role("ceo")
    state = holding_state(ctx)
    instructions = (f"Objectif du cycle fixé par le propriétaire : {objective}\n\n"
                    f"État actuel de la holding (JSON) :\n{json.dumps(state, ensure_ascii=False, default=str)[:12000]}")
    status, summary = "failed", None
    try:
        res = ctx.runtime.run_mission(ceo["id"], instructions, requested_by=requested_by, title="Cycle de direction")
        status = {"completed": "completed", "interrupted": "stopped"}.get(res["status"], "failed")
        summary = (res.get("result") or {}).get("summary") or res.get("error")
    except EmergencyStop:
        status, res = "stopped", {"status": "interrupted"}
    with ctx.db.transaction() as c:
        c.execute("UPDATE runs SET status=?, summary=?, finished_at=? WHERE id=?",
                  (status, (summary or "")[:4000], ctx.db.now(), run_id))
    audit_log.log_event(ctx.db, "system", "run_finished", subject_type="run", subject_id=run_id,
                        severity="info" if status == "completed" else "warning",
                        details={"status": status, "missions": ctx.run.missions, "api_calls": ctx.run.api_calls})
    return {"run_id": run_id, "status": status, "summary": summary, "ceo_mission": res,
            "missions": ctx.run.missions, "api_calls": ctx.run.api_calls}
