# Audit du réinvestissement

Commande : `python -m app.audit.reinvestment --env <live|simulation|test> [--db chemin]`
(rapport : `audit/reports/reinvestment-<env>.json`). Scénario de bout en bout (section 15) :
`python -m app scenario` → [`SCENARIO_REINVESTISSEMENT.md`](SCENARIO_REINVESTISSEMENT.md) (généré).

## Règles

**Seuls les bénéfices réellement réalisés et encaissés sont distribuables.**

```
bénéfice net cumulé      = revenus encaissés − charges (comptabilité de trésorerie)
non encore réparti       = bénéfice net cumulé − total déjà réparti
trésorerie balayable     = Σ projets min(bénéfice non réparti du projet, trésorerie disponible du projet)
distribuable             = max(0, min(non encore réparti, trésorerie balayable))
```

Le budget interne alloué à un projet n'est pas un bénéfice ; une facture non payée n'est pas un revenu ;
un bénéfice déjà dépensé par le projet n'est plus distribuable.

Politique initiale (v1, `config/limits.json`) : **40 % développement des entreprises rentables,
25 % nouvelles entreprises, 15 % recrutement et fonctionnement des agents, 20 % réserve** (le reste
d'arrondi va à la réserve). La répartition est une écriture interne (`profit_allocation`) qui transfère la
trésorerie des projets vers quatre fonds ; elle ne touche jamais le compte de résultat.

| Règle | Application | Test |
|---|---|---|
| Le CEO peut **proposer** une autre répartition | `propose_policy_change` → demande `policy_change` en attente | `test_politique_proposee_par_le_ceo_adoptee_par_le_proprietaire` |
| Seul le propriétaire **adopte** | `adopt_policy` (propriétaire) ; déclencheur `policies_owner_only` | idem |
| Règles de protection du capital non modifiables par le CEO | réserve ≥ 20 % (`min_reserve_share_bp`), total = 100 %, exactement 4 poches, versions immuables (`policies_no_update`) | `test_regles_de_protection_non_modifiables` |
| Répartition ≤ bénéfice distribuable, jamais deux fois | `distribute` (dans une transaction) | `test_repartition_40_25_15_20`, `test_repartition_superieure_au_benefice_refusee` |
| Fonds de développement réservé aux entreprises rentables | `project_growth` exige un projet promu (`stage='active'`, revenu et bénéfice encaissés) | `test_fonds_de_developpement_reserve_aux_projets_rentables` |
| Nouvelle entreprise ≤ 5 USD | plafond par expérience | `test_nouvelle_entreprise_limitee_a_5_usd` |
| Investissement ≤ fonds disponibles et ≤ 5 USD | contrôle à la proposition **et** à l'exécution | `test_investissement_superieur_aux_fonds_refuse` |
| Investissement entièrement documenté | projet bénéficiaire, projet destinataire, montant, justification, objectif économique, scénarios pessimiste ≤ réaliste ≤ optimiste, délai de récupération, date, statut, résultat mesuré | `test_investissement_requiert_tous_les_champs` |
| Investissement jamais compté comme revenu | type `investment` + déclencheur `je_internal_not_revenue` | `test_investissement_jamais_compte_comme_revenu` |
| Résultat mesurable | `evaluate` : revenus, charges et bénéfice du projet depuis l'exécution, ROI en points de base | idem (ROI 15 000 bp mesuré) |
| Recrutement financé par le fonds agents (ou l'enveloppe IA non engagée) | `agent_recruitment` ; le plafond IA de la recrue est transféré vers l'enveloppe IA | `test_ceo_cree_suspend_et_arrete_des_agents`, scénario étape 9 |

## Ce que l'audit vérifie (12 contrôles)

`politique_valide_et_adoptee_par_le_proprietaire`, `politique_initiale_40_25_15_20`,
`repartitions_conformes_au_benefice_realise` (chaque répartition est recalculée à partir du bénéfice net
**au moment de l'écriture** et du cumul déjà réparti), `benefice_distribuable_borne`,
`investissement_jamais_compte_comme_revenu`, `investissements_complets_et_traces`,
`transferts_internes_neutres`, `fonds_alimentes_uniquement_par_les_benefices` (toute entrée dans un fonds
doit venir d'une répartition, d'un transfert du propriétaire, d'un retour de budget de projet ou d'une
extourne) ; sondes sur copie : répartition supérieure au bénéfice, investissement supérieur aux fonds,
politique modifiée par un agent ou sous le minimum de réserve, transfert interne déguisé en revenu.

## Résultats mesurés (2026-12-04)

Scénario de la section 15 : **13/13 étapes vérifiées** (capital 50 USD ; recette simulée 30 USD ;
5 USD de charges sur 3 jours car 5 USD d'un coup dépassent le plafond quotidien ; bénéfice net et
distribuable 25 USD ; répartition 10 / 6,25 / 3,75 / 5 USD ; investissement de 4 USD dans A après sa
promotion ; nouvelle entreprise B de 3 USD après refus d'une proposition à 7 USD ; recrutement d'un agent
SEO à 2 USD ; trésorerie 75 USD = 50 + 30 − 5 ; 9 USD investis sans effet sur les revenus ; réserves
intactes ; données identiques après redémarrage). Audit réinvestissement sur la base du scénario :
**PASS 12/12** ; sur la base de démonstration : PASS 12/12. Tests : `tests/test_reinvestment.py`
(16 tests), tous réussis.

## Limites

- Les revenus du scénario sont **simulés** (acteur `simulation`, statut `simulated`), dans une base
  dédiée qui ne peut pas être ouverte comme base réelle.
- Le ROI d'un recrutement n'est mesuré qu'en missions réalisées (pas d'attribution de revenus à un agent).
- Le ROI d'un investissement attribue au projet tout le bénéfice réalisé depuis l'investissement
  (pas de groupe témoin) : c'est une mesure simple, pas une preuve de causalité.
