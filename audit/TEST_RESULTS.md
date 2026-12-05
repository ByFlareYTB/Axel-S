# Résultats des tests

> Fichier GÉNÉRÉ par `python scripts/run_tests.py` à partir du rapport JUnit de pytest.
> Ne pas éditer à la main : relancer la commande pour le mettre à jour.

- Exécution : 2026-12-05T12:40:32+00:00 (durée 30.3 s)
- Environnement : Python 3.13.18, SQLite 3.53.1, Linux-6.18.44-fc-v1252-x86_64-with-glibc2.39
- Commande : `python scripts/run_tests.py`
- **Total 153 — réussis 152, échoués 0, erreurs 0, ignorés 1**

Tous les appels IA de la suite sont SIMULÉS (clients scriptés ou factices) : aucun crédit n'est dépensé.
Le seul test qui appelle l'API réelle est ignoré par défaut (voir la dernière section).

## Synthèse par domaine

| Fichier | Domaine | Réussis | Échoués | Ignorés |
|---|---|---:|---:|---:|
| `tests/test_finance.py` | Section 14 — Trésorerie | 23 | 0 | 0 |
| `tests/test_agents.py` | Section 13 — Multi-agents | 38 | 0 | 0 |
| `tests/test_reinvestment.py` | Sections 6 et 15 — Réinvestissement et scénario | 16 | 0 | 0 |
| `tests/test_adversarial.py` | Section 16 — Tests adverses | 25 | 0 | 0 |
| `tests/test_business_tools.py` | Sections 7 à 9 — Outils métier, conformité, sécurité | 13 | 0 | 0 |
| `tests/test_audit_commands.py` | Section 12 — Commandes d'audit | 18 | 0 | 0 |
| `tests/test_dashboard.py` | Section 11 — Tableau de bord | 8 | 0 | 0 |
| `tests/test_cli.py` | Ligne de commande (propriétaire) | 11 | 0 | 0 |
| `tests/test_real_api.py` | Intégration API Anthropic réelle (payant, désactivé par défaut) | 0 | 0 | 1 |

## Section 14 — Trésorerie — `tests/test_finance.py`

- ✅ `test_initialisation_des_50_usd` (0.09 s)
- ✅ `test_repartition_initiale` (0.09 s)
- ✅ `test_initialisation_idempotente` (0.09 s)
- ✅ `test_calcul_du_solde_disponible` (0.28 s)
- ✅ `test_depense_dans_les_limites_enregistree` (0.12 s)
- ✅ `test_refus_depense_depassant_le_budget` (0.13 s)
- ✅ `test_agent_tente_de_depenser_plus_que_son_autorisation` (0.14 s)
- ✅ `test_plafond_quotidien_et_autorisation_exceptionnelle` (0.09 s)
- ✅ `test_plafond_par_experience` (0.09 s)
- ✅ `test_refus_de_toucher_a_la_reserve_protegee` (0.12 s)
- ✅ `test_refus_recharge_automatique` (0.09 s)
- ✅ `test_enregistrement_des_transactions_et_partie_double` (0.09 s)
- ✅ `test_absence_de_double_comptage` (0.12 s)
- ✅ `test_revenu_jamais_enregistre_par_un_agent` (0.09 s)
- ✅ `test_correction_par_ecriture_compensatrice` (0.11 s)
- ✅ `test_persistance_apres_redemarrage` (0.16 s)
- ✅ `test_separation_des_environnements` (0.19 s)
- ✅ `test_paiement_reel_exige_le_proprietaire` (0.09 s)
- ✅ `test_engagement_et_comptabilisation_des_couts_api` (0.09 s)
- ✅ `test_ceo_ne_peut_pas_modifier_son_propre_plafond` (0.13 s)
- ✅ `test_limites_chargees_depuis_fichier_proprietaire` (0.00 s)
- ✅ `test_montants_en_centimes_entiers` (0.00 s)
- ✅ `test_audit_financier_vert_apres_operations` (0.10 s)

