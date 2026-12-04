"""Cadre des outils : interface, permissions, validation des entrées, exécution
sûre et traçée.

Chaque appel d'outil :
1. vérifie l'arrêt d'urgence ;
2. vérifie que l'outil existe ;
3. relit la permission de l'agent EN BASE (jamais depuis le prompt) ;
4. valide l'entrée contre le schéma JSON (``jsonschema``) ;
5. exécute le gestionnaire ; toute erreur est capturée et renvoyée au modèle
   comme résultat d'erreur (elle ne casse pas la mission ni les autres) ;
6. enregistre l'appel (``tool_calls``) — statut ok / error / denied.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Callable

import jsonschema

from ..actors import Actor
from ..db.connection import dumps, new_id
from ..errors import EmergencyStop, PermissionDenied, PolicyViolation
from ..security import audit_log, kill_switch

if TYPE_CHECKING:
    from ..context import Context

MAX_OUTPUT_CHARS = 16000


@dataclass
class ToolCall:
    agent_id: str
    mission_id: str
    depth: int
    project_id: str | None = None

    @property
    def actor(self) -> Actor:
        return Actor("agent", self.agent_id)


@dataclass
class Tool:
    name: str
    description: str
    input_schema: dict
    permission: str | None
    handler: Callable[["Context", ToolCall, dict], Any]
    sensitive: bool = False

    def api_definition(self) -> dict:
        return {"name": self.name, "description": self.description, "input_schema": self.input_schema}


def schema(properties: dict, required: list[str] | None = None) -> dict:
    return {"type": "object", "properties": properties, "required": required or [], "additionalProperties": False}


@dataclass
class ToolResult:
    ok: bool
    content: str
    status: str  # ok | error | denied


class ToolRegistry:
    def __init__(self):
        self._tools: dict[str, Tool] = {}

    def register(self, tool: Tool) -> None:
        if tool.name in self._tools:
            raise ValueError(f"Outil déjà enregistré: {tool.name}")
        jsonschema.Draft202012Validator.check_schema(tool.input_schema)
        self._tools[tool.name] = tool

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)

    def names(self) -> list[str]:
        return sorted(self._tools)

    def all(self) -> list[Tool]:
        return [self._tools[n] for n in self.names()]

    def tools_for(self, permissions: set[str]) -> list[Tool]:
        return [t for t in self.all() if t.permission is None or t.permission in permissions]

    def execute(self, ctx: "Context", call: ToolCall, name: str, args: Any) -> ToolResult:
        status, output, error = "ok", None, None
        try:
            kill_switch.assert_running(ctx.db)
            tool = self.get(name)
            if tool is None:
                raise PermissionDenied(f"Outil inconnu ou non autorisé: {name}")
            agent = ctx.db.one("SELECT status FROM agents WHERE id=?", (call.agent_id,))
            if agent is None or agent["status"] != "active":
                raise PermissionDenied(f"Agent {'inconnu' if agent is None else agent['status']} : "
                                       "aucun outil exécutable")
            if tool.permission and not ctx.registry.has_permission(call.agent_id, tool.permission):
                raise PermissionDenied(f"Permission '{tool.permission}' requise pour {name}")
            if not isinstance(args, dict):
                raise PolicyViolation("invalid_tool_input", "Entrée d'outil mal formée (objet JSON attendu)")
            try:
                jsonschema.validate(args, tool.input_schema)
            except jsonschema.ValidationError as e:
                raise PolicyViolation("invalid_tool_input", f"Entrée invalide pour {name}: {e.message}")
            output = tool.handler(ctx, call, args)
        except (PermissionDenied, EmergencyStop) as e:
            status, error = "denied", e.message
            audit_log.log_event(ctx.db, f"agent:{call.agent_id}", "operation_refused", severity="alert",
                                subject_type="tool", subject_id=name,
                                details={"operation": f"tool:{name}", "code": e.code, "message": e.message,
                                         "mission_id": call.mission_id})
        except PolicyViolation as e:
            status, error = "error", f"Refusé par le contrôle [{e.code}]: {e.message}"
        except Exception as e:  # erreur interne d'outil : isolée
            status, error = "error", f"Erreur interne de l'outil ({type(e).__name__}): {e}"
            audit_log.log_event(ctx.db, "system", "tool_error", severity="warning", subject_type="tool",
                                subject_id=name, details={"error": str(e)[:500], "mission_id": call.mission_id})
        text = error if error else (output if isinstance(output, str) else dumps(output))
        if len(text) > MAX_OUTPUT_CHARS:
            text = text[:MAX_OUTPUT_CHARS] + "\n[sortie tronquée]"
        try:
            with ctx.db.transaction() as conn:
                conn.execute(
                    """INSERT INTO tool_calls(id, mission_id, agent_id, tool_name, input_json, output_json, status,
                                              error, created_at) VALUES (?,?,?,?,?,?,?,?,?)""",
                    (new_id("tc"), call.mission_id, call.agent_id, str(name)[:100],
                     dumps(args)[:8000] if not isinstance(args, str) else args[:8000],
                     None if error else text[:8000], status, error, ctx.db.now()))
        except Exception:
            pass
        return ToolResult(ok=status == "ok", content=text, status=status)
