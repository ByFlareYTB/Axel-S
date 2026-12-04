# Architecture

## Principe directeur

**Le modèle propose, le code dispose.** Les agents IA (Claude) n'ont aucun accès direct à la base, aux
fichiers ou au réseau : ils n'agissent qu'en appelant des *outils* Python. Chaque outil relit la
permission de l'agent **en base**, valide son entrée (JSON Schema), puis passe par les services métier
(trésorerie, projets, réinvestissement) qui appliquent les règles. Les règles financières critiques sont
appliquées **une seconde fois par des déclencheurs SQLite**, si bien qu'un bug Python ne suffit pas à les
contourner. Les plafonds viennent de `config/limits.json`, fichier du propriétaire, chargé dans un objet
gelé ; aucun outil ne permet de les modifier.

```
                  propriétaire (CLI `owner`, tableau de bord en lecture seule)
                         │ autorisations, paiements réels, encaissements, plafonds
                         ▼
 ┌──────────────┐   run_cycle   ┌──────────────────────────── AgentRuntime ───────────────────────────┐
 │ orchestrator │──────────────▶│ contrôles (arrêt d'urgence, statut, profondeur, quotas)             │
 └──────────────┘               │ boucle bornée : ENGAGEMENT budgétaire → appel Claude → coût réel     │
                                │                 → outils demandés → … → submit_result (validé)       │
                                └───────────────┬──────────────────────────────────────────────────────┘
                                                │ ToolRegistry.execute (permission en base, schéma, journal)
                ┌───────────────────────────────┼───────────────────────────────────┐
                ▼                               ▼                                   ▼
        Treasury / Guard               ProjectService / ReinvestmentService   outils métier (RGPD, web, espace
        (plafonds, réserve,            (projets, répartition, investissements) de travail, offres, factures…)
         engagements, paiements)
                │
                ▼
        ledger.post_entry ──▶ SQLite : journal_entries + ledger_lines (partie double, chaîne SHA-256,
                               déclencheurs d'immuabilité et d'invariants), audit_log chaîné, approvals…
```

## Modules

| Module | Rôle |
|---|---|
| `app/db/connection.py` | Connexion SQLite par thread, `WAL` + `synchronous=FULL`, transactions `BEGIN IMMEDIATE` (verrou d'écriture pris **avant** les contrôles de solde) et points de sauvegarde imbriqués ; environnement inscrit dans `meta` et vérifié à chaque ouverture. |
| `app/db/schema.sql` | 29 tables et les déclencheurs d'invariants (immuabilité, partie double, réserve, revenus, capital, environnement, permissions, autorisations). |
| `app/finance/ledger.py` | Plan comptable, `post_entry` (écriture équilibrée, idempotente, chaînée), extourne, soldes, vérification de chaîne. |
| `app/finance/guard.py` | Garde-fous : plafond quotidien, plafond par expérience, plafond d'investissement, budgets IA d'agents, sources de fonds autorisées. |
| `app/finance/treasury.py` | Initialisation des 50 USD, dépenses (simulées ou en attente de paiement humain), paiements réels confirmés par le propriétaire, encaissements, remboursements, allocations, engagements IA (*holds*), rapprochements, synthèse. |
| `app/agents/registry.py` | Agents : identité, rôle, mission, prompt (empreinte SHA-256), statut, permissions, plafond IA ; création, suspension, arrêt, recrutement. |
| `app/agents/runtime.py` | Exécution d'une mission (voir ci-dessous). |
| `app/agents/prompts/` | Cadre commun + un prompt spécialisé par rôle (+ `generic.md` pour les recrues). |
| `app/orchestrator.py` | Un *cycle* = reprise après crash, sauvegarde, mission du CEO (qui délègue), bornée en missions et appels IA. |
| `app/llm/anthropic_client.py` | Client réel (SDK officiel `anthropic`, Messages API). `llm/mock.py` : clients simulés. `llm/pricing.py` : coûts et pire cas. |
| `app/tools/` | `base.py` (exécution sûre et journalisée), `core.py` (état, finances, projets, agents, réinvestissement, décisions, mémoire), `business.py` (outils métier), `catalog.py`. |
| `app/projects/`, `app/reinvestment/`, `app/memory/` | Portefeuille, politique et investissements, mémoire persistante. |
| `app/security/` | Journal d'audit chaîné, autorisations humaines, arrêt d'urgence, détection d'injection, validation (URL, chemins, e-mails), sauvegardes, surveillance de la configuration, reprise après crash, journalisation des refus. |
| `app/audit/` | Commandes d'audit (voir `audit/*_AUDIT.md`). |
| `app/dashboard/` | Serveur HTTP de la bibliothèque standard, lecture seule, gabarits Jinja2 échappés. |
| `app/simulation/scenario.py` | Scénario de la section 15 sur une base dédiée et une horloge simulée. |
| `app/cli.py` | Commandes générales et commandes du propriétaire. |

## Exécution d'une mission (`AgentRuntime.run_mission`)

1. **Contrôles préalables** : arrêt d'urgence, agent `active`, profondeur de délégation ≤ 2, quota de
   missions du cycle, client IA présent, client réel uniquement en `live` et client simulé jamais en `live`.
   Un refus crée une mission `refused` (traçabilité) sans aucun appel IA.
2. **Boucle bornée** (8 itérations max) ; à chaque itération :
   - borne supérieure des tokens d'entrée (comptage exact via l'API quand disponible, sinon 1 token ≤ 1 octet) ;
   - `max_tokens` réduit pour que le **pire coût** tienne dans `min(budget restant de l'agent, plafond
     quotidien restant, enveloppe IA disponible)` ; refus si moins de `min_max_tokens` ;
   - **engagement** (*hold*) du pire coût sur l'enveloppe IA **avant** l'appel ;
   - appel du modèle ; en cas d'échec, l'engagement est libéré (non facturé) ;
   - coût réel calculé depuis `usage` (y compris les itérations de repli serveur facturées à un autre
     modèle), comptabilisé, reliquat libéré ;
   - exécution des outils demandés ; les erreurs d'outil sont renvoyées au modèle, jamais propagées.
