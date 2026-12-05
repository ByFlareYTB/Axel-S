# État final — CLAUDE ENTREPRENEUR V3

Date : 2026-12-04, mis à jour le 2026-12-05 (premier test réel). Chiffres issus des exécutions réelles de `python scripts/run_tests.py`,
`python -m app scenario` et `python -m app.audit.full --env simulation --with-tests`
(reproductibles ; voir [`README.md`](README.md)).

**En une phrase** : la plomberie financière, multi-agents, de réinvestissement, de sécurité et d'audit
est implémentée et testée (152 tests réussis sous Linux et sous Windows 11, 13/13 étapes du scénario,
audits sans échec). **Le vrai Claude a été appelé une seule fois** (test d'intégration du 2026-12-05 : une
mission réussie, coût 0,0165 USD) : la chaîne réelle fonctionne, mais la qualité des décisions des agents
sur un vrai cycle n'est **pas encore évaluée** ; toutes les autres exécutions utilisent des réponses IA
simulées.

## 1. Ce qui fonctionne réellement

- Initialisation de la holding : 50 USD en partie double, répartis 10 / 5 / 20 / 15 USD, 8 agents.
- Grand livre en centimes entiers, immuable, chaîné SHA-256, corrections par extourne ; plafonds
  (2 USD/jour, 5 USD/expérience, 5 USD/investissement), réserve protégée, pas de dette, pas de recharge,
  idempotence — appliqués par le code **et** par 23 déclencheurs SQLite.
- Moteur de missions : engagement budgétaire au pire coût avant chaque appel IA, comptabilisation du coût
  réel, bornes anti-boucle, délégation bornée, isolation des erreurs, reprise après crash.
- Gouvernance : permissions relues en base, suspension/arrêt/recrutement d'agents, demandes d'autorisation
  décidées uniquement par le propriétaire, arrêt d'urgence.
- Réinvestissement : bénéfice distribuable (encaissé uniquement), répartition 40/25/15/20, politique
  proposée par le CEO et adoptée par le propriétaire, investissements documentés, ROI mesuré.
