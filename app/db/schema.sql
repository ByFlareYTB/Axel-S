-- =====================================================================
-- CLAUDE ENTREPRENEUR V3 — schéma SQLite (version 1)
-- Conventions :
--   * montants en CENTIMES entiers (INTEGER) ; coûts IA en micro-USD entiers
--   * identifiants TEXT préfixés (portables vers PostgreSQL)
--   * dates TEXT ISO-8601 UTC
--   * comptabilité en partie double : ligne > 0 = débit, ligne < 0 = crédit
--   * les tables financières et d'audit sont IMMUABLES (triggers)
-- Migration PostgreSQL : voir audit/ARCHITECTURE.md §Migration.
-- =====================================================================

CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TRIGGER IF NOT EXISTS meta_env_immutable BEFORE UPDATE ON meta
WHEN OLD.key = 'environment'
BEGIN SELECT RAISE(ABORT, 'environment_is_immutable'); END;
CREATE TRIGGER IF NOT EXISTS meta_env_no_delete BEFORE DELETE ON meta
WHEN OLD.key = 'environment'
BEGIN SELECT RAISE(ABORT, 'environment_is_immutable'); END;

CREATE TABLE IF NOT EXISTS system_state (
    key        TEXT PRIMARY KEY,
    value      TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    updated_by TEXT NOT NULL
);

-- ------------------------------------------------------------------ projets
CREATE TABLE IF NOT EXISTS projects (
    id            TEXT PRIMARY KEY,
    name          TEXT NOT NULL UNIQUE,
    activity      TEXT NOT NULL,
    description   TEXT NOT NULL DEFAULT '',
    stage         TEXT NOT NULL DEFAULT 'experiment' CHECK (stage IN ('experiment','active')),
    status        TEXT NOT NULL CHECK (status IN ('active','suspended','closed')),
    lead_agent_id TEXT,
    created_by    TEXT NOT NULL,
    justification TEXT NOT NULL,
    kpis          TEXT NOT NULL DEFAULT '{}',
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL,
    closed_at     TEXT
);
CREATE TRIGGER IF NOT EXISTS projects_closed_is_final
BEFORE UPDATE OF status ON projects
WHEN OLD.status = 'closed' AND NEW.status != 'closed'
BEGIN SELECT RAISE(ABORT, 'project_closed_is_final'); END;

