"""Outils de test : réponses IA simulées et exécution d'outils comme le ferait un agent."""
from __future__ import annotations

import json

from app.actors import OWNER, Actor
from app.llm.mock import ScriptedLLM, make_response, text_block, tool_use_block
from app.tools.base import ToolCall


def submit(summary: str = "Mission accomplie avec succès", status: str = "success", **extra):
    return make_response([tool_use_block("submit_result", {"status": status, "summary": summary, **extra})])


def use(name: str, args: dict):
    return make_response([tool_use_block(name, args)])


def text(t: str):
    return make_response([text_block(t)])


def agent_id(ctx, role: str) -> str:
    return ctx.registry.by_role(role)["id"]


def actor(ctx, role: str) -> Actor:
    return Actor("agent", agent_id(ctx, role))


def call_tool(ctx, role: str, name: str, args, mission_id: str = "msn_test", depth: int = 0):
    """Exécute un outil exactement comme le runtime le fait pour un agent."""
    return ctx.tools.execute(ctx, ToolCall(agent_id(ctx, role), mission_id, depth), name, args)


def content(res):
    try:
        return json.loads(res.content)
    except ValueError:
        return res.content


def project(ctx, name: str = "Projet test", budget: int = 300, actor_=OWNER) -> str:
    return ctx.projects.create(actor_, name=name, activity="Activité de test numérique",
                               justification="Projet créé pour les besoins du test", budget_cents=budget)


def scripted(*items, by_role=None) -> ScriptedLLM:
    return ScriptedLLM(script=list(items), by_role=by_role)
