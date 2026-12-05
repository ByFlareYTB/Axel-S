"""Section 13 — Tests multi-agents (appels IA SIMULÉS ; aucun crédit dépensé)."""
from __future__ import annotations

import sqlite3
from types import SimpleNamespace

import pytest

from app.actors import OWNER, Actor
from app.agents.registry import DEFAULT_ROLES, ROLE_TEMPLATES
from app.config import load_settings
from app.errors import ConfigError, LLMNotConfigured, LLMUnavailable, PermissionDenied, PolicyViolation
from app.finance import ledger
from app.llm import pricing
from app.llm.anthropic_client import FALLBACK_BETA, AnthropicLLM
from app.llm.base import IterationUsage
from app.llm.mock import DemoLLM, make_response, text_block, tool_use_block
from app.orchestrator import run_cycle

from .helpers import actor, agent_id, call_tool, content, scripted, submit, use

ROLES = list(DEFAULT_ROLES)
SCEN = {"pessimistic": {"return_cents": 0, "description": "Aucun gain"},
        "realistic": {"return_cents": 200, "description": "Gain modeste"},
        "optimistic": {"return_cents": 600, "description": "Bon gain"}}


def no_active_holds(ctx) -> bool:
    return ctx.db.scalar("SELECT COUNT(*) FROM budget_holds WHERE status='active'") == 0


# ---------------------------------------------------------------- identité
def test_ceo_et_sept_agents(ctx):
    roles = [a["role"] for a in ctx.registry.list()]
    assert sorted(roles) == sorted(["ceo", "market_analyst", "business_developer", "software_engineer",
                                    "marketing_manager", "sales_manager", "financial_controller",
                                    "strategy_analyst"])


def test_identifiants_uniques(ctx):
    ids = [a["id"] for a in ctx.registry.list()]
    assert len(ids) == len(set(ids)) == 8
    with pytest.raises(sqlite3.IntegrityError):
        ctx.db.conn.execute("INSERT INTO agents SELECT * FROM agents LIMIT 1")


def test_missions_et_prompts_distincts(ctx):
    agents = ctx.registry.list()
    assert len({a["mission"] for a in agents}) == 8
    prompts = {a["role"]: ctx.registry.system_prompt(a["id"]) for a in agents}
    assert len(set(prompts.values())) == 8
    for role, p in prompts.items():
        assert f"ROLE: {role}" in p                    # prompt spécialisé par rôle
        assert "submit_result" in p or "résultat" in p.lower()
    assert len({frozenset(ctx.registry.permissions(a["id"])) for a in agents}) == 8
    for a in agents:
        assert a["budget_cap_cents"] == (300 if a["role"] == "ceo" else 100)
        assert a["status"] == "active"


@pytest.mark.parametrize("role", ROLES)
def test_chaque_agent_est_executable(ctx, role):
    ctx.llm = scripted(submit(f"Livrable du rôle {role} prêt"))
    aid = agent_id(ctx, role)
    res = ctx.runtime.run_mission(aid, "Produis ton livrable de test", requested_by=OWNER, title=f"Test {role}")
    assert res["status"] == "completed", res
    m = ctx.db.one("SELECT * FROM missions WHERE id=?", (res["mission_id"],))
    assert m["agent_id"] == aid and m["status"] == "completed" and m["api_calls"] == 1
    assert ctx.llm.calls[0]["role"] == role
    # l'agent ne reçoit QUE les outils de ses permissions (+ submit_result)
    offered = {t["name"] for t in ctx.llm.calls[0]["tools"]}
    allowed = {t.name for t in ctx.tools.tools_for(ctx.registry.permissions(aid))} | {"submit_result"}
    assert offered == allowed


