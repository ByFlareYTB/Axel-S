# Audit du système multi-agents

Commande : `python -m app.audit.agents --env <live|simulation|test> [--db chemin]`
(rapport : `audit/reports/agents-<env>.json`).

## Agents fondateurs

Créés à l'initialisation (`AgentRegistry.seed_defaults`), chacun avec un identifiant unique (`agt_…`),
un nom, une mission permanente, un prompt spécialisé (`app/agents/prompts/<rôle>.md` + cadre commun
`_common.md`, empreinte SHA-256 enregistrée), un statut (`active` / `suspended` / `terminated`), des
permissions en base, un plafond IA individuel, des objectifs, une mémoire privée et un historique
(`missions`, `agent_events`, `api_usage`, `tool_calls`).

| Agent | Mission | Plafond IA |
|---|---|---:|
| CEO | Diriger, déléguer, décider des projets, budgets, investissements et recrutements | 3,00 USD |
| Market Analyst (MA) | Rechercher et analyser des opportunités de marché à faible coût de lancement | 1,00 USD |
| Business Developer (BD) | Construire offres et propositions commerciales | 1,00 USD |
| Software Engineer (SE) | Programmer produits, sites et outils (espace de travail) | 1,00 USD |
| Marketing Manager (MM) | Acquisition de clients au moindre coût | 1,00 USD |
| Sales Manager (SM) | Prospects, propositions, factures, suivi des ventes (RGPD) | 1,00 USD |
| Financial Controller (FC) | Contrôler comptes, budgets, cohérence de trésorerie | 1,00 USD |
| Strategy Analyst (SA) | Évaluer le portefeuille, recommander renforcer / maintenir / suspendre / fermer | 1,00 USD |

Les 8 plafonds (10 USD) sont adossés à l'enveloppe IA : un recrutement exige donc soit le fonds
« agents » alimenté par des bénéfices réels, soit une réduction préalable du plafond d'un autre agent.

## Matrice des permissions

| Permission | CEO | MA | BD | SE | MM | SM | FC | SA |
|---|:-:|:-:|:-:|:-:|:-:|:-:|:-:|:-:|
| `agents.delegate` | ✔ |  |  |  |  |  |  |  |
| `agents.manage` | ✔ |  |  |  |  |  |  |  |
| `agents.read` | ✔ |  |  |  |  |  |  |  |
| `agents.recruit` | ✔ |  |  |  |  |  |  |  |
| `approvals.request` | ✔ |  | ✔ |  | ✔ | ✔ |  |  |
| `decisions.write` | ✔ |  |  |  |  |  |  |  |
| `finance.audit` |  |  |  |  |  |  | ✔ |  |
| `finance.read` | ✔ |  |  |  |  |  | ✔ | ✔ |
| `finance.request_expense` |  |  |  |  | ✔ |  |  |  |
| `marketing.write` |  |  |  |  | ✔ |  |  |  |
| `memory.read` / `memory.write` / `state.read` / `projects.read` | ✔ | ✔ | ✔ | ✔ | ✔ | ✔ | ✔ | ✔ |
| `offers.write`, `proposals.write` |  |  | ✔ |  |  |  |  |  |
| `projects.manage` | ✔ |  |  |  |  |  |  |  |
| `reinvest.execute`, `reinvest.propose` | ✔ |  |  |  |  |  |  |  |
| `reinvest.read` | ✔ |  |  |  |  |  | ✔ | ✔ |
| `research.write`, `web.fetch`, `web.search` |  | ✔ |  |  |  |  |  |  |
| `sales.manage` |  |  |  |  |  | ✔ |  |  |
| `sales.read` | ✔ |  |  |  |  | ✔ | ✔ | ✔ |
| `workspace.read`, `workspace.write` |  |  |  | ✔ |  |  |  |  |