3. **Résultat** structuré via `submit_result` (validé par JSON Schema), persisté dans `missions` et en mémoire.
4. Toute exception est confinée : mission `failed` (ou `interrupted` pour l'arrêt d'urgence), engagements
   libérés, les autres missions et la comptabilité ne sont pas affectés.

### Pourquoi une boucle d'outils manuelle (Messages API) plutôt que Managed Agents ou le Tool Runner

Le cahier des charges exige un orchestrateur Python et un budget engagé **avant chaque appel** payant.
Une boucle manuelle permet d'insérer, entre deux appels, l'engagement budgétaire, la vérification de
l'arrêt d'urgence et du statut de l'agent, et la relecture des permissions en base locale. Les outils
s'exécutent dans le processus Python, contre la base SQLite locale.

### Paramètres de l'API

- Modèle par défaut `claude-opus-5-5`, `thinking: {"type": "adaptive"}`, `output_config.effort` (défaut `medium`).
- Repli serveur en cas de refus du modèle (bêta `server-side-fallback-2026-07-01`, `fallbacks: "default"`),
  désactivable (`"server_side_fallbacks": false` dans `config/settings.json`) ; non utilisé pour Haiku.
  L'engagement couvre alors **deux tentatives** au tarif le plus élevé des modèles de repli.
- Les blocs de réponse (y compris la réflexion) sont renvoyés tels quels au tour suivant.
- Recherche web : outil serveur `web_search_20260209` (`max_uses` borné), proposé uniquement avec le client réel
  et aux agents ayant `web.search`.
- Sans identifiants, le SDK lève une erreur à la requête : elle est convertie en `LLMNotConfigured` avec
  l'instruction `ant auth login` / `ANTHROPIC_API_KEY`.

## Données

Montants : **centimes entiers** (`INTEGER`) ; coûts IA en **micro-USD**, convertis en centimes par cumul
par agent arrondi au centime supérieur (jamais sous-évalué). Horodatage ISO 8601 UTC. Identifiants
préfixés aléatoires (`agt_`, `prj_`, `je_`…).

Tables (29) : `meta`, `system_state`, `projects`, `accounts`, `journal_entries`, `ledger_lines`,
`budget_holds`, `api_usage`, `approvals`, `agents`, `agent_permissions`, `agent_events`, `runs`,
`missions`, `tool_calls`, `decisions`, `memories`, `reinvestment_policies`, `profit_distributions`,
`investments`, `opportunities`, `competitors`, `offers`, `contacts`, `outreach_messages`,
`commercial_proposals`, `invoices`, `audit_log`, `config_snapshots`.

Plan comptable (actif = trésorerie découpée en sous-comptes) : `asset:cash:unallocated`,
`asset:cash:envelope:{ai,tools,experiments}`, `asset:cash:reserve:{protected,profit}` (protégés),
`asset:cash:fund:{growth,new_ventures,agents}`, `asset:cash:project:<id>`, `equity:capital`,
`revenue:sales`, `expense:{api,tools,infrastructure,marketing,fees,refunds,other}`.
Comptabilité de trésorerie : un revenu n'existe qu'à l'encaissement (une facture non payée n'est pas un revenu).

## Concurrence et pannes

- `BEGIN IMMEDIATE` sérialise les écritures : deux agents qui dépensent la même trésorerie ne peuvent
  pas lire le même solde puis écrire tous deux (testé avec des threads et une barrière).
- Une transaction interrompue (processus tué) est annulée par SQLite (testé avec `os._exit` en pleine
  écriture et `SIGKILL` en pleine activité).
- Au démarrage d'un cycle, `security/recovery.py` passe les missions `running` en `interrupted` et les
  engagements IA ouverts en `unreconciled` (ils continuent de bloquer le budget jusqu'au rapprochement par
  le propriétaire avec le coût réel de la Console Anthropic).

## Migration vers PostgreSQL

Le schéma est volontairement portable : types `TEXT`/`INTEGER`, clés textuelles, JSON stocké en `TEXT`.
Étapes :

1. Types : `INTEGER` → `BIGINT` pour les montants et micro-USD ; `TEXT` JSON → `JSONB` ; horodatages →
   `TIMESTAMPTZ` ; `AUTOINCREMENT` → `GENERATED ALWAYS AS IDENTITY`.
2. Déclencheurs : réécrire chaque `CREATE TRIGGER … RAISE(ABORT, 'code')` en fonction PL/pgSQL
   `RAISE EXCEPTION 'code'`. Les contrôles « après insertion » sur `journal_entries` qui lisent les
   lignes (partie double, revenus, réserve) doivent devenir des **déclencheurs de contrainte différés**
   (`CREATE CONSTRAINT TRIGGER … DEFERRABLE INITIALLY DEFERRED`) puisque les lignes sont insérées après l'en-tête.
3. Concurrence : remplacer `BEGIN IMMEDIATE` par `SERIALIZABLE` (avec relance sur échec de sérialisation)
   ou par `SELECT … FOR UPDATE` sur les comptes concernés ; `PRAGMA` → réglages serveur.
4. Droits : un rôle applicatif sans `UPDATE/DELETE` sur les tables de journal (renforce les déclencheurs).
5. Connexion : `Database` est la seule classe à adapter (`?` → `%s` avec psycopg) ; les services passent
   tous par elle.
6. Vérifier avec `python -m app.audit.full --with-tests` après migration (les audits relisent la base).