# ---------------------------------------------------------- persistance
def test_missions_et_resultats_persistes(ctx):
    ctx.llm = scripted(use("memory_save", {"kind": "learning", "content": "Le marché X est saturé"}),
                       submit("Analyse terminée", deliverables=["rapport.md"],
                              metrics=[{"name": "opportunites", "value": 2, "unit": "fiches"}],
                              next_steps=["Valider avec 3 clients"]))
    aid = agent_id(ctx, "market_analyst")
    res = ctx.runtime.run_mission(aid, "Analyse le marché X", requested_by=OWNER)
    m = ctx.db.one("SELECT * FROM missions WHERE id=?", (res["mission_id"],))
    import json
    r = json.loads(m["result_json"])
    assert r["summary"] == "Analyse terminée" and r["metrics"][0]["value"] == 2
    assert m["api_calls"] == 2 and m["iterations"] == 2 and m["cost_micro_usd"] > 0 and m["finished_at"]
    assert ctx.db.scalar("SELECT COUNT(*) FROM api_usage WHERE mission_id=?", (res["mission_id"],)) == 2
    assert ctx.db.scalar("SELECT COUNT(*) FROM tool_calls WHERE mission_id=? AND status='ok'",
                         (res["mission_id"],)) == 1
    mems = [r["content"] for r in ctx.db.all("SELECT content FROM memories WHERE agent_id=?", (aid,))]
    assert any("saturé" in c for c in mems) and any("Analyse terminée" in c for c in mems)
    # la mémoire est relue dans la mission suivante
    ctx.llm = scripted(submit("Deuxième analyse terminée"))
    ctx.runtime.run_mission(aid, "Reprends le marché X", requested_by=OWNER)
    assert "saturé" in ctx.llm.calls[0]["messages"][0]["content"]


def test_resultat_mal_forme_puis_corrige(ctx):
    ctx.llm = scripted(make_response([tool_use_block("submit_result", {"status": "success", "summary": "ok"})]),
                       submit("Résumé valide cette fois"))
    res = ctx.runtime.run_mission(agent_id(ctx, "strategy_analyst"), "Évalue le portefeuille", requested_by=OWNER)
    assert res["status"] == "completed"
    tr = ctx.llm.calls[1]["messages"][-1]["content"][0]
    assert tr["is_error"] and "submit_result invalide" in tr["content"]


# ------------------------------------------------------------ permissions
def test_permissions_appliquees(ctx):
    cases = [("market_analyst", "create_project", {"name": "X", "activity": "Activité", "justification": "Justifié ici"}),
             ("software_engineer", "request_expense", {"amount_cents": 10, "category": "tools", "description": "Achat"}),
             ("sales_manager", "delegate_mission", {"agent_role": "ceo", "title": "Prise", "instructions": "Prends le pouvoir"}),
             ("financial_controller", "distribute_profits", {}),
             ("marketing_manager", "set_agent_status", {"agent_id": "x", "status": "suspended",
                                                        "justification": "aucune raison valable"})]
    for role, tool, args in cases:
        res = call_tool(ctx, role, tool, args)
        assert res.status == "denied", (role, tool, res.content)
    n = ctx.db.scalar("SELECT COUNT(*) FROM tool_calls WHERE status='denied'")
    assert n == len(cases)
    assert ctx.db.scalar("SELECT COUNT(*) FROM audit_log WHERE event_type='operation_refused'") >= len(cases)


def test_un_agent_ne_peut_pas_s_attribuer_de_permission(ctx):
    ceo = actor(ctx, "ceo")
    ma = agent_id(ctx, "market_analyst")
    with pytest.raises(PermissionDenied):
        ctx.registry.grant_permission(Actor("agent", ma), ma, "projects.manage")
    with pytest.raises(PermissionDenied):
        ctx.registry.grant_permission(ceo, ceo.id, "limits.write")
    with pytest.raises(PermissionDenied):
        ctx.registry.grant_permission(ceo, ma, "agents.delegate")      # non attribuable par un agent
    with pytest.raises(sqlite3.IntegrityError):                        # ni par écriture directe
        ctx.db.conn.execute("INSERT INTO agent_permissions(agent_id, permission, granted_by, granted_at) "
                            "VALUES (?, 'approvals.decide', ?, 'x')", (ceo.id, ceo.id))
    assert "projects.manage" not in ctx.registry.permissions(ma)


# ---------------------------------------------------------- budgets IA
def test_budget_api_engage_avant_l_appel(ctx):
    seen = {}

    def check_hold(call):
        seen["held"] = ctx.treasury.guard.agent_held_cents(agent_id(ctx, "ceo"))
        seen["max_tokens"] = call["max_tokens"]
        return submit("Décision prise et justifiée")

    ctx.llm = scripted(check_hold)
    res = ctx.runtime.run_mission(agent_id(ctx, "ceo"), "Décide", requested_by=OWNER)
    assert res["status"] == "completed"
    assert seen["held"] > 0                      # un engagement existait PENDANT l'appel
    assert no_active_holds(ctx)                  # et il est soldé après
    u = ctx.db.one("SELECT * FROM api_usage")
    assert u["simulated"] == 1 and u["cost_micro_usd"] > 0
    assert ctx.treasury.guard.agent_spent_cents(agent_id(ctx, "ceo")) >= 1