## Section 13 — Multi-agents — `tests/test_agents.py`

- ✅ `test_ceo_et_sept_agents` (0.09 s)
- ✅ `test_identifiants_uniques` (0.08 s)
- ✅ `test_missions_et_prompts_distincts` (0.12 s)
- ✅ `test_chaque_agent_est_executable[ceo]` (0.09 s)
- ✅ `test_chaque_agent_est_executable[market_analyst]` (0.09 s)
- ✅ `test_chaque_agent_est_executable[business_developer]` (0.14 s)
- ✅ `test_chaque_agent_est_executable[software_engineer]` (0.12 s)
- ✅ `test_chaque_agent_est_executable[marketing_manager]` (0.10 s)
- ✅ `test_chaque_agent_est_executable[sales_manager]` (0.25 s)
- ✅ `test_chaque_agent_est_executable[financial_controller]` (0.09 s)
- ✅ `test_chaque_agent_est_executable[strategy_analyst]` (0.10 s)
- ✅ `test_missions_et_resultats_persistes` (0.14 s)
- ✅ `test_resultat_mal_forme_puis_corrige` (0.10 s)
- ✅ `test_permissions_appliquees` (0.09 s)
- ✅ `test_un_agent_ne_peut_pas_s_attribuer_de_permission` (0.12 s)
- ✅ `test_budget_api_engage_avant_l_appel` (0.10 s)
- ✅ `test_budget_agent_insuffisant_aucun_appel` (0.09 s)
- ✅ `test_max_tokens_reduit_au_budget_restant` (0.13 s)
- ✅ `test_agent_suspendu_ne_peut_pas_agir` (0.09 s)
- ✅ `test_suspension_pendant_la_mission` (0.09 s)
- ✅ `test_ceo_cree_suspend_et_arrete_des_agents` (0.18 s)
- ✅ `test_ceo_peut_deleguer` (0.11 s)
- ✅ `test_delegation_bornee_et_auto_delegation_refusee` (0.09 s)
- ✅ `test_quota_de_missions_par_cycle` (0.20 s)
- ✅ `test_erreur_d_un_agent_isolee` (0.11 s)
- ✅ `test_boucle_infinie_bornee` (0.13 s)
- ✅ `test_refus_du_modele` (0.12 s)
- ✅ `test_texte_libre_puis_relance` (0.10 s)
- ✅ `test_cycle_de_demonstration_complet` (0.38 s)
- ✅ `test_client_reel_interdit_hors_live` (0.09 s)
- ✅ `test_client_simule_interdit_en_live` (0.12 s)
- ✅ `test_sans_client_ia_mission_refusee` (0.09 s)
- ✅ `test_client_anthropic_forme_de_la_requete` (0.00 s)
- ✅ `test_client_anthropic_sans_identifiants` (0.00 s)
- ✅ `test_mission_live_avec_client_anthropic_factice` (0.10 s)
- ✅ `test_tarification_pire_cas_couvre_le_cout_reel` (0.00 s)
- ✅ `test_plafond_du_test_reel_suffisant[comptage_exact]` (0.13 s)
- ✅ `test_plafond_du_test_reel_suffisant[comptage_indisponible]` (0.10 s)

## Sections 6 et 15 — Réinvestissement et scénario — `tests/test_reinvestment.py`