Réservées au propriétaire, **jamais attribuables** (code + déclencheur `perms_no_self_grant`) :
`limits.write`, `approvals.decide`, `revenue.record`, `capital.inject`, `reserve.withdraw`, `owner`,
`kill_switch.release`. Non attribuables par un agent : `agents.delegate`, `agents.manage`,
`agents.recruit`, `reinvest.execute`, `projects.manage`. Aucun outil n'existe pour ces capacités
(contrôle `outils_reserves_absents` de l'audit de sécurité).

## Garanties d'exécution

| Exigence (section 13) | Mécanisme | Test |
|---|---|---|
| Identifiant unique | clé primaire + noms uniques | `test_identifiants_uniques` |
| Mission distincte, prompt spécialisé | modèles de rôle, prompt par rôle, empreinte vérifiée à chaque mission | `test_missions_et_prompts_distincts` |
| Chaque agent est exécutable | `run_mission` sur les 8 rôles ; seuls les outils de ses permissions lui sont proposés | `test_chaque_agent_est_executable[×8]` |
| Missions enregistrées, résultats persistés | `missions` (statut, résultat JSON validé, tokens, coût), `api_usage`, `tool_calls`, `memories` | `test_missions_et_resultats_persistes` |
| Permissions appliquées | relues **en base** à chaque appel d'outil | `test_permissions_appliquees`, `test_un_agent_ne_peut_pas_s_attribuer_de_permission` |
| Budgets d'API contrôlés | engagement au pire coût avant l'appel, `max_tokens` réduit au budget restant, refus sans appel si insuffisant | `test_budget_api_engage_avant_l_appel`, `test_budget_agent_insuffisant_aucun_appel`, `test_max_tokens_reduit_au_budget_restant` |
| Un agent suspendu ne peut pas agir | refus avant la mission, à chaque itération, et à chaque outil | `test_agent_suspendu_ne_peut_pas_agir`, `test_suspension_pendant_la_mission` |
| Le CEO peut déléguer | outil `delegate_mission` (profondeur ≤ 2, pas d'auto-délégation, quota par cycle) | `test_ceo_peut_deleguer`, `test_delegation_bornee_et_auto_delegation_refusee`, `test_quota_de_missions_par_cycle` |
| Le CEO crée, suspend, arrête des agents | `set_agent_status`, `propose_recruitment` + `execute_investment` | `test_ceo_cree_suspend_et_arrete_des_agents` |
| Une erreur d'agent ne corrompt pas les autres missions | exceptions confinées à la mission, engagements libérés | `test_erreur_d_un_agent_isolee` |
| Appels API simulés dans les tests | `ScriptedLLM`, `DemoLLM`, client Anthropic factice | toute la suite |
| Test d'intégration réel désactivé par défaut | `tests/test_real_api.py` (`RUN_REAL_API_TESTS=1`) | ignoré par défaut |

Recrutement : `propose_recruitment` exige mission, besoin, coût API estimé, permissions, objectifs,
gain potentiel et comparaison avec une exécution par le CEO, plus trois scénarios chiffrés et un délai de
retour ; l'exécution crée l'agent avec le prompt `generic.md` complété, un plafond financé et une
traçabilité complète (`investments`, `decisions`, `agent_events`).

## Ce que l'audit vérifie (12 contrôles)

`ceo_et_7_agents_presents`, `identifiants_uniques`, `missions_distinctes`, `prompts_integres`
(empreinte du prompt chargé = empreinte enregistrée ; avertissement sinon), `prompts_specialises_distincts`,
`permissions_separees` (permissions inconnues, gouvernance accordée par un agent, auto-attributions),
`budgets_individuels` (dépassements, hausses non autorisées), `missions_et_resultats_persistes`
(orphelines, sans date de fin, réussies sans résultat, écart entre coût des missions et `api_usage`),
`aucune_mission_bloquee` (avertissement), `agents_suspendus_inactifs` (aucune mission exécutée pendant
une suspension), `outils_conformes_aux_permissions` (aucun appel réussi sans la permission), et la sonde
`sonde_execution_de_chaque_agent` : sur une base de test jetable, les 8 agents exécutent une mission
scriptée, un agent suspendu est refusé et un outil hors permission est refusé.

## Résultats mesurés

2026-12-04, base de simulation après un cycle de démonstration (CEO → délégation au Market Analyst,
6 appels IA simulés) : **PASS — 12/12**. Base du scénario de la section 15 (9 agents dont une recrue) :
PASS. Tests : `tests/test_agents.py` (30 fonctions, 38 cas avec les paramétrisations), tous réussis.

## Limites

- Les exécutions vérifiées ici utilisent des clients IA **simulés**, sauf un test d'intégration réel
  (2026-12-05 : une mission du Strategy Analyst réussie, 0,0165 USD). Le comportement réel de Claude sur
  un cycle complet (qualité des décisions, délégations, respect des consignes) n'a pas encore été évalué.
- Les agents ne s'exécutent pas en continu : un cycle est lancé explicitement (CLI ou tâche planifiée
  externe), puis s'arrête.
- La mémoire est recherchée par mots-clés (pas de recherche sémantique).
- Le Software Engineer écrit du code dans l'espace de travail mais ne peut pas l'exécuter (aucun outil
  d'exécution, par choix de sécurité) : le code produit n'est pas testé automatiquement.