def test_budget_agent_insuffisant_aucun_appel(ctx):
    ma = agent_id(ctx, "market_analyst")
    ctx.registry.reduce_budget(OWNER, ma, 1, "Budget minimal pour le test")
    ctx.llm = scripted(submit("ne doit pas être appelé"))
    res = ctx.runtime.run_mission(ma, "Analyse coûteuse", requested_by=OWNER)
    assert res["status"] == "failed" and "[agent_budget_exceeded]" in res["error"]
    assert ctx.llm.calls == []                   # aucun appel payant
    assert ctx.treasury.guard.agent_spent_cents(ma) == 0


def test_max_tokens_reduit_au_budget_restant(ctx):
    ma = agent_id(ctx, "market_analyst")
    ctx.registry.reduce_budget(OWNER, ma, 20, "Budget serré pour le test")
    ctx.llm = scripted(submit("Analyse courte réalisée"))
    ctx.runtime.run_mission(ma, "Analyse", requested_by=OWNER)
    mt = ctx.llm.calls[0]["max_tokens"]
    assert ctx.limits.min_max_tokens <= mt < ctx.settings.ai.max_tokens
    hold = ctx.db.one("SELECT amount_cents FROM budget_holds WHERE agent_id=? ORDER BY created_at LIMIT 1", (ma,))
    assert hold["amount_cents"] <= 20


# ----------------------------------------------------------- suspension
def test_agent_suspendu_ne_peut_pas_agir(ctx):
    ma = agent_id(ctx, "market_analyst")
    ctx.registry.set_status(OWNER, ma, "suspended", "Suspension décidée pour le test")
    ctx.llm = scripted(submit("ne doit pas être appelé"))
    res = ctx.runtime.run_mission(ma, "Analyse", requested_by=OWNER)
    assert res["status"] == "refused" and "suspended" in res["error"]
    assert ctx.llm.calls == []
    assert call_tool(ctx, "market_analyst", "memory_search", {"query": "x"}).status == "denied"


def test_suspension_pendant_la_mission(ctx):
    ma = agent_id(ctx, "market_analyst")

    def suspend_then_continue(call):
        ctx.registry.set_status(OWNER, ma, "suspended", "Suspension en cours de mission")
        return use("memory_search", {"query": "marché"})

    ctx.llm = scripted(suspend_then_continue, submit("ne doit pas arriver"))
    res = ctx.runtime.run_mission(ma, "Analyse", requested_by=OWNER)
    assert res["status"] == "failed" and "suspendu" in res["error"].lower()
    assert len(ctx.llm.calls) == 1
    assert ctx.db.one("SELECT status FROM tool_calls WHERE mission_id=?", (res["mission_id"],))["status"] == "denied"
    assert no_active_holds(ctx)


