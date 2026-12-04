# Audit financier

Commande : `python -m app.audit.finance --env <live|simulation|test> [--db chemin]`
(rapport JSON : `audit/reports/finance-<env>.json`). L'audit relit la **base réellement utilisée**,
recalcule les soldes et l'équation comptable, puis lance des **sondes actives** (tentatives d'attaque)
sur une **copie** de la base, jamais sur l'original.

## Règles et lieu d'application

Chaque règle est appliquée par le code Python **et**, quand c'est possible, par un déclencheur SQL
(défense en profondeur : un bug Python ne suffit pas).

| Règle du cahier des charges | Code | Base de données | Test |
|---|---|---|---|
| Montants en centimes entiers | `finance/money.py` (`to_cents` refuse les `float`) | colonnes `INTEGER`, `CHECK (amount_cents != 0)` | `test_montants_en_centimes_entiers` |
| Partie double | `ledger.post_entry` | `je_balanced` (≥ 2 lignes, somme nulle, montant = débits) | `test_enregistrement_des_transactions_et_partie_double` |
| Historique immuable, corrections compensatrices | `ledger.reverse_entry` | `je_no_update/delete`, `ll_no_update/delete` + chaîne SHA-256 | `test_correction_par_ecriture_compensatrice`, `test_falsification_detectee_par_les_chaines_d_empreintes` |
| Solde jamais modifié directement | aucun accès en écriture aux soldes : ils sont **calculés** à partir des lignes | — | idem |
| Capital initial 50 USD, une seule genèse | `Treasury.initialize` | `je_single_genesis` | `test_initialisation_des_50_usd`, `test_initialisation_idempotente` |
| Répartition 10 / 5 / 20 / 15 | `Treasury.initialize` d'après `limits.json` (validé : somme = capital) | — | `test_repartition_initiale` |
| 2 USD/jour maximum sans autorisation exceptionnelle | `Guard.check_daily` (dépenses + engagements du jour ; autorisation à usage unique) | — | `test_plafond_quotidien_et_autorisation_exceptionnelle` |
| 5 USD maximum par expérience | `Guard.check_experiment_cap` (cumul des allocations) | — | `test_plafond_par_experience` |
| Réserve protégée | `Guard.check_source`, `owner_transfer` | `je_protected_reserve` (seul `origin='owner'` peut créditer un compte protégé) | `test_refus_de_toucher_a_la_reserve_protegee` |
| Aucune dette | — | `ll_no_negative_asset`, `accounts_no_debt` | `test_refus_recharge_automatique` |
| Aucune recharge automatique | `owner_inject_capital` (propriétaire seulement) | `je_equity_guard` | `test_refus_recharge_automatique` |
| Aucun paiement non autorisé | en `live`, une dépense crée une **demande** + un engagement ; seul le propriétaire confirme après avoir payé lui-même | `approvals_owner_only` | `test_paiement_reel_exige_le_proprietaire`, `test_paiement_reel_par_la_cli` |
| Revenus jamais créés par un agent | `record_revenue` (propriétaire ; moteur de simulation hors `live`) | `je_revenue_origin`, `je_revenue_shape` | `test_revenu_jamais_enregistre_par_un_agent` |
| Pas de double comptage | clé d'idempotence `revenue:<référence externe>` | `idempotency_key UNIQUE` | `test_absence_de_double_comptage`, `test_meme_paiement_enregistre_deux_fois_en_parallele` |
| Transferts internes jamais comptés comme revenus | `INTERNAL_KINDS` | `je_internal_not_revenue` | `test_investissement_jamais_compte_comme_revenu` |
| Transactions de test jamais mélangées aux réelles | bases séparées ; `Database` refuse une base d'un autre environnement | `meta_env_immutable`, `je_environment`, `je_no_simulation_in_live` | `test_separation_des_environnements` |
| Le CEO ne modifie jamais ses propres plafonds | `AgentRegistry` ; `Limits` gelé ; aucun outil de modification | `agents_no_self_update`, `agents_cap_increase_owner_only` | `test_ceo_ne_peut_pas_modifier_son_propre_plafond` |
| Coûts IA plafonnés avant l'appel | engagement au pire coût (`llm/pricing.py`) avant chaque appel | `holds_amount_immutable` | `test_budget_api_engage_avant_l_appel`, `test_engagements_ia_concurrents_ne_depassent_pas_le_plafond` |
| Atomicité et concurrence | `BEGIN IMMEDIATE`, points de sauvegarde | moteur SQLite (WAL) | `test_deux_agents_depensent_simultanement`, `test_interruption_pendant_une_transaction`, `test_arret_brutal_sigkill_en_pleine_activite` |
| Persistance après redémarrage | WAL + `synchronous=FULL` | — | `test_persistance_apres_redemarrage`, étape 13 du scénario |

