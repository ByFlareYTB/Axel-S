"""Système de réinvestissement.

Règles (code, indépendantes du modèle IA) :
1. Bénéfice net cumulé = revenus encaissés − charges (cash basis).
2. Bénéfice distribuable = max(0, bénéfice net cumulé − bénéfices déjà répartis),
   plafonné par la trésorerie de projets effectivement disponible (bénéfices
   non encore « balayés » des comptes de projets). Les investissements et
   transferts internes ne sont JAMAIS des revenus (trigger SQL).
3. Répartition selon la politique en vigueur (par défaut 40/25/15/20 %),
   le reliquat d'arrondi va à la réserve (prudence).
4. La réserve de bénéfices est protégée (seul le propriétaire peut en sortir).
5. Le CEO peut PROPOSER une nouvelle politique ; seul le propriétaire l'adopte,
   et la part de réserve ne peut jamais descendre sous le minimum du propriétaire.
"""
from __future__ import annotations

import json

from ..actors import Actor
from ..config import Limits
from ..db.connection import Database, dumps, new_id
from ..decisions import record as record_decision
from ..errors import PermissionDenied, PolicyViolation, ValidationError
from ..finance import ledger
from ..finance.ledger import (
    ENV_AI, FUND_AGENTS, FUND_GROWTH, FUND_NEW_VENTURES, RESERVE_PROFIT, Line, project_cash_account,
)
from ..finance.money import require_cents, split_by_bp
from ..finance.treasury import Treasury
from ..security import approvals, audit_log
from ..security.refusals import guarded

FUND_BY_KIND = {
    "project_growth": FUND_GROWTH,
    "new_venture": FUND_NEW_VENTURES,
    "agent_recruitment": FUND_AGENTS,
}
POLICY_KEYS = ("growth", "new_ventures", "agents", "reserve")
POLICY_ACCOUNTS = {"growth": FUND_GROWTH, "new_ventures": FUND_NEW_VENTURES, "agents": FUND_AGENTS,
                   "reserve": RESERVE_PROFIT}
AI_SPARE = "ai_envelope_spare"