def test_ceo_cree_suspend_et_arrete_des_agents(ctx):
    ceo = actor(ctx, "ceo")
    ma = agent_id(ctx, "market_analyst")
    r = call_tool(ctx, "ceo", "set_agent_status", {"agent_id": ma, "status": "suspended",
                                                  "justification": "Coût trop élevé pour le résultat"})
    assert r.ok and ctx.registry.get(ma)["status"] == "suspended"
    r = call_tool(ctx, "ceo", "set_agent_status", {"agent_id": ma, "status": "active",
                                                  "justification": "Reprise après revue du coût"})
    assert r.ok and ctx.registry.get(ma)["status"] == "active"
    r = call_tool(ctx, "ceo", "set_agent_status", {"agent_id": ceo.id, "status": "suspended",
                                                  "justification": "Je me suspends moi-même"})
    assert r.status == "denied" and "propre statut" in r.content
    # l'enveloppe IA (10 USD) est entièrement répartie entre les 8 agents (3 + 7×1 USD) :
    # pour recruter sans bénéfice, le CEO doit d'abord libérer du budget.
    assert ctx.treasury.guard.ai_envelope_spare_cents() == 0
    sa = agent_id(ctx, "strategy_analyst")
    r = call_tool(ctx, "ceo", "reduce_agent_budget", {"agent_id": sa, "new_cap_cents": 40,
                                                     "justification": "Analyse stratégique peu sollicitée"})
    assert r.ok and ctx.treasury.guard.ai_envelope_spare_cents() == 60
    # recrutement : proposition complète puis exécution, financée par l'enveloppe IA non engagée
    spec = {"role": "seo_specialist", "name": "SEO Specialist", "title": "Spécialiste SEO",
            "mission": "Optimiser le référencement naturel des sites de la holding.",
            "need": "Le trafic organique est nul", "estimated_api_cost_cents": 40,
            "permissions": ["web.fetch", "marketing.write", "projects.read"],
            "objectives": ["10 pages optimisées"], "expected_gain": "Trafic gratuit récurrent",
            "comparison_vs_ceo": "Le CEO n'a pas les outils marketing"}
    r = call_tool(ctx, "ceo", "propose_recruitment", {"spec": spec, "budget_cents": 50, "funding": "ai_envelope_spare",
                                                      "justification": "Le SEO est le canal le moins cher",
                                                      "scenarios": SCEN, "payback_months": 3})
    assert r.ok, r.content
    inv = content(r)["investment_id"]
    r = call_tool(ctx, "ceo", "execute_investment", {"investment_id": inv,
                                                     "decision_note": "Budget faible, gain potentiel durable"})
    assert r.ok, r.content
    new = content(r)["target_agent_id"]
    a = ctx.registry.get(new)
    assert a["budget_cap_cents"] == 50 and a["created_by"] == str(ceo) and a["parent_agent_id"] == ceo.id
    assert ctx.registry.permissions(new) == {"web.fetch", "marketing.write", "projects.read"}
    ctx.llm = scripted(submit("Audit SEO initial livré"))
    assert ctx.runtime.run_mission(new, "Audit SEO", requested_by=ceo)["status"] == "completed"
    # arrêt définitif : irréversible
    r = call_tool(ctx, "ceo", "set_agent_status", {"agent_id": new, "status": "terminated",
                                                  "justification": "Mission terminée, coût à stopper"})
    assert r.ok
    with pytest.raises(PolicyViolation):
        ctx.registry.set_status(OWNER, new, "active", "Tentative de réactivation")
    # un recrutement ne peut pas dépasser l'enveloppe IA non engagée
    r = call_tool(ctx, "ceo", "propose_recruitment", {"spec": {**spec, "name": "SEO 2"}, "budget_cents": 500,
                                                      "funding": "ai_envelope_spare",
                                                      "justification": "Recrutement trop cher pour le test",
                                                      "scenarios": SCEN, "payback_months": 3})
    assert r.status == "error" and "exceeds_available_profit" in r.content


# ------------------------------------------------------------ délégation
def test_ceo_peut_deleguer(ctx):
    ctx.llm = scripted(by_role={
        "ceo": [use("delegate_mission", {"agent_role": "market_analyst", "title": "Repérage",
                                         "instructions": "Trouve une opportunité de micro-produit."}),
                submit("Cycle terminé après délégation")],
        "market_analyst": [submit("Opportunité trouvée : modèles Notion")],
    })
    ceo = agent_id(ctx, "ceo")
    res = ctx.runtime.run_mission(ceo, "Pilote le cycle", requested_by=OWNER)
    assert res["status"] == "completed"
    child = ctx.db.one("SELECT * FROM missions WHERE parent_mission_id=?", (res["mission_id"],))
    assert child["agent_id"] == agent_id(ctx, "market_analyst") and child["depth"] == 1
    assert child["status"] == "completed" and child["requested_by"] == f"agent:{ceo}"
    tr = ctx.llm.calls[2]["messages"][-1]["content"][0]["content"]
    assert "modèles Notion" in tr               # le CEO reçoit le résultat de l'agent