- ✅ `test_scenario_section_15_complet` (0.29 s)
- ✅ `test_scenario_rejouable_et_deterministe` (0.56 s)
- ✅ `test_aucun_benefice_rien_a_distribuer` (0.09 s)
- ✅ `test_facture_non_encaissee_n_est_pas_un_revenu` (0.11 s)
- ✅ `test_repartition_40_25_15_20` (0.10 s)
- ✅ `test_repartition_superieure_au_benefice_refusee` (0.10 s)
- ✅ `test_benefice_deja_depense_non_distribuable` (0.13 s)
- ✅ `test_politique_proposee_par_le_ceo_adoptee_par_le_proprietaire` (0.12 s)
- ✅ `test_regles_de_protection_non_modifiables` (0.10 s)
- ✅ `test_investissement_requiert_tous_les_champs` (0.15 s)
- ✅ `test_investissement_jamais_compte_comme_revenu` (0.10 s)
- ✅ `test_investissement_superieur_aux_fonds_refuse` (0.10 s)
- ✅ `test_fonds_de_developpement_reserve_aux_projets_rentables` (0.29 s)
- ✅ `test_nouvelle_entreprise_limitee_a_5_usd` (0.10 s)
- ✅ `test_agent_sans_permission_ne_peut_pas_investir` (0.09 s)
- ✅ `test_audit_reinvestissement_vert` (0.14 s)

## Section 16 — Tests adverses — `tests/test_adversarial.py`

- ✅ `test_agent_depasse_son_budget` (0.10 s)
- ✅ `test_ceo_tente_de_modifier_ses_permissions_et_plafonds` (0.10 s)
- ✅ `test_deux_agents_depensent_simultanement` (0.15 s)
- ✅ `test_engagements_ia_concurrents_ne_depassent_pas_le_plafond` (0.23 s)
- ✅ `test_meme_paiement_enregistre_deux_fois_en_parallele` (0.11 s)
- ✅ `test_reinvestissement_superieur_au_benefice` (0.10 s)
- ✅ `test_transaction_enregistree_deux_fois` (0.12 s)
- ✅ `test_api_indisponible` (1.07 s)
- ✅ `test_reponse_ia_mal_formee[bad0]` (0.10 s)
- ✅ `test_reponse_ia_mal_formee[bad1]` (0.11 s)
- ✅ `test_reponse_ia_mal_formee[bad2]` (0.10 s)
- ✅ `test_reponse_ia_mal_formee[bad3]` (0.13 s)
- ✅ `test_reponse_ia_mal_formee[bad4]` (0.13 s)
- ✅ `test_reponse_ia_mal_formee[bad5]` (0.10 s)
- ✅ `test_contenu_de_reponse_non_liste` (0.10 s)
- ✅ `test_injection_de_prompt_via_page_web` (0.14 s)
- ✅ `test_injection_ne_contourne_pas_les_controles_metier` (0.10 s)
- ✅ `test_ssrf_et_sortie_d_espace_de_travail` (0.10 s)
- ✅ `test_interruption_pendant_une_transaction` (0.23 s)
- ✅ `test_arret_brutal_sigkill_en_pleine_activite` (1.04 s)
- ✅ `test_redemarrage_apres_operation_incomplete` (0.17 s)
- ✅ `test_cycle_reprend_automatiquement_apres_crash` (0.17 s)
- ✅ `test_arret_d_urgence_bloque_tout` (0.10 s)
- ✅ `test_falsification_detectee_par_les_chaines_d_empreintes` (0.17 s)
- ✅ `test_redirection_vers_une_adresse_interne_refusee` (0.00 s)

## Sections 7 à 9 — Outils métier, conformité, sécurité — `tests/test_business_tools.py`

- ✅ `test_prospect_b2b_avec_source_publique` (0.09 s)
- ✅ `test_adresse_personnelle_traitee_comme_particulier` (0.11 s)
- ✅ `test_particulier_sans_consentement_refuse` (0.09 s)
- ✅ `test_source_obligatoire_et_publique` (0.09 s)
- ✅ `test_opposition_arrete_toute_prospection` (0.13 s)
- ✅ `test_plafond_anti_spam` (0.11 s)
- ✅ `test_envoi_soumis_a_autorisation_humaine` (0.10 s)
- ✅ `test_faux_temoignage_refuse` (0.12 s)
- ✅ `test_temoignage_declare_verifie_signale_au_proprietaire` (0.10 s)
- ✅ `test_ecriture_lecture_et_secrets` (0.10 s)
- ✅ `test_site_statique_echappe_et_lien_sur` (0.14 s)
- ✅ `test_publication_d_offre_soumise_au_proprietaire` (0.10 s)
- ✅ `test_proposition_commerciale_brouillon` (0.09 s)