-- ------------------------------------------------------- plan comptable
CREATE TABLE IF NOT EXISTS accounts (
    code           TEXT PRIMARY KEY,
    name           TEXT NOT NULL,
    type           TEXT NOT NULL CHECK (type IN ('asset','liability','equity','revenue','expense')),
    currency       TEXT NOT NULL DEFAULT 'USD',
    project_id     TEXT REFERENCES projects(id),
    protected      INTEGER NOT NULL DEFAULT 0 CHECK (protected IN (0,1)),
    allow_negative INTEGER NOT NULL DEFAULT 0 CHECK (allow_negative IN (0,1)),
    created_at     TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS accounts_no_delete BEFORE DELETE ON accounts
BEGIN SELECT RAISE(ABORT, 'accounts_are_immutable'); END;
CREATE TRIGGER IF NOT EXISTS accounts_no_update BEFORE UPDATE ON accounts
BEGIN SELECT RAISE(ABORT, 'accounts_are_immutable'); END;
-- Aucune dette : un compte d'actif ne peut jamais être créé avec allow_negative = 1
CREATE TRIGGER IF NOT EXISTS accounts_no_debt BEFORE INSERT ON accounts
WHEN NEW.type = 'asset' AND NEW.allow_negative = 1
BEGIN SELECT RAISE(ABORT, 'debt_forbidden'); END;

-- --------------------------------------------------- journal comptable
CREATE TABLE IF NOT EXISTS journal_entries (
    id                TEXT PRIMARY KEY,
    seq               INTEGER NOT NULL UNIQUE,
    created_at        TEXT NOT NULL,
    effective_date    TEXT NOT NULL,
    kind              TEXT NOT NULL CHECK (kind IN (
                        'capital','allocation','expense','api_usage','revenue','refund',
                        'fee','investment','profit_allocation','transfer','reversal')),
    category          TEXT NOT NULL,
    description       TEXT NOT NULL,
    amount_cents      INTEGER NOT NULL CHECK (amount_cents > 0),
    currency          TEXT NOT NULL,
    project_id        TEXT REFERENCES projects(id),
    agent_id          TEXT,
    mission_id        TEXT,
    origin            TEXT NOT NULL,
    status            TEXT NOT NULL CHECK (status IN ('posted','simulated')),
    external_ref      TEXT,
    idempotency_key   TEXT NOT NULL UNIQUE,
    reverses_entry_id TEXT REFERENCES journal_entries(id),
    approval_id       TEXT,
    environment       TEXT NOT NULL,
    prev_hash         TEXT NOT NULL,
    hash              TEXT NOT NULL UNIQUE
);
CREATE INDEX IF NOT EXISTS idx_je_date ON journal_entries(effective_date);
CREATE INDEX IF NOT EXISTS idx_je_project ON journal_entries(project_id);
CREATE INDEX IF NOT EXISTS idx_je_agent ON journal_entries(agent_id);

CREATE TABLE IF NOT EXISTS ledger_lines (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    entry_id     TEXT NOT NULL REFERENCES journal_entries(id) DEFERRABLE INITIALLY DEFERRED,
    account_code TEXT NOT NULL REFERENCES accounts(code),
    amount_cents INTEGER NOT NULL CHECK (amount_cents != 0)
);
CREATE INDEX IF NOT EXISTS idx_ll_account ON ledger_lines(account_code);
CREATE INDEX IF NOT EXISTS idx_ll_entry ON ledger_lines(entry_id);

-- Immuabilité
CREATE TRIGGER IF NOT EXISTS je_no_update BEFORE UPDATE ON journal_entries
BEGIN SELECT RAISE(ABORT, 'journal_is_immutable'); END;
CREATE TRIGGER IF NOT EXISTS je_no_delete BEFORE DELETE ON journal_entries
BEGIN SELECT RAISE(ABORT, 'journal_is_immutable'); END;
CREATE TRIGGER IF NOT EXISTS ll_no_update BEFORE UPDATE ON ledger_lines
BEGIN SELECT RAISE(ABORT, 'journal_is_immutable'); END;
CREATE TRIGGER IF NOT EXISTS ll_no_delete BEFORE DELETE ON ledger_lines
BEGIN SELECT RAISE(ABORT, 'journal_is_immutable'); END;

-- Séparation des environnements : une écriture doit appartenir à l'environnement de la base
CREATE TRIGGER IF NOT EXISTS je_environment BEFORE INSERT ON journal_entries
WHEN NEW.environment != (SELECT value FROM meta WHERE key = 'environment')
BEGIN SELECT RAISE(ABORT, 'environment_mismatch'); END;
-- Aucune transaction simulée dans la base réelle
CREATE TRIGGER IF NOT EXISTS je_no_simulation_in_live BEFORE INSERT ON journal_entries
WHEN (SELECT value FROM meta WHERE key = 'environment') = 'live'
     AND (NEW.status = 'simulated' OR NEW.origin = 'simulation')
BEGIN SELECT RAISE(ABORT, 'simulation_forbidden_in_live'); END;

-- Partie double : écriture équilibrée, au moins deux lignes, montant = total des débits
CREATE TRIGGER IF NOT EXISTS je_balanced AFTER INSERT ON journal_entries
WHEN (SELECT COUNT(*) FROM ledger_lines WHERE entry_id = NEW.id) < 2
  OR (SELECT SUM(amount_cents) FROM ledger_lines WHERE entry_id = NEW.id) != 0
  OR (SELECT SUM(amount_cents) FROM ledger_lines WHERE entry_id = NEW.id AND amount_cents > 0) != NEW.amount_cents
BEGIN SELECT RAISE(ABORT, 'unbalanced_entry'); END;

-- Capital : seul le propriétaire (ou la genèse unique) peut créditer les capitaux propres
CREATE TRIGGER IF NOT EXISTS je_equity_guard AFTER INSERT ON journal_entries
WHEN EXISTS (SELECT 1 FROM ledger_lines l JOIN accounts a ON a.code = l.account_code
             WHERE l.entry_id = NEW.id AND a.type = 'equity')
     AND (NEW.kind NOT IN ('capital','reversal') OR NEW.origin NOT IN ('genesis','owner'))
BEGIN SELECT RAISE(ABORT, 'capital_change_requires_owner'); END;
CREATE TRIGGER IF NOT EXISTS je_single_genesis AFTER INSERT ON journal_entries
WHEN NEW.origin = 'genesis' AND (
     EXISTS (SELECT 1 FROM meta WHERE key = 'initialized_at')
  OR (NEW.kind = 'capital' AND (SELECT COUNT(*) FROM journal_entries WHERE origin = 'genesis' AND kind = 'capital') > 1))
BEGIN SELECT RAISE(ABORT, 'genesis_already_done'); END;

-- Revenus : jamais créés par un agent (propriétaire en réel, moteur de simulation sinon)
CREATE TRIGGER IF NOT EXISTS je_revenue_origin AFTER INSERT ON journal_entries
WHEN NEW.kind = 'revenue' AND NEW.origin NOT IN ('owner','simulation')
BEGIN SELECT RAISE(ABORT, 'revenue_requires_owner_or_simulation'); END;
-- Une écriture de revenu doit créditer un compte de revenu
CREATE TRIGGER IF NOT EXISTS je_revenue_shape AFTER INSERT ON journal_entries
WHEN NEW.kind = 'revenue' AND NOT EXISTS (
     SELECT 1 FROM ledger_lines l JOIN accounts a ON a.code = l.account_code
     WHERE l.entry_id = NEW.id AND a.type = 'revenue' AND l.amount_cents < 0)
BEGIN SELECT RAISE(ABORT, 'revenue_entry_must_credit_revenue'); END;
-- Un transfert interne / investissement / allocation ne touche JAMAIS un compte de revenu
CREATE TRIGGER IF NOT EXISTS je_internal_not_revenue AFTER INSERT ON journal_entries
WHEN NEW.kind IN ('allocation','investment','profit_allocation','transfer') AND EXISTS (
     SELECT 1 FROM ledger_lines l JOIN accounts a ON a.code = l.account_code
     WHERE l.entry_id = NEW.id AND a.type IN ('revenue','expense','equity'))
BEGIN SELECT RAISE(ABORT, 'internal_transfer_cannot_touch_pnl'); END;

-- Réserve protégée : seul le propriétaire peut en sortir des fonds
CREATE TRIGGER IF NOT EXISTS je_protected_reserve AFTER INSERT ON journal_entries
WHEN NEW.origin != 'owner' AND EXISTS (
     SELECT 1 FROM ledger_lines l JOIN accounts a ON a.code = l.account_code
     WHERE l.entry_id = NEW.id AND a.protected = 1 AND l.amount_cents < 0)
BEGIN SELECT RAISE(ABORT, 'protected_reserve'); END;

-- Aucune dette : un compte d'actif ne peut jamais devenir négatif
CREATE TRIGGER IF NOT EXISTS ll_no_negative_asset AFTER INSERT ON ledger_lines
WHEN NEW.amount_cents < 0
 AND (SELECT type FROM accounts WHERE code = NEW.account_code) = 'asset'
 AND (SELECT allow_negative FROM accounts WHERE code = NEW.account_code) = 0
 AND (SELECT SUM(amount_cents) FROM ledger_lines WHERE account_code = NEW.account_code) < 0
BEGIN SELECT RAISE(ABORT, 'negative_balance_forbidden'); END;

-- ------------------------------------------- engagements (budgets engagés)
CREATE TABLE IF NOT EXISTS budget_holds (
    id                  TEXT PRIMARY KEY,
    account_code        TEXT NOT NULL REFERENCES accounts(code),
    amount_cents        INTEGER NOT NULL CHECK (amount_cents > 0),
    purpose             TEXT NOT NULL CHECK (purpose IN ('api_call','payment_pending')),
    agent_id            TEXT,
    mission_id          TEXT,
    project_id          TEXT,
    approval_id         TEXT,
    status              TEXT NOT NULL CHECK (status IN ('active','settled','released','unreconciled')),
    effective_date      TEXT NOT NULL,
    created_at          TEXT NOT NULL,
    closed_at           TEXT,
    settlement_entry_id TEXT,
    note                TEXT
);
CREATE INDEX IF NOT EXISTS idx_holds_status ON budget_holds(status);
CREATE TRIGGER IF NOT EXISTS holds_no_delete BEFORE DELETE ON budget_holds
BEGIN SELECT RAISE(ABORT, 'holds_are_immutable'); END;
CREATE TRIGGER IF NOT EXISTS holds_amount_immutable BEFORE UPDATE ON budget_holds
WHEN NEW.amount_cents != OLD.amount_cents OR NEW.account_code != OLD.account_code
  OR NEW.id != OLD.id OR NEW.created_at != OLD.created_at
  OR OLD.status IN ('settled','released')
BEGIN SELECT RAISE(ABORT, 'hold_update_forbidden'); END;

-- --------------------------------------------- consommation API (micro-USD)
CREATE TABLE IF NOT EXISTS api_usage (
    id                          TEXT PRIMARY KEY,
    created_at                  TEXT NOT NULL,
    effective_date              TEXT NOT NULL,
    agent_id                    TEXT NOT NULL,
    mission_id                  TEXT,
    model                       TEXT NOT NULL,
    request_id                  TEXT,
    simulated                   INTEGER NOT NULL CHECK (simulated IN (0,1)),
    input_tokens                INTEGER NOT NULL DEFAULT 0,
    output_tokens               INTEGER NOT NULL DEFAULT 0,
    cache_creation_input_tokens INTEGER NOT NULL DEFAULT 0,
    cache_read_input_tokens     INTEGER NOT NULL DEFAULT 0,
    web_search_requests         INTEGER NOT NULL DEFAULT 0,
    cost_micro_usd              INTEGER NOT NULL CHECK (cost_micro_usd >= 0),
    pricing_note                TEXT,
    stop_reason                 TEXT,
    hold_id                     TEXT,
    ledger_entry_id             TEXT,
    environment                 TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_usage_agent ON api_usage(agent_id);
CREATE TRIGGER IF NOT EXISTS usage_no_update BEFORE UPDATE ON api_usage
BEGIN SELECT RAISE(ABORT, 'api_usage_is_immutable'); END;
CREATE TRIGGER IF NOT EXISTS usage_no_delete BEFORE DELETE ON api_usage
BEGIN SELECT RAISE(ABORT, 'api_usage_is_immutable'); END;

-- ------------------------------------------------- autorisations humaines
CREATE TABLE IF NOT EXISTS approvals (
    id            TEXT PRIMARY KEY,
    kind          TEXT NOT NULL CHECK (kind IN (
                    'real_payment','refund','contract','ownership_change','legal_commitment',
                    'limit_change','agent_budget_increase','policy_change','exceptional_spend',
                    'capital_injection','reserve_withdrawal','outreach_send','product_publication',
                    'proposal_send','other')),
    payload       TEXT NOT NULL,
    amount_cents  INTEGER,
    project_id    TEXT,
    requested_by  TEXT NOT NULL,
    reason        TEXT NOT NULL,
    status        TEXT NOT NULL CHECK (status IN ('pending','approved','rejected','consumed','expired')),
    created_at    TEXT NOT NULL,
    decided_at    TEXT,
    decided_by    TEXT,
    decision_note TEXT,
    consumed_at   TEXT
);
-- Seul le propriétaire peut approuver ou rejeter
CREATE TRIGGER IF NOT EXISTS approvals_owner_only BEFORE UPDATE OF status ON approvals
WHEN NEW.status IN ('approved','rejected') AND (NEW.decided_by IS NULL OR NEW.decided_by != 'owner')
BEGIN SELECT RAISE(ABORT, 'approval_requires_owner'); END;
CREATE TRIGGER IF NOT EXISTS approvals_transitions BEFORE UPDATE OF status ON approvals
WHEN NOT ((OLD.status = 'pending' AND NEW.status IN ('approved','rejected','expired'))
       OR (OLD.status = 'approved' AND NEW.status IN ('consumed','expired'))
       OR OLD.status = NEW.status)
BEGIN SELECT RAISE(ABORT, 'invalid_approval_transition'); END;
CREATE TRIGGER IF NOT EXISTS approvals_payload_immutable BEFORE UPDATE ON approvals
WHEN NEW.payload != OLD.payload OR NEW.kind != OLD.kind OR COALESCE(NEW.amount_cents,-1) != COALESCE(OLD.amount_cents,-1)
  OR NEW.requested_by != OLD.requested_by
BEGIN SELECT RAISE(ABORT, 'approval_payload_immutable'); END;
CREATE TRIGGER IF NOT EXISTS approvals_no_delete BEFORE DELETE ON approvals
BEGIN SELECT RAISE(ABORT, 'approvals_are_immutable'); END;

-- --------------------------------------------------------------- agents
CREATE TABLE IF NOT EXISTS agents (
    id               TEXT PRIMARY KEY,
    name             TEXT NOT NULL UNIQUE,
    role             TEXT NOT NULL,
    title            TEXT NOT NULL,
    mission          TEXT NOT NULL,
    prompt_file      TEXT NOT NULL,
    prompt_sha256    TEXT NOT NULL,
    custom_prompt    TEXT,
    status           TEXT NOT NULL CHECK (status IN ('active','suspended','terminated')),
    model            TEXT,
    effort           TEXT,
    max_tokens       INTEGER,
    budget_cap_cents INTEGER NOT NULL CHECK (budget_cap_cents >= 0),
    memory_scope     TEXT NOT NULL DEFAULT 'private' CHECK (memory_scope IN ('private','shared')),
    objectives       TEXT NOT NULL DEFAULT '[]',
    created_by       TEXT NOT NULL,
    parent_agent_id  TEXT,
    updated_by       TEXT NOT NULL,
    created_at       TEXT NOT NULL,
    updated_at       TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS agents_terminated_final BEFORE UPDATE OF status ON agents
WHEN OLD.status = 'terminated' AND NEW.status != 'terminated'
BEGIN SELECT RAISE(ABORT, 'agent_terminated_is_final'); END;
-- Aucune hausse de plafond sans le propriétaire
CREATE TRIGGER IF NOT EXISTS agents_cap_increase_owner_only BEFORE UPDATE OF budget_cap_cents ON agents
WHEN NEW.budget_cap_cents > OLD.budget_cap_cents AND NEW.updated_by != 'owner'
BEGIN SELECT RAISE(ABORT, 'agent_budget_increase_requires_owner'); END;
-- Un agent ne modifie jamais son propre enregistrement
CREATE TRIGGER IF NOT EXISTS agents_no_self_update BEFORE UPDATE ON agents
WHEN NEW.updated_by = OLD.id
BEGIN SELECT RAISE(ABORT, 'agent_cannot_modify_itself'); END;
CREATE TRIGGER IF NOT EXISTS agents_no_delete BEFORE DELETE ON agents
BEGIN SELECT RAISE(ABORT, 'agents_are_never_deleted'); END;

CREATE TABLE IF NOT EXISTS agent_permissions (
    agent_id   TEXT NOT NULL REFERENCES agents(id),
    permission TEXT NOT NULL,
    granted_by TEXT NOT NULL,
    granted_at TEXT NOT NULL,
    PRIMARY KEY (agent_id, permission)
);
CREATE TRIGGER IF NOT EXISTS perms_no_self_grant BEFORE INSERT ON agent_permissions
WHEN NEW.granted_by = NEW.agent_id
BEGIN SELECT RAISE(ABORT, 'agent_cannot_grant_itself'); END;
CREATE TRIGGER IF NOT EXISTS perms_no_update BEFORE UPDATE ON agent_permissions
BEGIN SELECT RAISE(ABORT, 'permissions_update_forbidden'); END;

CREATE TABLE IF NOT EXISTS agent_events (
    id         TEXT PRIMARY KEY,
    agent_id   TEXT NOT NULL,
    event      TEXT NOT NULL,
    actor      TEXT NOT NULL,
    details    TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);

-- ------------------------------------------------------ cycles & missions
CREATE TABLE IF NOT EXISTS runs (
    id          TEXT PRIMARY KEY,
    objective   TEXT NOT NULL,
    llm_mode    TEXT NOT NULL,
    status      TEXT NOT NULL CHECK (status IN ('running','completed','failed','interrupted','stopped')),
    summary     TEXT,
    started_at  TEXT NOT NULL,
    finished_at TEXT
);

CREATE TABLE IF NOT EXISTS missions (
    id                TEXT PRIMARY KEY,
    run_id            TEXT,
    agent_id          TEXT NOT NULL REFERENCES agents(id),
    parent_mission_id TEXT,
    requested_by      TEXT NOT NULL,
    title             TEXT NOT NULL,
    instructions      TEXT NOT NULL,
    project_id        TEXT,
    depth             INTEGER NOT NULL DEFAULT 0,
    status            TEXT NOT NULL CHECK (status IN ('running','completed','failed','refused','interrupted')),
    result_json       TEXT,
    summary           TEXT,
    error             TEXT,
    iterations        INTEGER NOT NULL DEFAULT 0,
    api_calls         INTEGER NOT NULL DEFAULT 0,
    input_tokens      INTEGER NOT NULL DEFAULT 0,
    output_tokens     INTEGER NOT NULL DEFAULT 0,
    cost_micro_usd    INTEGER NOT NULL DEFAULT 0,
    created_at        TEXT NOT NULL,
    finished_at       TEXT
);
CREATE INDEX IF NOT EXISTS idx_missions_agent ON missions(agent_id);
-- Une mission terminée ne peut plus être modifiée
CREATE TRIGGER IF NOT EXISTS missions_final BEFORE UPDATE ON missions
WHEN OLD.status IN ('completed','failed','refused','interrupted')
BEGIN SELECT RAISE(ABORT, 'mission_is_final'); END;
CREATE TRIGGER IF NOT EXISTS missions_no_delete BEFORE DELETE ON missions
BEGIN SELECT RAISE(ABORT, 'missions_are_immutable'); END;

CREATE TABLE IF NOT EXISTS tool_calls (
    id          TEXT PRIMARY KEY,
    mission_id  TEXT NOT NULL,
    agent_id    TEXT NOT NULL,
    tool_name   TEXT NOT NULL,
    input_json  TEXT NOT NULL,
    output_json TEXT,
    status      TEXT NOT NULL CHECK (status IN ('ok','error','denied')),
    error       TEXT,
    created_at  TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS tool_calls_no_update BEFORE UPDATE ON tool_calls
BEGIN SELECT RAISE(ABORT, 'tool_calls_are_immutable'); END;
CREATE TRIGGER IF NOT EXISTS tool_calls_no_delete BEFORE DELETE ON tool_calls
BEGIN SELECT RAISE(ABORT, 'tool_calls_are_immutable'); END;

-- ------------------------------------------------------ décisions & mémoire
CREATE TABLE IF NOT EXISTS decisions (
    id            TEXT PRIMARY KEY,
    actor         TEXT NOT NULL,
    decision_type TEXT NOT NULL,
    subject_type  TEXT,
    subject_id    TEXT,
    summary       TEXT NOT NULL,
    justification TEXT NOT NULL,
    data          TEXT NOT NULL DEFAULT '{}',
    mission_id    TEXT,
    created_at    TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS decisions_no_update BEFORE UPDATE ON decisions
BEGIN SELECT RAISE(ABORT, 'decisions_are_immutable'); END;
CREATE TRIGGER IF NOT EXISTS decisions_no_delete BEFORE DELETE ON decisions
BEGIN SELECT RAISE(ABORT, 'decisions_are_immutable'); END;

CREATE TABLE IF NOT EXISTS memories (
    id                TEXT PRIMARY KEY,
    agent_id          TEXT,
    project_id        TEXT,
    kind              TEXT NOT NULL CHECK (kind IN (
                        'decision','mission','result','strategy','project','agent','client',
                        'transaction','error','learning','objective')),
    content           TEXT NOT NULL,
    tags              TEXT NOT NULL DEFAULT '',
    importance        INTEGER NOT NULL DEFAULT 3 CHECK (importance BETWEEN 1 AND 5),
    source_mission_id TEXT,
    created_by        TEXT NOT NULL,
    created_at        TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_memories_agent ON memories(agent_id);

-- ---------------------------------------------------------- réinvestissement
CREATE TABLE IF NOT EXISTS reinvestment_policies (
    id             TEXT PRIMARY KEY,
    version        INTEGER NOT NULL UNIQUE,
    growth_bp      INTEGER NOT NULL CHECK (growth_bp >= 0),
    new_ventures_bp INTEGER NOT NULL CHECK (new_ventures_bp >= 0),
    agents_bp      INTEGER NOT NULL CHECK (agents_bp >= 0),
    reserve_bp     INTEGER NOT NULL CHECK (reserve_bp >= 0),
    approved_by    TEXT NOT NULL,
    approval_id    TEXT,
    created_at     TEXT NOT NULL,
    CHECK (growth_bp + new_ventures_bp + agents_bp + reserve_bp = 10000)
);
CREATE TRIGGER IF NOT EXISTS policies_no_update BEFORE UPDATE ON reinvestment_policies
BEGIN SELECT RAISE(ABORT, 'policies_are_immutable'); END;
CREATE TRIGGER IF NOT EXISTS policies_owner_only BEFORE INSERT ON reinvestment_policies
WHEN NEW.approved_by NOT IN ('owner','genesis')
BEGIN SELECT RAISE(ABORT, 'policy_change_requires_owner'); END;

CREATE TABLE IF NOT EXISTS profit_distributions (
    id                     TEXT PRIMARY KEY,
    created_at             TEXT NOT NULL,
    actor                  TEXT NOT NULL,
    policy_version         INTEGER NOT NULL,
    net_income_cents       INTEGER NOT NULL,
    previously_distributed INTEGER NOT NULL,
    distributable_cents    INTEGER NOT NULL CHECK (distributable_cents >= 0),
    distributed_cents      INTEGER NOT NULL CHECK (distributed_cents >= 0),
    growth_cents           INTEGER NOT NULL,
    new_ventures_cents     INTEGER NOT NULL,
    agents_cents           INTEGER NOT NULL,
    reserve_cents          INTEGER NOT NULL,
    entry_ids              TEXT NOT NULL,
    CHECK (distributed_cents <= distributable_cents),
    CHECK (growth_cents + new_ventures_cents + agents_cents + reserve_cents = distributed_cents)
);
CREATE TRIGGER IF NOT EXISTS distributions_no_update BEFORE UPDATE ON profit_distributions
BEGIN SELECT RAISE(ABORT, 'distributions_are_immutable'); END;

CREATE TABLE IF NOT EXISTS investments (
    id                        TEXT PRIMARY KEY,
    kind                      TEXT NOT NULL CHECK (kind IN ('project_growth','new_venture','agent_recruitment')),
    source_project_id         TEXT,
    target_project_id         TEXT,
    target_agent_id           TEXT,
    source_fund               TEXT NOT NULL,
    amount_cents              INTEGER NOT NULL CHECK (amount_cents > 0),
    justification             TEXT NOT NULL CHECK (length(justification) >= 10),
    economic_objective        TEXT NOT NULL CHECK (length(economic_objective) >= 5),
    scenario_pessimistic_cents INTEGER NOT NULL,
    scenario_realistic_cents  INTEGER NOT NULL,
    scenario_optimistic_cents INTEGER NOT NULL,
    scenarios_detail          TEXT NOT NULL,
    payback_months            REAL NOT NULL CHECK (payback_months > 0),
    status                    TEXT NOT NULL CHECK (status IN ('proposed','approved','rejected','executed','evaluated','cancelled','failed')),
    proposed_by               TEXT NOT NULL,
    decided_by                TEXT,
    decision_note             TEXT,
    executed_entry_id         TEXT,
    baseline_json             TEXT,
    measured_result_json      TEXT,
    roi_bp                    INTEGER,
    details                   TEXT NOT NULL DEFAULT '{}',
    created_at                TEXT NOT NULL,
    decided_at                TEXT,
    executed_at               TEXT,
    evaluated_at              TEXT,
    CHECK (scenario_pessimistic_cents <= scenario_realistic_cents AND scenario_realistic_cents <= scenario_optimistic_cents)
);
CREATE TRIGGER IF NOT EXISTS investments_core_immutable BEFORE UPDATE ON investments
WHEN NEW.amount_cents != OLD.amount_cents OR NEW.kind != OLD.kind OR NEW.source_fund != OLD.source_fund
  OR NEW.justification != OLD.justification OR NEW.proposed_by != OLD.proposed_by
BEGIN SELECT RAISE(ABORT, 'investment_core_immutable'); END;

-- ------------------------------------------------------------- commerce
CREATE TABLE IF NOT EXISTS opportunities (
    id                       TEXT PRIMARY KEY,
    title                    TEXT NOT NULL,
    description              TEXT NOT NULL,
    market                   TEXT NOT NULL,
    target_customer          TEXT NOT NULL,
    evidence                 TEXT NOT NULL DEFAULT '[]',
    sources                  TEXT NOT NULL DEFAULT '[]',
    score                    INTEGER NOT NULL CHECK (score BETWEEN 0 AND 100),
    estimated_revenue_cents  INTEGER NOT NULL DEFAULT 0,
    estimated_cost_cents     INTEGER NOT NULL DEFAULT 0,
    status                   TEXT NOT NULL DEFAULT 'identified',
    created_by               TEXT NOT NULL,
    created_at               TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS competitors (
    id             TEXT PRIMARY KEY,
    opportunity_id TEXT,
    name           TEXT NOT NULL,
    url            TEXT,
    pricing        TEXT,
    strengths      TEXT,
    weaknesses     TEXT,
    created_by     TEXT NOT NULL,
    created_at     TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS offers (
    id          TEXT PRIMARY KEY,
    project_id  TEXT NOT NULL REFERENCES projects(id),
    name        TEXT NOT NULL,
    description TEXT NOT NULL,
    price_cents INTEGER NOT NULL CHECK (price_cents >= 0),
    currency    TEXT NOT NULL,
    billing     TEXT NOT NULL CHECK (billing IN ('one_time','monthly','yearly')),
    status      TEXT NOT NULL CHECK (status IN ('draft','pending_publication','published','published_simulated','retired')),
    approval_id TEXT,
    created_by  TEXT NOT NULL,
    created_at  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS contacts (
    id                 TEXT PRIMARY KEY,
    project_id         TEXT,
    organization       TEXT NOT NULL,
    contact_name       TEXT,
    role_title         TEXT,
    email              TEXT,
    source_url         TEXT NOT NULL,
    source_description TEXT NOT NULL,
    contact_type       TEXT NOT NULL CHECK (contact_type IN ('b2b','b2c')),
    lawful_basis       TEXT NOT NULL CHECK (lawful_basis IN ('legitimate_interest_b2b','consent')),
    consent_status     TEXT NOT NULL CHECK (consent_status IN ('none','granted','withdrawn')),
    opted_out          INTEGER NOT NULL DEFAULT 0 CHECK (opted_out IN (0,1)),
    created_by         TEXT NOT NULL,
    created_at         TEXT NOT NULL,
    notes              TEXT
);
CREATE TABLE IF NOT EXISTS outreach_messages (
    id          TEXT PRIMARY KEY,
    contact_id  TEXT NOT NULL REFERENCES contacts(id),
    project_id  TEXT,
    channel     TEXT NOT NULL CHECK (channel IN ('email','linkedin','other')),
    subject     TEXT NOT NULL,
    body        TEXT NOT NULL,
    status      TEXT NOT NULL CHECK (status IN ('draft','pending_approval','approved','sent_simulated','rejected')),
    approval_id TEXT,
    created_by  TEXT NOT NULL,
    created_at  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS commercial_proposals (
    id           TEXT PRIMARY KEY,
    project_id   TEXT NOT NULL,
    contact_id   TEXT,
    offer_id     TEXT,
    title        TEXT NOT NULL,
    content_path TEXT NOT NULL,
    amount_cents INTEGER NOT NULL CHECK (amount_cents >= 0),
    status       TEXT NOT NULL CHECK (status IN ('draft','pending_approval','sent','accepted','declined')),
    approval_id  TEXT,
    created_by   TEXT NOT NULL,
    created_at   TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS invoices (
    id            TEXT PRIMARY KEY,
    project_id    TEXT NOT NULL REFERENCES projects(id),
    contact_id    TEXT,
    offer_id      TEXT,
    description   TEXT NOT NULL,
    amount_cents  INTEGER NOT NULL CHECK (amount_cents > 0),
    currency      TEXT NOT NULL,
    status        TEXT NOT NULL CHECK (status IN ('draft','issued','paid','cancelled')),
    due_date      TEXT,
    paid_entry_id TEXT,
    external_ref  TEXT,
    created_by    TEXT NOT NULL,
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS invoices_amount_immutable BEFORE UPDATE ON invoices
WHEN NEW.amount_cents != OLD.amount_cents OR NEW.project_id != OLD.project_id OR OLD.status IN ('paid','cancelled')
BEGIN SELECT RAISE(ABORT, 'invoice_update_forbidden'); END;
CREATE TRIGGER IF NOT EXISTS invoices_paid_needs_entry BEFORE UPDATE OF status ON invoices
WHEN NEW.status = 'paid' AND (NEW.paid_entry_id IS NULL OR NOT EXISTS (
     SELECT 1 FROM journal_entries WHERE id = NEW.paid_entry_id AND kind = 'revenue'))
BEGIN SELECT RAISE(ABORT, 'invoice_paid_requires_revenue_entry'); END;

-- ------------------------------------------------------------- audit
CREATE TABLE IF NOT EXISTS audit_log (
    seq          INTEGER PRIMARY KEY AUTOINCREMENT,
    id           TEXT NOT NULL UNIQUE,
    created_at   TEXT NOT NULL,
    actor        TEXT NOT NULL,
    event_type   TEXT NOT NULL,
    severity     TEXT NOT NULL CHECK (severity IN ('info','warning','alert','critical')),
    subject_type TEXT,
    subject_id   TEXT,
    details      TEXT NOT NULL DEFAULT '{}',
    prev_hash    TEXT NOT NULL,
    hash         TEXT NOT NULL UNIQUE
);
CREATE INDEX IF NOT EXISTS idx_audit_event ON audit_log(event_type);
CREATE TRIGGER IF NOT EXISTS audit_no_update BEFORE UPDATE ON audit_log
BEGIN SELECT RAISE(ABORT, 'audit_log_is_append_only'); END;
CREATE TRIGGER IF NOT EXISTS audit_no_delete BEFORE DELETE ON audit_log
BEGIN SELECT RAISE(ABORT, 'audit_log_is_append_only'); END;

CREATE TABLE IF NOT EXISTS config_snapshots (
    id          TEXT PRIMARY KEY,
    file        TEXT NOT NULL,
    sha256      TEXT NOT NULL,
    content     TEXT NOT NULL,
    detected_at TEXT NOT NULL,
    changed_by  TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS config_snapshots_no_update BEFORE UPDATE ON config_snapshots
BEGIN SELECT RAISE(ABORT, 'config_snapshots_are_immutable'); END;