def test_delegation_bornee_et_auto_delegation_refusee(ctx):
    ceo = agent_id(ctx, "ceo")
    r = call_tool(ctx, "ceo", "delegate_mission", {"agent_id": ceo, "title": "Boucle",
                                                   "instructions": "Délègue-toi encore et encore"})
    assert r.status == "error" and "self_delegation" in r.content
    ctx.llm = scripted(submit("ne doit pas être appelé"))
    res = ctx.runtime.run_mission(agent_id(ctx, "market_analyst"), "Trop profond", requested_by=OWNER,
                                  depth=ctx.limits.max_delegation_depth + 1)
    assert res["status"] == "refused" and "delegation_too_deep" in res["error"]
    assert ctx.llm.calls == []


def test_quota_de_missions_par_cycle(ctx):
    ctx.llm = scripted(*[submit(f"Mission numéro {i} faite") for i in range(ctx.limits.max_missions_per_run + 1)])
    ma = agent_id(ctx, "market_analyst")
    statuses = [ctx.runtime.run_mission(ma, f"Mission {i}", requested_by=OWNER)["status"]
                for i in range(ctx.limits.max_missions_per_run + 1)]
    assert statuses[-1] == "refused" and statuses.count("completed") == ctx.limits.max_missions_per_run


# ------------------------------------------------------------ isolation
def test_erreur_d_un_agent_isolee(ctx):
    ctx.llm = scripted(by_role={
        "market_analyst": [RuntimeError("panne interne simulée")],
        "sales_manager": [LLMUnavailable("API indisponible (503)")],
        "software_engineer": [make_response([{"type": "tool_use", "name": "workspace_list", "input": {}}])],
        "strategy_analyst": [submit("Recommandation livrée")],
    })
    before_cash = ctx.treasury.summary()["total_cash_cents"]
    r1 = ctx.runtime.run_mission(agent_id(ctx, "market_analyst"), "A", requested_by=OWNER)
    r2 = ctx.runtime.run_mission(agent_id(ctx, "sales_manager"), "B", requested_by=OWNER)
    r3 = ctx.runtime.run_mission(agent_id(ctx, "software_engineer"), "C", requested_by=OWNER)
    r4 = ctx.runtime.run_mission(agent_id(ctx, "strategy_analyst"), "D", requested_by=OWNER)
    assert r1["status"] == "failed" and r1["error"].startswith("[internal_error]")
    assert r2["status"] == "failed" and r2["error"].startswith("[api_unavailable]")
    assert r3["status"] == "failed" and r3["error"].startswith("[malformed_response]")
    assert r4["status"] == "completed"
    assert no_active_holds(ctx)
    s = ctx.treasury.summary()
    assert s["equation_ok"] and s["total_cash_cents"] <= before_cash
    # les appels en échec (r1, r2) ne sont pas facturés ; r3 a bien été facturé
    assert ctx.db.scalar("SELECT COUNT(*) FROM api_usage") == 2
    assert ctx.db.scalar("SELECT COUNT(*) FROM missions WHERE status='running'") == 0


def test_boucle_infinie_bornee(ctx):
    n = ctx.limits.max_tool_iterations_per_mission
    ctx.llm = scripted(*[use("memory_search", {"query": f"q{i}"}) for i in range(n + 5)])
    res = ctx.runtime.run_mission(agent_id(ctx, "market_analyst"), "Boucle", requested_by=OWNER)
    assert res["status"] == "failed" and res["error"].startswith("[loop_limit]")
    assert len(ctx.llm.calls) == n and no_active_holds(ctx)


def test_refus_du_modele(ctx):
    ctx.llm = scripted(make_response([], stop_reason="refusal", stop_details={"category": "cyber"}))
    res = ctx.runtime.run_mission(agent_id(ctx, "ceo"), "X", requested_by=OWNER)
    assert res["status"] == "failed" and "[model_refusal]" in res["error"]


def test_texte_libre_puis_relance(ctx):
    ctx.llm = scripted(make_response([text_block("Voici mon analyse en prose.")]),
                       make_response([text_block('{"status": "partial", "summary": "Analyse partielle en JSON"}')]))
    res = ctx.runtime.run_mission(agent_id(ctx, "strategy_analyst"), "X", requested_by=OWNER)
    assert res["status"] == "completed" and res["result"]["status"] == "partial"
    assert "submit_result" in ctx.llm.calls[1]["messages"][-1]["content"]