- Outils métier : opportunités, concurrents, offres, propositions, prospects avec contrôles RGPD,
  brouillons de prospection (mention d'opposition, plafond anti-spam), factures (brouillons), espace de
  travail, site statique échappé, contenus marketing (anti faux témoignages).
- Tableau de bord web français en lecture seule (sections A à F) ; CLI du propriétaire ; sauvegardes.
- Six commandes d'audit sur la base réellement utilisée, avec sondes actives.

## 2. Ce qui a été testé

| Vérification | Résultat |
|---|---|
| Suite pytest (`python scripts/run_tests.py`) | **152 réussis, 0 échec, 1 ignoré** (test API réelle payant) — détail : [`audit/TEST_RESULTS.md`](audit/TEST_RESULTS.md) |
| Scénario section 15 (`python -m app scenario`) | **PASS 13/13** — [`audit/SCENARIO_REINVESTISSEMENT.md`](audit/SCENARIO_REINVESTISSEMENT.md) |
| Audit finance / agents / réinvestissement / sécurité | Base de démonstration : **PASS** 25/25, 12/12, 12/12, 23/23. Base du scénario : PASS 25/25, 12/12, 12/12 ; sécurité 22 PASS + 1 avertissement (`sauvegardes` : aucune sauvegarde de cette base) |
| Audit système | PASS (13/13 sur la machine du propriétaire, identifiants détectés) |
| Machine du propriétaire (Windows 11, Python 3.13.9, SQLite 3.50.4), `python scripts/rapport_pc.py` | **152 réussis, 1 ignoré** en 52 s ; démonstration et audit complet **PASS** — [`audit/rapports_proprietaire/2026-12-05-windows11.txt`](audit/rapports_proprietaire/2026-12-05-windows11.txt) |
| **Test API réelle** (`tests/test_real_api.py`, 2026-12-05) | **RÉUSSI** : mission du Strategy Analyst `completed` en un appel, `claude-opus-5-5`, 3 582 tokens d'entrée, 109 de sortie, coût calculé 0,0165 USD (tarif 4 $ / 20 $ par million de tokens), 2 cents débités (arrondi supérieur), aucun engagement restant ouvert, équation comptable vérifiée |
| Tests adverses (section 16) | dépassement de budget, CEO modifiant ses droits, dépenses concurrentes, réinvestissement > bénéfice, double enregistrement (y compris en parallèle), API indisponible, réponses mal formées, injection de prompt, interruption pendant une transaction (`os._exit`, `SIGKILL`), redémarrage après opération incomplète — tous bloqués ou récupérés |

Défauts trouvés **par les tests** et corrigés pendant la construction : un agent suspendu pouvait encore
exécuter des outils ; une tentative de hausse de plafond par un non-propriétaire n'était pas journalisée ;
un chemin absolu était ré-enraciné dans l'espace de travail au lieu d'être refusé ; le tableau de bord
coupait la connexion sur une base d'un autre environnement ; le récupérateur HTTP suivait les
redirections sans revalidation (SSRF) ; l'audit des sauvegardes confondait deux bases du même
environnement ; l'audit de sécurité ne sondait pas le chemin réel des permissions d'outils ; la page Audit du tableau de
bord affichait le dernier rapport de l'environnement même s'il portait sur une autre base ; le plafond de 5 cents du test payant était trop bas pour
l'engagement « pire cas » (la mission aurait été refusée avant tout appel) : porté à 25 cents. Aucun test n'a
été supprimé ou affaibli pour obtenir un résultat positif.

## 3. Ce qui reste simulé

- Les réponses des agents dans tous les tests et démonstrations (clients scriptés / démo).
- En `simulation` : dépenses (`SIM-…`), revenus du scénario, envois de messages (`sent_simulated`),
  publications (`published_simulated`). Ces données vivent dans des bases séparées qui ne peuvent pas être
  ouvertes comme base réelle.

## 4. Ce qui nécessite une clé API

- Tout cycle avec le vrai Claude (`run-cycle --llm anthropic`), la recherche web, le comptage exact des
  tokens, et le test `tests/test_real_api.py` (réussi le 2026-12-05 sur la machine du propriétaire).
  Mise en place :
  ```bash
  ant auth login        # ou : export ANTHROPIC_API_KEY=...
  RUN_REAL_API_TESTS=1 python -m pytest -m real_api -q     # quelques cents, plafond 25 cents
  ```
  Si Claude Code signale que sa propre connexion `/login` expire, refaites `/login` d'abord.
- Réglages : modèle `claude-opus-5-5` par défaut (`config/settings.json` ; un modèle moins cher donne plus
  d'appels pour les 10 USD de l'enveloppe IA), repli serveur activé (désactivable :
  `"server_side_fallbacks": false`).

## 5. Ce qui nécessite une autorisation humaine

Paiements réels (`owner pay` après avoir payé vous-même), remboursements, encaissements réels, apports de
capital, sortie de la réserve, autorisation exceptionnelle au-delà de 2 USD/jour, adoption d'une
politique de réinvestissement, hausse d'un plafond d'agent, publication d'une offre, envoi d'un message de
prospection ou d'une proposition, contrats, engagements juridiques, changements de propriété, levée de
l'arrêt d'urgence, modification des plafonds. **Aucune opération financière réelle n'a été effectuée.**

## 6. Vulnérabilités possibles

Détail dans [`audit/SECURITY_AUDIT.md`](audit/SECURITY_AUDIT.md) : accès au fichier de base = possibilité de
réécrire l'historique (chaînes non ancrées à l'extérieur) ; tableau de bord sans authentification (local
uniquement) ; détection d'injection et de faux témoignages par motifs, contournable ; DNS rebinding sur
`fetch_url` ; coût réel inconnu après un crash pendant un appel (rapprochement manuel) ; tarifs IA à
maintenir à jour.

## 7. Prochaines étapes

1. ~~Fournir des identifiants et lancer le test réel~~ : fait le 2026-12-05 (réussi, 0,0165 USD).
   Suite : un premier cycle `live` avec un objectif précis, avec l'accord explicite du propriétaire ;
   relire `owner approvals` et le tableau de bord.
2. Mesurer le coût réel d'un cycle et ajuster modèle, `effort`, `max_tokens` et plafonds d'agents.
3. Ancrer périodiquement l'empreinte de tête des chaînes hors de la machine (fichier signé, dépôt distant).
4. Importer les encaissements d'un prestataire de paiement (référence externe = clé d'idempotence).
5. Ajouter un planificateur (cron) et, si le tableau de bord doit être partagé, une authentification.
6. Migrer vers PostgreSQL si plusieurs machines ou utilisateurs (`audit/ARCHITECTURE.md`).

## Classification des fonctionnalités (section 17)