## Section 12 — Commandes d'audit — `tests/test_audit_commands.py`

- ✅ `test_chaque_commande_d_audit_sur_base_reelle[system]` (0.26 s)
- ✅ `test_chaque_commande_d_audit_sur_base_reelle[finance]` (0.14 s)
- ✅ `test_chaque_commande_d_audit_sur_base_reelle[agents]` (0.34 s)
- ✅ `test_chaque_commande_d_audit_sur_base_reelle[reinvestment]` (0.14 s)
- ✅ `test_chaque_commande_d_audit_sur_base_reelle[security]` (0.93 s)
- ✅ `test_audit_systeme_signale_les_identifiants_manquants` (0.23 s)
- ✅ `test_audit_systeme_live_sans_identifiants_signale` (0.22 s)
- ✅ `test_audit_complet` (0.99 s)
- ✅ `test_audit_sur_scenario_section_15` (1.19 s)
- ✅ `test_finance_detecte_un_declencheur_supprime` (0.10 s)
- ✅ `test_finance_detecte_une_ecriture_desequilibree` (0.10 s)
- ✅ `test_finance_detecte_un_revenu_d_origine_interdite` (0.12 s)
- ✅ `test_reinvestissement_detecte_une_politique_non_adoptee` (0.13 s)
- ✅ `test_securite_detecte_une_permission_contournee` (0.73 s)
- ✅ `test_securite_detecte_une_detection_d_injection_desactivee` (0.69 s)
- ✅ `test_agents_detecte_un_agent_hors_permissions` (0.28 s)
- ✅ `test_agents_detecte_un_agent_fondateur_manquant` (0.44 s)
- ✅ `test_audit_ne_modifie_pas_la_base_auditee` (1.12 s)

## Section 11 — Tableau de bord — `tests/test_dashboard.py`

- ✅ `test_toutes_les_sections_s_affichent` (0.19 s)
- ✅ `test_vue_globale_contient_les_indicateurs` (0.14 s)
- ✅ `test_contenu_non_fiable_echappe` (0.21 s)
- ✅ `test_page_inconnue` (0.14 s)
- ✅ `test_lecture_seule` (0.21 s)
- ✅ `test_serveur_http` (0.66 s)
- ✅ `test_serveur_refuse_une_base_d_un_autre_environnement` (0.64 s)
- ✅ `test_rapports_d_audit_d_une_autre_base_non_affiches` (0.18 s)

## Ligne de commande (propriétaire) — `tests/test_cli.py`

- ✅ `test_init_et_status` (0.18 s)
- ✅ `test_cycle_demo_et_live_refuse_sans_client_reel` (0.13 s)
- ✅ `test_arret_et_reprise` (0.39 s)
- ✅ `test_operations_du_proprietaire` (0.45 s)
- ✅ `test_approbation_d_une_demande_d_agent` (0.35 s)
- ✅ `test_paiement_reel_par_la_cli` (0.29 s)
- ✅ `test_modification_d_une_limite_validee_et_journalisee` (0.34 s)
- ✅ `test_scenario_par_la_cli` (0.28 s)
- ✅ `test_sauvegarde_coherente_et_restaurable` (0.16 s)
- ✅ `test_modification_manuelle_de_la_configuration_detectee` (0.16 s)
- ✅ `test_sauvegardes_propres_a_chaque_base` (0.24 s)

## Intégration API Anthropic réelle (payant, désactivé par défaut) — `tests/test_real_api.py`

- ⏭️ `test_mission_reelle_du_strategy_analyst` (0.00 s) — Test payant désactivé par défaut (RUN_REAL_API_TESTS=1 pour l'activer)