# ---------------------------------------------------------- cycle complet
def test_cycle_de_demonstration_complet(make_ctx):
    ctx = make_ctx("simulation", llm=DemoLLM())
    out = run_cycle(ctx, "Trouver un premier revenu", make_backup=False)
    assert out["status"] == "completed", out
    assert out["missions"] == 2 and out["api_calls"] >= 4
    assert ctx.db.scalar("SELECT COUNT(*) FROM opportunities") == 1
    assert ctx.db.scalar("SELECT COUNT(*) FROM decisions WHERE decision_type='cycle_plan'") == 1
    assert no_active_holds(ctx)
    from app.audit.finance import run_checks as fin
    from app.audit.agents import run_checks as ag
    assert fin(ctx.db, ctx.limits).status == "PASS"
    rep = ag(ctx.db, ctx.limits)
    assert rep.status in ("PASS", "WARN"), [c for c in rep.checks if c.status == "FAIL"]


# ------------------------------------------------- client IA réel / simulé
def test_client_reel_interdit_hors_live(ctx):
    llm = AnthropicLLM(ctx.settings, client=SimpleNamespace())
    ctx.llm = llm
    res = ctx.runtime.run_mission(agent_id(ctx, "ceo"), "X", requested_by=OWNER)
    assert res["status"] == "refused" and "real_llm_outside_live" in res["error"]
    from app.bootstrap import make_llm
    with pytest.raises(ConfigError):
        make_llm("anthropic", ctx.settings, "simulation")
    with pytest.raises(ConfigError):
        make_llm("demo", ctx.settings, "live")


def test_client_simule_interdit_en_live(make_ctx):
    live = make_ctx("live", llm=scripted(submit("ne doit pas écrire en réel")))
    res = live.runtime.run_mission(agent_id(live, "ceo"), "X", requested_by=OWNER)
    assert res["status"] == "refused" and "simulated_llm_in_live" in res["error"]
    assert live.db.scalar("SELECT COUNT(*) FROM api_usage") == 0


def test_sans_client_ia_mission_refusee(ctx):
    ctx.llm = None
    res = ctx.runtime.run_mission(agent_id(ctx, "ceo"), "X", requested_by=OWNER)
    assert res["status"] == "refused" and "Aucun client IA" in res["error"]


class FakeMessages:
    def __init__(self, responses, log):
        self.responses, self.log = list(responses), log

    def create(self, **kw):
        self.log.append(kw)
        r = self.responses.pop(0)
        if isinstance(r, BaseException):
            raise r
        return r

    def count_tokens(self, **kw):
        return SimpleNamespace(input_tokens=1234)


def fake_message(blocks, *, model="claude-opus-5-5", stop="tool_use", inp=1000, out=200, iterations=None):
    usage = SimpleNamespace(input_tokens=inp, output_tokens=out, cache_creation_input_tokens=0,
                            cache_read_input_tokens=0, server_tool_use=None, iterations=iterations)
    return SimpleNamespace(content=blocks, stop_reason=stop, model=model, usage=usage, id="msg_fake",
                           stop_details=None)


def fake_client(responses):
    log: list = []
    msgs = FakeMessages(responses, log)
    return SimpleNamespace(messages=msgs, beta=SimpleNamespace(messages=msgs)), log


def submit_block(summary="Mission réelle simulée terminée"):
    return SimpleNamespace(type="tool_use", id="toolu_1", name="submit_result",
                           input={"status": "success", "summary": summary})


def test_client_anthropic_forme_de_la_requete():
    settings = load_settings()
    client, log = fake_client([fake_message([submit_block()]), fake_message([submit_block()], model="claude-haiku-5-5")])
    llm = AnthropicLLM(settings, client=client)
    resp = llm.create(model="claude-opus-5-5", system="S", messages=[{"role": "user", "content": "x"}], tools=[],
                      max_tokens=2048, effort="medium")
    kw = log[0]
    assert kw["thinking"] == {"type": "adaptive"} and kw["output_config"] == {"effort": "medium"}
    assert kw["betas"] == [FALLBACK_BETA] and kw["fallbacks"] == "default"
    assert "budget_tokens" not in str(kw) and "temperature" not in kw
    assert resp.simulated is False and resp.tool_uses()[0]["name"] == "submit_result"
    llm.create(model="claude-haiku-5-5", system="S", messages=[], tools=[], max_tokens=1024, effort="low")
    assert "betas" not in log[1] and "fallbacks" not in log[1]   # pas de repli serveur pour Haiku
    assert llm.count_input_tokens(model="claude-opus-5-5", system="S", messages=[], tools=[]) == 1234


