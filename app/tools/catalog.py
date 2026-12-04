"""Catalogue complet des outils d'agents."""
from __future__ import annotations

from .base import ToolRegistry
from .business import business_tools
from .core import core_tools

# Aucune de ces capacités n'existe sous forme d'outil : c'est vérifié par l'audit de sécurité.
FORBIDDEN_TOOL_NAMES = {
    "set_limit", "update_limits", "modify_limits", "set_daily_limit", "approve", "decide_approval",
    "record_revenue", "inject_capital", "top_up", "withdraw_reserve", "release_kill_switch",
    "grant_own_permission", "set_own_budget", "execute_payment", "send_email", "publish_offer",
}


def build_registry() -> ToolRegistry:
    reg = ToolRegistry()
    for t in core_tools() + business_tools():
        reg.register(t)
    return reg
