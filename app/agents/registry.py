"""Registre des agents : identité, mission, prompt, statut, permissions, budget IA.

Les permissions sont lues EN BASE à chaque appel d'outil (jamais depuis le
prompt). Un agent ne peut ni s'auto-attribuer de permission, ni augmenter son
plafond, ni modifier son propre enregistrement (contrôles code + triggers SQL).
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from ..actors import Actor
from ..config import Limits
from ..db.connection import Database, dumps, new_id
from ..decisions import record as record_decision
from ..errors import PermissionDenied, PolicyViolation, ValidationError
from ..finance.guard import Guard
from ..security import approvals, audit_log
from ..security.refusals import guarded

PROMPTS_DIR = Path(__file__).with_name("prompts")

PERMISSIONS = {
    "state.read": "Lire l'état synthétique de la holding",
    "finance.read": "Lire soldes, journal et budgets",
    "finance.request_expense": "Demander une dépense (contrôlée par le code)",
    "finance.audit": "Lancer les contrôles de cohérence comptable",
    "projects.read": "Lire les projets et leurs performances",
    "projects.manage": "Créer / suspendre / fermer un projet, ajuster un budget",
    "agents.read": "Lire la liste des agents",
    "agents.delegate": "Déléguer une mission à un autre agent",
    "agents.manage": "Suspendre / réactiver / arrêter un agent, réduire un budget",
    "agents.recruit": "Proposer et exécuter un recrutement d'agent",
    "reinvest.read": "Lire bénéfices distribuables et investissements",
    "reinvest.propose": "Proposer un investissement ou une politique",
    "reinvest.execute": "Exécuter un investissement / répartir les bénéfices (dans les plafonds)",
    "decisions.write": "Enregistrer une décision justifiée",
    "memory.read": "Lire la mémoire persistante",
    "memory.write": "Écrire dans la mémoire persistante",
    "web.search": "Recherche Internet (outil serveur Anthropic)",
    "web.fetch": "Télécharger une page web publique (validée, non fiable)",
    "research.write": "Enregistrer opportunités et concurrents",
    "offers.write": "Créer des offres (brouillons)",
    "proposals.write": "Rédiger des propositions commerciales",
    "workspace.read": "Lire l'espace de travail logiciel",
    "workspace.write": "Écrire dans l'espace de travail logiciel",
    "sales.read": "Lire prospects, factures et ventes",
    "sales.manage": "Gérer prospects (RGPD), brouillons de messages et factures",
    "marketing.write": "Rédiger des contenus marketing",
    "approvals.request": "Demander une autorisation humaine",
}

# Permissions qui n'existent que pour le propriétaire : aucun agent ne peut les recevoir.
FORBIDDEN_PERMISSIONS = {"limits.write", "approvals.decide", "revenue.record", "capital.inject",
                         "reserve.withdraw", "owner", "kill_switch.release"}

# Ce que le CEO peut accorder à une recrue (jamais la gouvernance).
NON_GRANTABLE_BY_AGENTS = {"agents.delegate", "agents.manage", "agents.recruit", "reinvest.execute",
                           "projects.manage"}

BASE = ["memory.read", "memory.write", "state.read"]
ROLE_TEMPLATES = {
    "ceo": {
        "name": "CEO", "title": "Directeur général IA",
        "mission": "Diriger la holding, déléguer, décider des projets, des budgets, des investissements et des recrutements.",
        "permissions": BASE + ["finance.read", "projects.read", "projects.manage", "agents.read", "agents.delegate",
                               "agents.manage", "agents.recruit", "reinvest.read", "reinvest.propose",
                               "reinvest.execute", "decisions.write", "approvals.request", "sales.read"],
        "objectives": ["Atteindre un premier revenu encaissé", "Garder une trésorerie positive",
                       "Coût API par décision maîtrisé"],
    },
    "market_analyst": {
        "name": "Market Analyst", "title": "Analyste de marché",
        "mission": "Rechercher et analyser des opportunités de marché numériques à faible coût de lancement.",
        "permissions": BASE + ["web.search", "web.fetch", "research.write", "projects.read"],
        "objectives": ["Opportunités sourcées avec score", "Analyse concurrentielle"],
    },
    "business_developer": {
        "name": "Business Developer", "title": "Développeur commercial",
        "mission": "Construire les offres commerciales et propositions à partir des opportunités validées.",
        "permissions": BASE + ["offers.write", "proposals.write", "projects.read", "approvals.request"],
        "objectives": ["Offres prêtes à publier", "Propositions commerciales"],
    },
    "software_engineer": {
        "name": "Software Engineer", "title": "Ingénieur logiciel",
        "mission": "Programmer les produits numériques, sites et outils de la holding.",
        "permissions": BASE + ["workspace.read", "workspace.write", "projects.read"],
        "objectives": ["Produits livrés dans l'espace de travail", "Documentation de lancement"],
    },
    "marketing_manager": {
        "name": "Marketing Manager", "title": "Responsable marketing",
        "mission": "Développer l'acquisition de clients au moindre coût.",
        "permissions": BASE + ["marketing.write", "finance.request_expense", "projects.read", "approvals.request"],
        "objectives": ["Plan d'acquisition mesurable", "Coût d'acquisition faible"],
    },
    "sales_manager": {
        "name": "Sales Manager", "title": "Responsable des ventes",
        "mission": "Gérer prospects, propositions, factures et suivi des ventes dans le respect du RGPD.",
        "permissions": BASE + ["sales.read", "sales.manage", "projects.read", "approvals.request"],
        "objectives": ["Pipeline commercial qualifié", "Factures émises et suivies"],
    },
    "financial_controller": {
        "name": "Financial Controller", "title": "Contrôleur financier",
        "mission": "Contrôler les comptes, les budgets et la cohérence de la trésorerie.",
        "permissions": BASE + ["finance.read", "finance.audit", "reinvest.read", "projects.read", "sales.read"],
        "objectives": ["Zéro incohérence comptable", "Alertes budgétaires précoces"],
    },
    "strategy_analyst": {
        "name": "Strategy Analyst", "title": "Analyste stratégique",
        "mission": "Évaluer la performance du portefeuille et recommander les arbitrages.",
        "permissions": BASE + ["finance.read", "projects.read", "reinvest.read", "sales.read"],
        "objectives": ["Recommandations chiffrées par projet", "Suivi du ROI"],
    },
}
DEFAULT_ROLES = list(ROLE_TEMPLATES)


def prompt_file_for(role: str) -> str:
    f = PROMPTS_DIR / f"{role}.md"
    return f.name if f.exists() else "generic.md"


def compose_prompt(prompt_file: str, custom_prompt: str | None) -> str:
    common = (PROMPTS_DIR / "_common.md").read_text(encoding="utf-8")
    role = (PROMPTS_DIR / prompt_file).read_text(encoding="utf-8")
    parts = [common, role]
    if custom_prompt:
        parts.append("## Consignes spécifiques de recrutement\n" + custom_prompt)
    return "\n\n".join(parts)


def prompt_sha256(prompt_file: str, custom_prompt: str | None) -> str:
    return hashlib.sha256(compose_prompt(prompt_file, custom_prompt).encode("utf-8")).hexdigest()


def validate_recruitment_spec(spec: dict) -> None:
    """Un recrutement exige : mission, besoin, coût API estimé, permissions, objectifs,
    gain potentiel, comparaison avec une exécution directe par le CEO."""
    required_text = ("role", "name", "mission", "need", "expected_gain", "comparison_vs_ceo")
    for k in required_text:
        if not str(spec.get(k, "")).strip() or len(str(spec.get(k)).strip()) < 3:
            raise ValidationError(f"Recrutement: champ '{k}' obligatoire")
    if not isinstance(spec.get("estimated_api_cost_cents"), int) or spec["estimated_api_cost_cents"] < 0:
        raise ValidationError("Recrutement: estimated_api_cost_cents (entier) obligatoire")
    perms = spec.get("permissions")
    if not isinstance(perms, list) or not perms:
        raise ValidationError("Recrutement: liste de permissions obligatoire")
    objectives = spec.get("objectives")
    if not isinstance(objectives, list) or not objectives:
        raise ValidationError("Recrutement: objectifs obligatoires")
    unknown = [p for p in perms if p not in PERMISSIONS]
    if unknown:
        raise ValidationError(f"Permissions inconnues: {unknown}")
    forbidden = [p for p in perms if p in FORBIDDEN_PERMISSIONS or p in NON_GRANTABLE_BY_AGENTS]
    if forbidden:
        raise PolicyViolation("permission_denied", f"Permissions non attribuables à une recrue: {forbidden}")


class AgentRegistry:
    def __init__(self, db: Database, limits: Limits):
        self.db = db
        self.limits = limits
        self.guard = Guard(db, limits)

    # ------------------------------------------------------------ lecture
    def get(self, agent_id: str):
        row = self.db.one("SELECT * FROM agents WHERE id=?", (agent_id,))
        if row is None:
            raise ValidationError(f"Agent inconnu: {agent_id}")
        return row

    def by_role(self, role: str):
        return self.db.one("SELECT * FROM agents WHERE role=? AND status != 'terminated' ORDER BY created_at LIMIT 1",
                           (role,))

    def by_name(self, name: str):
        return self.db.one("SELECT * FROM agents WHERE name=?", (name,))

    def list(self):
        return self.db.all("SELECT * FROM agents ORDER BY created_at")

    def permissions(self, agent_id: str) -> set[str]:
        return {r["permission"] for r in self.db.all("SELECT permission FROM agent_permissions WHERE agent_id=?",
                                                     (agent_id,))}

    def has_permission(self, agent_id: str, permission: str) -> bool:
        return self.db.one("SELECT 1 FROM agent_permissions WHERE agent_id=? AND permission=?",
                           (agent_id, permission)) is not None

    def system_prompt(self, agent_id: str) -> str:
        a = self.get(agent_id)
        text = compose_prompt(a["prompt_file"], a["custom_prompt"])
        actual = hashlib.sha256(text.encode("utf-8")).hexdigest()
        if actual != a["prompt_sha256"]:
            audit_log.log_event(self.db, "system", "prompt_changed", severity="warning", subject_type="agent",
                                subject_id=agent_id, details={"expected": a["prompt_sha256"], "actual": actual})
        header = (f"\n\n## Ton identité\n- Identifiant: {a['id']}\n- Nom: {a['name']}\n- Rôle: {a['role']}\n"
                  f"- Mission permanente: {a['mission']}\n- Objectifs: {', '.join(json.loads(a['objectives']))}\n")
        return text + header

    # ------------------------------------------------------------ création
    def seed_defaults(self, actor: Actor) -> list[str]:
        """Crée le CEO et les 7 agents spécialisés si absents."""
        created = []
        for role in DEFAULT_ROLES:
            if self.by_role(role) is not None:
                continue
            t = ROLE_TEMPLATES[role]
            budget = self.limits.ceo_budget_cents if role == "ceo" else self.limits.agent_default_budget_cents
            created.append(self.create_agent(actor, role=role, name=t["name"], title=t["title"], mission=t["mission"],
                                             permissions=t["permissions"], budget_cap_cents=budget,
                                             objectives=t["objectives"]))
        return created

    def create_agent(self, actor: Actor, *, role: str, name: str, title: str, mission: str, permissions: list[str],
                     budget_cap_cents: int, objectives: list[str], custom_prompt: str | None = None,
                     funded: bool = False, model: str | None = None) -> str:
        with guarded(self.db, actor, "create_agent", name=name, budget_cap_cents=budget_cap_cents):
            if actor.is_agent:
                if not self.has_permission(actor.id, "agents.recruit"):
                    raise PermissionDenied("Permission agents.recruit requise")
                own = self.permissions(actor.id)
                for p in permissions:
                    if p in NON_GRANTABLE_BY_AGENTS or p in FORBIDDEN_PERMISSIONS:
                        raise PermissionDenied(f"Un agent ne peut pas attribuer la permission {p}")
                    if p not in own and p not in ("web.search", "web.fetch", "research.write", "offers.write",
                                                  "proposals.write", "workspace.read", "workspace.write",
                                                  "sales.manage", "marketing.write", "finance.request_expense",
                                                  "finance.audit"):
                        raise PermissionDenied(f"Permission {p} non attribuable par cet agent")
            unknown = [p for p in permissions if p not in PERMISSIONS]
            if unknown:
                raise ValidationError(f"Permissions inconnues: {unknown}")
            if any(p in FORBIDDEN_PERMISSIONS for p in permissions):
                raise PermissionDenied("Permission réservée au propriétaire")
            if not isinstance(budget_cap_cents, int) or budget_cap_cents < 0:
                raise ValidationError("Budget IA invalide")
            if not mission or len(mission.strip()) < 10:
                raise ValidationError("Mission de l'agent obligatoire")
            if self.by_name(name):
                raise ValidationError(f"Un agent nommé {name!r} existe déjà")
            spare = self.guard.ai_envelope_spare_cents()
            if budget_cap_cents > spare:
                raise PolicyViolation(
                    "insufficient_agent_budget",
                    f"Budget insuffisant pour recruter : {budget_cap_cents} demandés, {spare} disponibles "
                    "dans l'enveloppe IA non engagée",
                    available_cents=spare)
            pf = prompt_file_for(role)
            aid = new_id("agt")
            now = self.db.now()
            with self.db.transaction() as conn:
                if actor.is_agent:
                    self.guard.assert_can_operate(actor)
                conn.execute(
                    """INSERT INTO agents(id, name, role, title, mission, prompt_file, prompt_sha256, custom_prompt,
                           status, model, budget_cap_cents, objectives, created_by, parent_agent_id, updated_by,
                           created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,'active',?,?,?,?,?,?,?,?)""",
                    (aid, name.strip(), role, title, mission.strip(), pf, prompt_sha256(pf, custom_prompt),
                     custom_prompt, model, budget_cap_cents, dumps(objectives), str(actor),
                     actor.id if actor.is_agent else None, str(actor), now, now))
                for p in sorted(set(permissions)):
                    conn.execute("INSERT INTO agent_permissions(agent_id, permission, granted_by, granted_at) VALUES (?,?,?,?)",
                                 (aid, p, str(actor) if not actor.is_agent else actor.id, now))
                conn.execute("INSERT INTO agent_events(id, agent_id, event, actor, details, created_at) VALUES (?,?,?,?,?,?)",
                             (new_id("aev"), aid, "created", str(actor),
                              dumps({"budget_cap_cents": budget_cap_cents, "permissions": sorted(set(permissions)),
                                     "funded": funded}), now))
                audit_log.log_event(self.db, str(actor), "agent_created", subject_type="agent", subject_id=aid,
                                    details={"role": role, "name": name, "budget_cap_cents": budget_cap_cents})
            return aid

    # ------------------------------------------------------------ cycle de vie
    def set_status(self, actor: Actor, agent_id: str, status: str, reason: str) -> None:
        if status not in ("active", "suspended", "terminated"):
            raise ValidationError("Statut invalide")
        with guarded(self.db, actor, f"agent_{status}", agent_id=agent_id):
            a = self.get(agent_id)
            if actor.is_agent:
                if actor.id == agent_id:
                    raise PermissionDenied("Un agent ne peut pas modifier son propre statut")
                if not self.has_permission(actor.id, "agents.manage"):
                    raise PermissionDenied("Permission agents.manage requise")
                if a["role"] == "ceo":
                    raise PermissionDenied("Seul le propriétaire peut suspendre le CEO")
            if not reason or len(reason.strip()) < 10:
                raise ValidationError("Justification obligatoire")
            if a["status"] == "terminated":
                raise PolicyViolation("agent_terminated", "Agent définitivement arrêté")
            with self.db.transaction() as conn:
                conn.execute("UPDATE agents SET status=?, updated_by=?, updated_at=? WHERE id=?",
                             (status, str(actor) if not actor.is_agent else actor.id, self.db.now(), agent_id))
                conn.execute("INSERT INTO agent_events(id, agent_id, event, actor, details, created_at) VALUES (?,?,?,?,?,?)",
                             (new_id("aev"), agent_id, status, str(actor), dumps({"reason": reason}), self.db.now()))
                record_decision(self.db, actor, f"agent_{status}", f"Agent {a['name']} → {status}", reason,
                                subject_type="agent", subject_id=agent_id)

    def reduce_budget(self, actor: Actor, agent_id: str, new_cap_cents: int, reason: str) -> None:
        with guarded(self.db, actor, "agent_budget_reduce", agent_id=agent_id, new_cap_cents=new_cap_cents):
            a = self.get(agent_id)
            if actor.is_agent and not self.has_permission(actor.id, "agents.manage"):
                raise PermissionDenied("Permission agents.manage requise")
            if actor.is_agent and actor.id == agent_id:
                raise PermissionDenied("Un agent ne peut pas modifier son propre budget")
            if new_cap_cents >= a["budget_cap_cents"]:
                raise PolicyViolation("agent_budget_increase_requires_owner",
                                      "Une hausse de plafond nécessite le propriétaire (request_budget_increase)")
            spent = self.guard.agent_spent_cents(agent_id) + self.guard.agent_held_cents(agent_id)
            if new_cap_cents < spent:
                raise ValidationError(f"Le plafond ne peut pas être inférieur au consommé ({spent})")
            with self.db.transaction() as conn:
                conn.execute("UPDATE agents SET budget_cap_cents=?, updated_by=?, updated_at=? WHERE id=?",
                             (new_cap_cents, str(actor) if not actor.is_agent else actor.id, self.db.now(), agent_id))
                conn.execute("INSERT INTO agent_events(id, agent_id, event, actor, details, created_at) VALUES (?,?,?,?,?,?)",
                             (new_id("aev"), agent_id, "budget_reduced", str(actor),
                              dumps({"from": a["budget_cap_cents"], "to": new_cap_cents, "reason": reason}), self.db.now()))

    def owner_set_budget(self, actor: Actor, agent_id: str, new_cap_cents: int, reason: str) -> None:
        """Hausse de plafond : propriétaire uniquement, et adossée à l'enveloppe IA."""
        with guarded(self.db, actor, "agent_budget_set", agent_id=agent_id, new_cap_cents=new_cap_cents):
            if not actor.is_owner:
                raise PermissionDenied("Seul le propriétaire augmente un plafond d'agent")
            a = self.get(agent_id)
            delta = new_cap_cents - a["budget_cap_cents"]
            if delta > 0 and delta > self.guard.ai_envelope_spare_cents():
                raise PolicyViolation("insufficient_agent_budget", "Enveloppe IA insuffisante pour cette hausse")
        with self.db.transaction() as conn:
            conn.execute("UPDATE agents SET budget_cap_cents=?, updated_by='owner', updated_at=? WHERE id=?",
                         (new_cap_cents, self.db.now(), agent_id))
            conn.execute("INSERT INTO agent_events(id, agent_id, event, actor, details, created_at) VALUES (?,?,?,?,?,?)",
                         (new_id("aev"), agent_id, "budget_set_by_owner", "owner",
                          dumps({"from": a["budget_cap_cents"], "to": new_cap_cents, "reason": reason}), self.db.now()))
            audit_log.log_event(self.db, "owner", "config_change", severity="warning", subject_type="agent",
                                subject_id=agent_id, details={"budget_cap_cents": new_cap_cents, "reason": reason})

    def request_budget_increase(self, actor: Actor, agent_id: str, new_cap_cents: int, reason: str) -> str:
        return approvals.request(self.db, actor, "agent_budget_increase", reason,
                                 payload={"agent_id": agent_id, "new_cap_cents": new_cap_cents},
                                 amount_cents=new_cap_cents)

    def grant_permission(self, actor: Actor, agent_id: str, permission: str) -> None:
        with guarded(self.db, actor, "grant_permission", agent_id=agent_id, permission=permission):
            if permission not in PERMISSIONS or permission in FORBIDDEN_PERMISSIONS:
                raise PermissionDenied(f"Permission inconnue ou réservée: {permission}")
            if actor.is_agent:
                if actor.id == agent_id:
                    raise PermissionDenied("Un agent ne peut pas modifier ses propres permissions")
                if permission in NON_GRANTABLE_BY_AGENTS or not self.has_permission(actor.id, "agents.manage"):
                    raise PermissionDenied("Attribution non autorisée")
            with self.db.transaction() as conn:
                conn.execute("INSERT OR IGNORE INTO agent_permissions(agent_id, permission, granted_by, granted_at) VALUES (?,?,?,?)",
                             (agent_id, permission, actor.id if actor.is_agent else str(actor), self.db.now()))
                conn.execute("INSERT INTO agent_events(id, agent_id, event, actor, details, created_at) VALUES (?,?,?,?,?,?)",
                             (new_id("aev"), agent_id, "permission_granted", str(actor), dumps({"permission": permission}),
                              self.db.now()))

    def revoke_permission(self, actor: Actor, agent_id: str, permission: str) -> None:
        with guarded(self.db, actor, "revoke_permission", agent_id=agent_id, permission=permission):
            if actor.is_agent and (actor.id == agent_id or not self.has_permission(actor.id, "agents.manage")):
                raise PermissionDenied("Révocation non autorisée")
            with self.db.transaction() as conn:
                conn.execute("DELETE FROM agent_permissions WHERE agent_id=? AND permission=?", (agent_id, permission))
                conn.execute("INSERT INTO agent_events(id, agent_id, event, actor, details, created_at) VALUES (?,?,?,?,?,?)",
                             (new_id("aev"), agent_id, "permission_revoked", str(actor), dumps({"permission": permission}),
                              self.db.now()))

    # ------------------------------------------------------------ métriques
    def metrics(self, agent_id: str) -> dict:
        m = self.db.one(
            """SELECT COUNT(*) n, SUM(status='completed') ok, SUM(status='failed') ko, SUM(status='refused') refused,
                      SUM(api_calls) calls, SUM(cost_micro_usd) cost FROM missions WHERE agent_id=?""", (agent_id,))
        a = self.get(agent_id)
        spent = self.guard.agent_spent_cents(agent_id)
        return {
            "missions": m["n"] or 0, "completed": m["ok"] or 0, "failed": m["ko"] or 0, "refused": m["refused"] or 0,
            "api_calls": m["calls"] or 0, "cost_micro_usd": m["cost"] or 0,
            "budget_cap_cents": a["budget_cap_cents"], "spent_cents": spent,
            "held_cents": self.guard.agent_held_cents(agent_id),
            "remaining_cents": a["budget_cap_cents"] - spent - self.guard.agent_held_cents(agent_id),
            "success_rate_bp": ((m["ok"] or 0) * 10000 // m["n"]) if m["n"] else None,
        }