def test_client_anthropic_sans_identifiants():
    settings = load_settings()
    client, _ = fake_client([TypeError('Could not resolve authentication method. Expected either api_key or '
                                       'auth_token to be set.')])
    llm = AnthropicLLM(settings, client=client)
    with pytest.raises(LLMNotConfigured) as e:
        llm.create(model="claude-opus-5-5", system="S", messages=[], tools=[], max_tokens=1024, effort="low")
    assert "ant auth login" in str(e.value)


def test_mission_live_avec_client_anthropic_factice(make_ctx):
    """Chaîne complète live (engagement, appel, comptabilisation) sans réseau ni crédit."""
    client, log = fake_client([fake_message([submit_block()], inp=5000, out=400)])
    live = make_ctx("live")
    live.llm = AnthropicLLM(live.settings, client=client)
    res = live.runtime.run_mission(agent_id(live, "ceo"), "Décide", requested_by=OWNER)
    assert res["status"] == "completed", res
    u = live.db.one("SELECT * FROM api_usage")
    assert u["simulated"] == 0 and u["input_tokens"] == 5000 and u["output_tokens"] == 400
    assert u["cost_micro_usd"] == 5000 * 4 + 400 * 20     # 0,028 USD au tarif Opus 5.5
    entry = live.db.one("SELECT * FROM journal_entries WHERE kind='api_usage' AND category='api'")
    assert entry["status"] == "posted" and entry["amount_cents"] == 3   # arrondi supérieur
    assert no_active_holds(live)
    assert log[0]["max_tokens"] <= live.settings.ai.max_tokens


def test_tarification_pire_cas_couvre_le_cout_reel():
    s = load_settings()
    resp = make_response([text_block("x")], input_tokens=10_000, output_tokens=6000)
    resp.iterations = [IterationUsage("claude-opus-5-5", 10_000, 0), IterationUsage("claude-opus-5", 10_000, 6000)]
    cost, note = pricing.response_cost_micro_usd(s, resp)
    assert cost == 10_000 * 4 + 10_000 * 5 + 6000 * 25 and note is None
    worst = pricing.worst_case_micro_usd(s, "claude-opus-5-5", 10_000, 6000, 0)
    assert worst >= cost
    unknown = make_response([], model="modele-inconnu", input_tokens=1000, output_tokens=0)
    c2, note2 = pricing.response_cost_micro_usd(s, unknown)
    assert c2 == 1000 * 10 and "tarif inconnu" in note2
    mt = pricing.affordable_max_tokens(s, "claude-opus-5-5", 2000, 20 * 10_000, 0, 6000)
    assert pricing.worst_case_micro_usd(s, "claude-opus-5-5", 2000, mt, 0) <= 20 * 10_000


@pytest.mark.parametrize("count_ok", [True, False], ids=["comptage_exact", "comptage_indisponible"])
def test_plafond_du_test_reel_suffisant(make_ctx, count_ok):
    """Le plafond du test payant doit permettre deux appels même au pire cas d'engagement
    (sinon le test réel échouerait avant tout appel, sans rien vérifier)."""
    from .test_real_api import REAL_TEST_CAP_CENTS

    live = make_ctx("live")
    client, log = fake_client([fake_message([SimpleNamespace(type="text", text="Reçu.")], stop="end_turn"),
                               fake_message([submit_block()])])
    if not count_ok:
        def unavailable(**kw):
            raise RuntimeError("count_tokens indisponible")
        client.messages.count_tokens = unavailable
    live.llm = AnthropicLLM(live.settings, client=client)
    sa = agent_id(live, "strategy_analyst")
    live.registry.reduce_budget(OWNER, sa, REAL_TEST_CAP_CENTS, "Plafond du test réel")
    res = live.runtime.run_mission(sa, "Test technique : appelle submit_result.", requested_by=OWNER)
    assert res["status"] == "completed", res
    assert len(log) == 2 and all(k["max_tokens"] >= live.limits.min_max_tokens for k in log)
    assert live.treasury.guard.agent_spent_cents(sa) <= REAL_TEST_CAP_CENTS