class ReinvestmentService:
    def __init__(self, db: Database, limits: Limits, treasury: Treasury | None = None):
        self.db = db
        self.limits = limits
        self.treasury = treasury or Treasury(db, limits)
        self.guard = self.treasury.guard

    # ========================================================= politique
    def current_policy(self) -> dict:
        row = self.db.one("SELECT * FROM reinvestment_policies ORDER BY version DESC LIMIT 1")
        if row is None:
            raise PolicyViolation("no_policy", "Trésorerie non initialisée")
        return {"version": row["version"], "growth": row["growth_bp"], "new_ventures": row["new_ventures_bp"],
                "agents": row["agents_bp"], "reserve": row["reserve_bp"]}

    def validate_policy(self, shares_bp: dict) -> None:
        if set(shares_bp) != set(POLICY_KEYS):
            raise ValidationError(f"La politique doit définir exactement {POLICY_KEYS}")
        for k, v in shares_bp.items():
            if isinstance(v, bool) or not isinstance(v, int) or v < 0:
                raise ValidationError(f"Part {k} invalide")
        if sum(shares_bp.values()) != 10000:
            raise ValidationError("Les parts doivent totaliser 10000 points de base (100 %)")
        if shares_bp["reserve"] < self.limits.min_reserve_share_bp:
            raise PolicyViolation("reserve_share_below_minimum",
                                  f"La part de réserve ne peut pas être inférieure à {self.limits.min_reserve_share_bp} bp")

    def propose_policy_change(self, actor: Actor, shares_bp: dict, justification: str) -> str:
        """Le CEO PROPOSE ; l'adoption nécessite le propriétaire."""
        with guarded(self.db, actor, "propose_policy_change", shares=shares_bp):
            self.validate_policy(shares_bp)
            return approvals.request(self.db, actor, "policy_change", justification,
                                     payload={"shares_bp": shares_bp})

    def adopt_policy(self, actor: Actor, approval_id: str) -> int:
        if not actor.is_owner:
            raise PermissionDenied("Seul le propriétaire adopte une politique de réinvestissement")
        apr = approvals.get(self.db, approval_id)
        if apr["kind"] != "policy_change":
            raise ValidationError("Autorisation d'un autre type")
        shares = approvals.payload(apr)["shares_bp"]
        self.validate_policy(shares)
        with self.db.transaction():
            if apr["status"] == "pending":
                approvals.decide(self.db, actor, approval_id, True, "Politique adoptée")
            version = self.current_policy()["version"] + 1
            self.db.conn.execute(
                """INSERT INTO reinvestment_policies(id, version, growth_bp, new_ventures_bp, agents_bp, reserve_bp,
                                                     approved_by, approval_id, created_at) VALUES (?,?,?,?,?,?,'owner',?,?)""",
                (new_id("pol"), version, shares["growth"], shares["new_ventures"], shares["agents"], shares["reserve"],
                 approval_id, self.db.now()))
            approvals.consume(self.db, approval_id)
            audit_log.log_event(self.db, "owner", "config_change", severity="warning",
                                subject_type="reinvestment_policy", details={"version": version, "shares_bp": shares})
        return version

    # ===================================================== bénéfices
    def net_income_cents(self) -> int:
        bal = ledger.all_balances(self.db)
        revenue = -sum(v for k, v in bal.items() if k.startswith("revenue:"))
        expenses = sum(v for k, v in bal.items() if k.startswith("expense:"))
        return revenue - expenses

    def previously_distributed_cents(self) -> int:
        return int(self.db.scalar("SELECT SUM(distributed_cents) FROM profit_distributions", (), 0))

    def project_sweepable(self) -> list[dict]:
        """Bénéfices de projet encore présents dans les comptes de projets."""
        out = []
        for p in self.db.all("SELECT id, name FROM projects ORDER BY created_at"):
            pid = p["id"]
            acct = project_cash_account(pid)
            rev = int(self.db.scalar(
                """SELECT SUM(-l.amount_cents) FROM ledger_lines l JOIN journal_entries e ON e.id=l.entry_id
                   JOIN accounts a ON a.code=l.account_code WHERE e.project_id=? AND a.type='revenue'""", (pid,), 0))
            exp = int(self.db.scalar(
                """SELECT SUM(l.amount_cents) FROM ledger_lines l JOIN journal_entries e ON e.id=l.entry_id
                   JOIN accounts a ON a.code=l.account_code WHERE e.project_id=? AND a.type='expense'""", (pid,), 0))
            swept = int(self.db.scalar(
                """SELECT SUM(-l.amount_cents) FROM ledger_lines l JOIN journal_entries e ON e.id=l.entry_id
                   WHERE l.account_code=? AND e.kind='profit_allocation' AND l.amount_cents < 0""", (acct,), 0))
            undistributed = rev - exp - swept
            cash_avail = ledger.available(self.db, acct)
            out.append({"project_id": pid, "name": p["name"], "revenue_cents": rev, "expenses_cents": exp,
                        "already_swept_cents": swept, "undistributed_profit_cents": undistributed,
                        "sweepable_cents": max(0, min(undistributed, cash_avail))})
        return out

    def distributable(self) -> dict:
        net = self.net_income_cents()
        prev = self.previously_distributed_cents()
        by_profit = max(0, net - prev)
        sweep = self.project_sweepable()
        by_cash = sum(s["sweepable_cents"] for s in sweep)
        amount = min(by_profit, by_cash)
        return {"net_income_cents": net, "previously_distributed_cents": prev,
                "undistributed_net_income_cents": by_profit, "sweepable_project_cash_cents": by_cash,
                "distributable_cents": amount, "projects": sweep}

    def distribute(self, actor: Actor, amount_cents: int | None = None) -> dict:
        """Répartit le bénéfice distribuable selon la politique en vigueur."""
        with guarded(self.db, actor, "distribute_profits", amount_cents=amount_cents):
            with self.db.transaction():
                self.guard.assert_can_operate(actor)
                info = self.distributable()
                distributable = info["distributable_cents"]
                amount = distributable if amount_cents is None else amount_cents
                if amount <= 0:
                    raise PolicyViolation("no_distributable_profit", "Aucun bénéfice réalisé et encaissé à répartir")
                require_cents(amount)
                if amount > distributable:
                    raise PolicyViolation("exceeds_distributable_profit",
                                          f"Montant {amount} supérieur au bénéfice distribuable {distributable}")
                policy = self.current_policy()
                shares = {k: policy[k] for k in POLICY_KEYS}
                split = split_by_bp(amount, shares, remainder_to="reserve")
                # balayage des comptes de projets (ordre de création)
                remaining = amount
                credit_lines: list[Line] = []
                swept_by_project = {}
                for s in info["projects"]:
                    if remaining <= 0:
                        break
                    take = min(remaining, s["sweepable_cents"])
                    if take > 0:
                        credit_lines.append(Line(project_cash_account(s["project_id"]), -take))
                        swept_by_project[s["project_id"]] = take
                        remaining -= take
                if remaining != 0:
                    raise PolicyViolation("sweep_mismatch", "Trésorerie de projet insuffisante pour la répartition")
                debit_lines = [Line(POLICY_ACCOUNTS[k], v) for k, v in split.items() if v > 0]
                entry_id = ledger.post_entry(
                    self.db, kind="profit_allocation", category="profit_distribution",
                    description=f"Répartition de {amount} cents de bénéfices (politique v{policy['version']})",
                    lines=debit_lines + credit_lines, actor=actor, idempotency_key=new_id("dist"),
                )
                did = new_id("dst")
                self.db.conn.execute(
                    """INSERT INTO profit_distributions(id, created_at, actor, policy_version, net_income_cents,
                           previously_distributed, distributable_cents, distributed_cents, growth_cents,
                           new_ventures_cents, agents_cents, reserve_cents, entry_ids)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (did, self.db.now(), str(actor), policy["version"], info["net_income_cents"],
                     info["previously_distributed_cents"], distributable, amount, split["growth"],
                     split["new_ventures"], split["agents"], split["reserve"], dumps([entry_id])))
                record_decision(self.db, actor, "profit_distribution", f"Répartition de {amount} cents",
                                f"Application de la politique v{policy['version']} au bénéfice distribuable",
                                subject_type="profit_distribution", subject_id=did,
                                data={"split": split, "swept": swept_by_project})
                return {"distribution_id": did, "entry_id": entry_id, "amount_cents": amount, "split": split,
                        "swept_by_project": swept_by_project, "policy_version": policy["version"]}

    # ===================================================== investissements
    def _fund_available(self, source_fund: str) -> int:
        if source_fund == AI_SPARE:
            return self.guard.ai_envelope_spare_cents()
        return ledger.available(self.db, source_fund)

    def propose(self, actor: Actor, *, kind: str, amount_cents: int, justification: str, economic_objective: str,
                scenarios: dict, payback_months: float, source_project_id: str | None = None,
                target_project_id: str | None = None, details: dict | None = None,
                source_fund: str | None = None) -> str:
        """Proposition d'investissement. Tous les champs exigés sont obligatoires."""
        with guarded(self.db, actor, "propose_investment", kind=kind, amount_cents=amount_cents):
            if kind not in FUND_BY_KIND:
                raise ValidationError(f"Type d'investissement inconnu: {kind}")
            require_cents(amount_cents)
            fund = source_fund or FUND_BY_KIND[kind]
            if fund not in (FUND_BY_KIND[kind],) and not (kind == "agent_recruitment" and fund == AI_SPARE):
                raise ValidationError(f"Fonds {fund} incompatible avec {kind}")
            if not justification or len(justification.strip()) < 10:
                raise ValidationError("Justification obligatoire")
            if not economic_objective or len(economic_objective.strip()) < 5:
                raise ValidationError("Objectif économique obligatoire")
            for s in ("pessimistic", "realistic", "optimistic"):
                sc = scenarios.get(s)
                if not isinstance(sc, dict) or not isinstance(sc.get("return_cents"), int) \
                        or not str(sc.get("description", "")).strip():
                    raise ValidationError(f"Scénario {s} incomplet (return_cents entier + description)")
            if not (scenarios["pessimistic"]["return_cents"] <= scenarios["realistic"]["return_cents"]
                    <= scenarios["optimistic"]["return_cents"]):
                raise ValidationError("Scénarios incohérents : pessimiste ≤ réaliste ≤ optimiste")
            if not isinstance(payback_months, (int, float)) or isinstance(payback_months, bool) or payback_months <= 0:
                raise ValidationError("Délai de récupération estimé obligatoire (> 0)")
            details = dict(details or {})
            if kind == "project_growth":
                if not target_project_id:
                    raise ValidationError("Projet destinataire obligatoire")
                tgt = self.guard.check_project_active(target_project_id)
                if tgt["stage"] != "active":
                    raise PolicyViolation("project_not_profitable",
                                          "Le fonds de développement est réservé aux entreprises rentables (stade actif)")
                source_project_id = source_project_id or target_project_id
            elif kind == "new_venture":
                for k in ("name", "activity"):
                    if not str(details.get(k, "")).strip():
                        raise ValidationError(f"Nouvelle entreprise: champ {k} obligatoire")
                if amount_cents > self.limits.max_per_experiment_cents:
                    raise PolicyViolation("experiment_cap_exceeded",
                                          f"Une nouvelle expérience est limitée à {self.limits.max_per_experiment_cents} cents")
            elif kind == "agent_recruitment":
                from ..agents.registry import validate_recruitment_spec
                validate_recruitment_spec(details)
            if source_project_id and self.db.one("SELECT 1 FROM projects WHERE id=?", (source_project_id,)) is None:
                raise ValidationError("Projet bénéficiaire (source) inconnu")
            self.guard.check_single_investment(amount_cents)
            avail = self._fund_available(fund)
            if amount_cents > avail:
                raise PolicyViolation("exceeds_available_profit",
                                      f"Montant {amount_cents} supérieur aux fonds disponibles ({avail}) sur {fund}",
                                      fund=fund, available_cents=avail)
            iid = new_id("inv")
            with self.db.transaction():
                self.db.conn.execute(
                    """INSERT INTO investments(id, kind, source_project_id, target_project_id, source_fund, amount_cents,
                           justification, economic_objective, scenario_pessimistic_cents, scenario_realistic_cents,
                           scenario_optimistic_cents, scenarios_detail, payback_months, status, proposed_by, details,
                           created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,'proposed',?,?,?)""",
                    (iid, kind, source_project_id, target_project_id, fund, amount_cents, justification.strip(),
                     economic_objective.strip(), scenarios["pessimistic"]["return_cents"],
                     scenarios["realistic"]["return_cents"], scenarios["optimistic"]["return_cents"],
                     dumps(scenarios), float(payback_months), str(actor), dumps(details), self.db.now()))
                audit_log.log_event(self.db, str(actor), "investment_proposed", subject_type="investment",
                                    subject_id=iid, details={"kind": kind, "amount_cents": amount_cents})
            return iid

    def get(self, investment_id: str):
        row = self.db.one("SELECT * FROM investments WHERE id=?", (investment_id,))
        if row is None:
            raise ValidationError(f"Investissement inconnu: {investment_id}")
        return row

    def reject(self, actor: Actor, investment_id: str, note: str) -> None:
        inv = self.get(investment_id)
        if inv["status"] != "proposed":
            raise PolicyViolation("investment_not_proposed", "Seule une proposition peut être rejetée")
        with self.db.transaction():
            self.db.conn.execute(
                "UPDATE investments SET status='rejected', decided_by=?, decision_note=?, decided_at=? WHERE id=?",
                (str(actor), note, self.db.now(), investment_id))
            record_decision(self.db, actor, "investment_rejected", f"Rejet {investment_id}", note,
                            subject_type="investment", subject_id=investment_id)

    def approve_and_execute(self, actor: Actor, investment_id: str, note: str) -> dict:
        """Exécute un investissement dans la limite de l'autorité déléguée (plafonds du propriétaire)."""
        with guarded(self.db, actor, "execute_investment", investment_id=investment_id):
            inv = self.get(investment_id)
            if inv["status"] != "proposed":
                raise PolicyViolation("investment_not_proposed", f"Investissement déjà {inv['status']}")
            if not note or len(note.strip()) < 10:
                raise ValidationError("Justification de la décision obligatoire")
            amount = inv["amount_cents"]
            details = json.loads(inv["details"])
            with self.db.transaction():
                self.guard.assert_can_operate(actor)
                self.guard.check_single_investment(amount)
                avail = self._fund_available(inv["source_fund"])
                if amount > avail:
                    raise PolicyViolation("exceeds_available_profit",
                                          f"Fonds insuffisants ({avail}) pour exécuter {amount}")
                result: dict = {"investment_id": investment_id}
                if inv["kind"] == "project_growth":
                    tgt = inv["target_project_id"]
                    entry = self.treasury.allocate_to_project(
                        actor, project_id=tgt, amount_cents=amount, source=inv["source_fund"],
                        justification=f"Investissement {investment_id}: {inv['justification']}", kind="investment",
                        idempotency_key=f"investment:{investment_id}")
                    result.update(entry_id=entry, target_project_id=tgt)
                elif inv["kind"] == "new_venture":
                    from ..projects.service import ProjectService
                    ps = ProjectService(self.db, self.limits, self.treasury)
                    tgt = ps.create(actor, name=details["name"], activity=details["activity"],
                                    description=details.get("description", ""),
                                    justification=f"Investissement {investment_id}: {inv['justification']}",
                                    budget_cents=amount, source=inv["source_fund"],
                                    lead_agent_id=details.get("lead_agent_id"), funding_kind="investment")
                    entry = self.db.scalar(
                        "SELECT id FROM journal_entries WHERE project_id=? AND kind='investment' ORDER BY seq DESC LIMIT 1",
                        (tgt,))
                    self.db.conn.execute("UPDATE investments SET target_project_id=? WHERE id=?", (tgt, investment_id))
                    result.update(entry_id=entry, target_project_id=tgt)
                else:  # agent_recruitment
                    from ..agents.registry import AgentRegistry
                    reg = AgentRegistry(self.db, self.limits)
                    entry = None
                    if inv["source_fund"] == FUND_AGENTS:
                        # le budget IA de l'agent est adossé à l'enveloppe IA
                        entry = ledger.post_entry(
                            self.db, kind="investment", category="agent_recruitment",
                            description=f"Financement IA du recrutement {investment_id}", actor=actor,
                            lines=[Line(ENV_AI, amount), Line(FUND_AGENTS, -amount)],
                            idempotency_key=f"investment:{investment_id}")
                    agent_id = reg.create_agent(actor, role=details["role"], name=details["name"],
                                                title=details.get("title", details["role"]),
                                                mission=details["mission"], permissions=details["permissions"],
                                                budget_cap_cents=amount, objectives=details.get("objectives", []),
                                                custom_prompt=details.get("custom_prompt"),
                                                funded=True)
                    self.db.conn.execute("UPDATE investments SET target_agent_id=? WHERE id=?", (agent_id, investment_id))
                    result.update(entry_id=entry, target_agent_id=agent_id)
                baseline = self._baseline(result.get("target_project_id"))
                self.db.conn.execute(
                    """UPDATE investments SET status='executed', decided_by=?, decision_note=?, decided_at=?,
                              executed_at=?, executed_entry_id=?, baseline_json=? WHERE id=?""",
                    (str(actor), note.strip(), self.db.now(), self.db.now(), result.get("entry_id"), dumps(baseline),
                     investment_id))
                record_decision(self.db, actor, "investment_executed", f"Investissement {inv['kind']} {amount} cents",
                                note, subject_type="investment", subject_id=investment_id, data=result)
                audit_log.log_event(self.db, str(actor), "investment_executed", subject_type="investment",
                                    subject_id=investment_id, details=result)
                return result

    def _baseline(self, project_id: str | None) -> dict:
        if not project_id:
            return {"at": self.db.now()}
        from ..projects.service import ProjectService
        perf = ProjectService(self.db, self.limits, self.treasury).performance(project_id)
        return {"at": self.db.now(), "revenue_cents": perf["revenue_cents"], "expenses_cents": perf["expenses_cents"]}

    def evaluate(self, actor: Actor, investment_id: str) -> dict:
        """Résultat mesurable : bénéfice net du projet destinataire depuis l'exécution, ROI."""
        inv = self.get(investment_id)
        if inv["status"] not in ("executed", "evaluated"):
            raise PolicyViolation("investment_not_executed", "Investissement non exécuté")
        base = json.loads(inv["baseline_json"] or "{}")
        result: dict = {"evaluated_at": self.db.now()}
        if inv["target_project_id"]:
            from ..projects.service import ProjectService
            perf = ProjectService(self.db, self.limits, self.treasury).performance(inv["target_project_id"])
            rev = perf["revenue_cents"] - base.get("revenue_cents", 0)
            exp = perf["expenses_cents"] - base.get("expenses_cents", 0)
            result.update(revenue_since_cents=rev, expenses_since_cents=exp, net_since_cents=rev - exp)
            roi = ((rev - exp) * 10000) // inv["amount_cents"]
        elif inv["target_agent_id"]:
            missions = self.db.one(
                "SELECT COUNT(*) n, SUM(status='completed') ok FROM missions WHERE agent_id=?", (inv["target_agent_id"],))
            result.update(missions=missions["n"], missions_completed=missions["ok"] or 0)
            roi = None
        else:
            roi = None
        with self.db.transaction():
            self.db.conn.execute(
                "UPDATE investments SET status='evaluated', measured_result_json=?, roi_bp=?, evaluated_at=? WHERE id=?",
                (dumps(result), roi, self.db.now(), investment_id))
        result["roi_bp"] = roi
        return result