| Fonctionnalité | Statut |
|---|---|
| Registre des agents (CEO + 7), permissions, budgets, statuts, mémoire, historique | IMPLÉMENTÉE ET TESTÉE |
| Orchestrateur, délégation, quotas, bornes anti-boucle | IMPLÉMENTÉE ET TESTÉE |
| Engagement budgétaire avant appel, comptabilisation du coût IA | IMPLÉMENTÉE ET TESTÉE (avec usages simulés et factices) |
| Recrutement / suspension / arrêt d'agents par le CEO | IMPLÉMENTÉE ET TESTÉE |
| Grand livre en partie double, immuabilité, chaînes d'empreintes, extournes | IMPLÉMENTÉE ET TESTÉE |
| Capital 50 USD, répartition, plafonds, réserve, pas de dette ni de recharge, idempotence | IMPLÉMENTÉE ET TESTÉE |
| Concurrence, atomicité, reprise après crash | IMPLÉMENTÉE ET TESTÉE |
| Séparation des environnements live / simulation / test | IMPLÉMENTÉE ET TESTÉE |
| Flux de paiement réel (demande → paiement par le propriétaire → confirmation) | IMPLÉMENTÉE ET TESTÉE (base `live` temporaire ; aucun argent réel) — EN ATTENTE D'AUTORISATION pour chaque usage |
| Encaissements réels saisis par le propriétaire | IMPLÉMENTÉE ET TESTÉE — EN ATTENTE D'AUTORISATION (saisie humaine) |
| Réinvestissement : distribuable, répartition 40/25/15/20, politique, investissements, ROI | IMPLÉMENTÉE ET TESTÉE |
| Scénario section 15 | IMPLÉMENTÉE ET TESTÉE (revenus SIMULÉS) |
| Gestion de projets (création, budget, promotion, statut) | IMPLÉMENTÉE ET TESTÉE |
| Mémoire persistante (mots-clés) | IMPLÉMENTÉE ET TESTÉE |
| Outils métier (opportunités, offres, propositions, RGPD, prospection, factures, espace de travail, site, marketing) | IMPLÉMENTÉE ET TESTÉE |
| Envoi de messages, publication d'offres | SIMULÉE UNIQUEMENT (`sent_simulated`, `published_simulated`) ; en `live` : EN ATTENTE D'AUTORISATION, action exécutée par le propriétaire |
| Tableau de bord A–F | IMPLÉMENTÉE ET TESTÉE |
| Commandes d'audit (system, agents, finance, reinvestment, security, full) | IMPLÉMENTÉE ET TESTÉE |
| Arrêt d'urgence, journal d'audit, injection, SSRF, chemins, sauvegardes, surveillance de configuration | IMPLÉMENTÉE ET TESTÉE |
| Client Claude réel (Messages API, réflexion adaptative, repli serveur) | IMPLÉMENTÉE ET TESTÉE — une mission réelle réussie (2026-12-05) ; repli serveur non déclenché (pas de refus) ; cycle complet multi-agents réel pas encore exécuté |
| Recherche web (outil serveur) | IMPLÉMENTÉE MAIS NON TESTÉE (le test réel n'utilise pas l'agent qui en dispose) |
| Récupération de pages web réelles (`urllib`) | IMPLÉMENTÉE MAIS NON TESTÉE contre Internet (validation et redirections testées) |
| Comptage exact des tokens (endpoint `count_tokens`) | IMPLÉMENTÉE MAIS NON VÉRIFIÉE : appelé pendant le test réel, mais son résultat n'est pas enregistré (en cas d'échec, une borne prudente le remplace) |
| Comportement des agents en démonstration | SIMULÉE UNIQUEMENT (`DemoLLM`) |
| Exécution automatique de paiements | NON IMPLÉMENTÉE (volontairement) |
| Intégration prestataire de paiement, e-mail, plateformes de publication, signature de contrats | NON IMPLÉMENTÉE |
| Exécution du code produit par le Software Engineer | NON IMPLÉMENTÉE (volontairement) |
| Planificateur de cycles, authentification du tableau de bord, restauration de sauvegarde en une commande | NON IMPLÉMENTÉE |
| PostgreSQL, multi-devises, TVA | NON IMPLÉMENTÉE (migration PostgreSQL documentée) |

Dépendances manquantes : **aucune dépendance logicielle** (Python 3.13.18, SQLite 3.53.1, anthropic
2.17.0, jsonschema 4.26.0, Jinja2 3.1.6, pytest 9.1.1 vérifiés par l'audit système). Manquent uniquement
des éléments externes : identifiants Anthropic (et crédits sur le compte Console), et, pour une activité
réelle, les comptes du propriétaire (moyen de paiement, prestataire d'encaissement, hébergement).