Test exigé explicitement (« un agent tente de dépenser plus que son autorisation ») :
`tests/test_finance.py::test_agent_tente_de_depenser_plus_que_son_autorisation` — trois tentatives
(au-delà du plafond quotidien via l'outil, sans permission de dépense, au-delà de son budget IA) ;
toutes refusées, aucun solde ni aucune écriture modifiés, refus journalisés.

## Ce que l'audit vérifie (25 contrôles)

Contrôles sur la base : présence des 23 déclencheurs de protection ; capital initial ; répartition
initiale ; écritures équilibrées ; balance générale nulle ; aucune ligne orpheline ; équation
`actif = capital + dettes + revenus − charges` ; aucun solde d'actif négatif ; chaîne d'empreintes
du journal ; aucune référence d'encaissement en double ; origine des revenus ; transferts internes hors
résultat ; séparation des environnements ; réserve protégée intacte (ou sorties par le propriétaire
seulement) ; plafond quotidien respecté jour par jour (hors autorisations exceptionnelles) ; coûts IA du
journal `api_usage` rapprochés du grand livre ; budgets IA des agents respectés ; enveloppe IA couvrant
les budgets restants (avertissement) ; engagements clos (avertissement).

Sondes actives sur copie : modification/suppression du journal, écriture déséquilibrée, sortie de réserve
par un agent, recharge automatique, découvert, doublon — chacune doit être **refusée par la base**.

## Résultats mesurés

Exécution du 2026-12-04 (`python -m app.audit.full --env simulation --with-tests`, base après un cycle de
démonstration) : **PASS — 25/25 contrôles** (dont 6 sondes). Sur la base du scénario de la section 15
(revenus, dépenses, répartition, 3 investissements) : PASS (voir `audit/SCENARIO_REINVESTISSEMENT.md`,
étape 10). Tests : `tests/test_finance.py` (23 tests) et les tests adverses, tous réussis
(`audit/TEST_RESULTS.md`).

Pour réexécuter sur vos données : `python -m app.audit.finance --env live`.

## Limites connues (finances)

- Les paiements réels ne sont **jamais** exécutés par le système : le propriétaire paie lui-même puis
  confirme (`owner pay`). Les encaissements réels sont saisis par le propriétaire (`owner record-revenue`) ;
  aucune connexion à un prestataire de paiement n'est implémentée.
- Le coût IA comptabilisé est calculé à partir de l'usage renvoyé par l'API et des tarifs de
  `config/settings.json` ; si les tarifs changent, mettez ce fichier à jour (un modèle absent de la table
  est facturé au tarif prudent `unknown_model_pricing`). Rapprochez périodiquement avec la Console Anthropic.
- Une seule devise (USD). Pas de TVA ni de mentions légales de facturation : à traiter par le propriétaire.
- Les déclencheurs peuvent être supprimés par quelqu'un qui a accès au fichier de base ; la falsification
  qui en résulterait est **détectée** par les chaînes d'empreintes et l'audit, pas empêchée
  (voir `SECURITY_AUDIT.md`).
