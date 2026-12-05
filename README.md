# CLAUDE ENTREPRENEUR V3 — holding numérique pilotée par des agents IA

Holding numérique démarrant avec **50 USD**, dirigée par un agent **CEO** et **7 agents spécialisés**
(Claude, via l'API Anthropic), dont **chaque règle financière est appliquée par du code et par la base
de données**, jamais par le modèle. Tout est journalisé, chaîné par empreintes et auditable.

> **État réel** : voir [`FINAL_STATUS.md`](FINAL_STATUS.md) (ce qui marche, ce qui est simulé,
> ce qui attend une clé API ou une autorisation). Résultats des tests :
> [`audit/TEST_RESULTS.md`](audit/TEST_RESULTS.md) (généré). Limites : [`audit/KNOWN_LIMITATIONS.md`](audit/KNOWN_LIMITATIONS.md).

## Ce que fait le système

| Domaine | Résumé |
|---|---|
| Agents | CEO + Market Analyst, Business Developer, Software Engineer, Marketing Manager, Sales Manager, Financial Controller, Strategy Analyst. Identifiant, mission, prompt spécialisé, permissions, budget IA, mémoire, historique. Le CEO délègue, suspend, arrête et recrute (dans des plafonds). |
| Trésorerie | Partie double en centimes entiers (SQLite), journal immuable chaîné SHA-256, corrections par écritures compensatrices. 50 USD répartis 10 IA / 5 outils / 20 expériences / 15 réserve protégée. 2 USD/jour, 5 USD max par expérience, pas de dette, pas de recharge automatique. |
| Réinvestissement | Bénéfice **encaissé** réparti 40 % développement / 25 % nouvelles entreprises / 15 % agents / 20 % réserve. Le CEO propose, le propriétaire adopte. Investissements documentés (3 scénarios, délai de retour, ROI mesuré). |
| Outils métier | Recherche web, opportunités, concurrents, offres, propositions, prospects (RGPD), brouillons de prospection, factures, espace de travail logiciel, site statique, contenus marketing. |
| Sécurité | Arrêt d'urgence, journal d'audit chaîné, permissions relues en base à chaque outil, bornes anti-boucle, protection contre l'injection de prompt, anti-SSRF, sauvegardes, reprise après crash, transactions atomiques et sérialisées. |
| Contrôle humain | Paiements réels, remboursements, contrats, publications, envois de messages, apports de capital, sortie de réserve : **propriétaire uniquement** (CLI `owner`). |
| Tableau de bord | Web, français, lecture seule : vue globale, portefeuille, multi-agents, trésorerie, réinvestissements, audit. |
| Audit | `python -m app.audit.<system|agents|finance|reinvestment|security|full>` sur la base réellement utilisée, avec sondes actives sur une copie. |

## Installation

```bash
python3 --version            # 3.11 minimum (testé avec 3.13)
pip install -r requirements.txt
```

Dépendances : `anthropic`, `jsonschema`, `Jinja2` (+ `pytest` pour les tests). Base de données : SQLite
(bibliothèque standard), aucun serveur à installer.

## Environnements (jamais mélangés)

| Environnement | Base | Client IA | Opérations financières |
|---|---|---|---|
| `simulation` (défaut) | `data/simulation.db` | démo simulée (`--llm demo`) ou réel | simulées (`SIM-…`), aucune monnaie ne bouge |
| `test` | bases temporaires des tests | scripté | simulées |
| `live` | `data/live.db` | **réel uniquement** | réelles, **exécutées par vous** puis confirmées dans la CLI |

L'environnement est inscrit dans la base et ne peut pas être modifié (déclencheur SQL) : ouvrir une base
de simulation comme base réelle est refusé.

## Démarrage rapide (sans clé API, sans dépense)

```bash
python -m app init --env simulation                 # 50 USD, répartition, 8 agents
python -m app run-cycle --env simulation --llm demo # cycle de démonstration (IA simulée, marqué [DÉMO SIMULÉE])
python -m app status --env simulation
python -m app dashboard --env simulation            # http://127.0.0.1:8765/
python -m app scenario                              # scénario de réinvestissement (section 15)
python -m app.audit.full --env simulation --with-tests
python scripts/run_tests.py                         # suite de tests → audit/TEST_RESULTS.md
```

## Vérifier sur votre machine et envoyer un rapport

```bash
python scripts/rapport_pc.py            # tests + démonstration (gratuits), puis question pour le test payant
python scripts/rapport_pc.py --gratuit  # sans jamais lancer le test payant
```

Le script écrit `rapport_pour_claude.txt` (ignoré par git) : versions, résultats des tests, démonstration
dans un dossier temporaire, audit complet et, si vous l'acceptez, le test API réelle (coût attendu 2 à
5 cents, plafond 25 cents). Aucun secret n'y figure : la clé n'est jamais lue, les chaînes ressemblant à
une clé sont masquées et votre dossier personnel est remplacé par `~`.

## Utiliser le vrai Claude (payant)

1. Identifiants Anthropic (une seule fois, sur votre machine) :
   ```bash
   ant auth login        # connexion par navigateur à la Claude Console (recommandé)
   # ou : export ANTHROPIC_API_KEY=...
   ```
   Si Claude Code vous signale que sa propre connexion `/login` expire ou a expiré, refaites d'abord
   `/login` dans Claude Code avant de continuer.
2. Vérifier : `RUN_REAL_API_TESTS=1 python -m pytest -m real_api -q` (une mission, coût attendu de quelques cents, plafonné à 25 cents,
   base `live` temporaire).
3. Lancer un cycle réel : `python -m app init --env live` puis
   `python -m app run-cycle --env live --llm anthropic --objective "..."`.

Modèle par défaut : `claude-opus-5-5` (réflexion adaptative, `effort` réglable). Le choix du modèle, de
l'effort, du repli serveur (`server_side_fallbacks`) et les tarifs utilisés pour les engagements sont dans
[`config/settings.json`](config/settings.json). Un modèle moins cher (ex. `claude-sonnet-5-5`,
`claude-haiku-5-5`) permet plus d'appels avec les 10 USD de l'enveloppe IA.

## Commandes du propriétaire

Les options `--env/--db` se placent **après** la sous-commande : `python -m app owner approvals --env live`.

| Commande | Effet |
|---|---|
| `owner approvals [--all]` | Lister les demandes d'autorisation des agents |
| `owner approve <id> [--note]` / `owner reject <id> --note` | Décider (politique, hausse de budget, publication, envoi…) |
| `owner pay <id> --ref <réf> [--amount 4.99]` | Confirmer un paiement réel **que vous avez effectué vous-même** |
| `owner reject-payment <id> --note` | Refuser une demande de paiement (libère l'engagement) |
| `owner record-revenue --project <id> --amount 30.00 --ref <réf> --description ...` | Enregistrer un encaissement réel (réf. unique : anti double comptage) |
| `owner refund --project <id> --amount ... --ref ... --reason ...` | Remboursement |
| `owner issue-invoice <id>` | Émettre une facture préparée par un agent |
| `owner inject-capital --amount ... --ref ... --reason ...` | Apport en capital (jamais automatique) |
| `owner transfer --source <compte> --destination <compte> --amount ... --reason ...` | Réaffecter des enveloppes (y compris sortir de la réserve) |
| `owner exceptional-spend --amount ... --reason ...` | Autorisation exceptionnelle à usage unique au-delà de 2 USD/jour |
| `owner set-agent-budget <agent> --cents N --reason ...` / `owner set-agent-status <agent> <statut> --reason ...` | Budgets et statuts d'agents |
| `owner execute-investment <id> --note` / `owner reject-investment <id> --note` | Investissements |
| `owner reconcile-hold <id> --micro-usd N --model ... --note ...` | Rapprocher un coût IA interrompu par un crash |
| `owner set-limit <clé> <valeur> --reason ...` | Modifier un plafond (validé, journalisé) |
| `owner create-project --name ... --activity ... --justification ... [--budget 3.00]` | Créer un projet |
| `stop --reason ...` / `resume --reason ...` | Arrêt d'urgence / levée (levée : propriétaire) |
| `backup` | Sauvegarde à chaud cohérente (`data/backups/`) |

Arrêt d'urgence sans base disponible : créer le fichier `data/EMERGENCY_STOP`.

## Organisation du code

```
app/
  agents/        registre (identité, permissions, budgets), moteur de missions, prompts/
  audit/         commandes d'audit (system, finance, agents, reinvestment, security, full)
  dashboard/     tableau de bord web en lecture seule (+ templates/)
  db/            connexion SQLite (transactions, environnements) et schema.sql (tables + déclencheurs)
  finance/       grand livre en partie double, garde-fous, trésorerie, montants
  llm/           client Anthropic réel, clients simulés, tarification
  memory/        mémoire persistante
  projects/      portefeuille d'entreprises
  reinvestment/  politique, répartition, investissements, ROI
  security/      journal d'audit, autorisations, arrêt d'urgence, injection, validation, sauvegardes, reprise
  simulation/    scénario de réinvestissement (section 15)
  tools/         outils des agents (cœur + métier) et catalogue
  orchestrator.py, cli.py, bootstrap.py
config/          limits.json (plafonds du propriétaire), settings.json (modèle, tarifs)
tests/           suite pytest      scripts/run_tests.py      audit/  rapports
```

Documentation détaillée : [`audit/ARCHITECTURE.md`](audit/ARCHITECTURE.md),
[`audit/FINANCIAL_AUDIT.md`](audit/FINANCIAL_AUDIT.md), [`audit/AGENT_AUDIT.md`](audit/AGENT_AUDIT.md),
[`audit/REINVESTMENT_AUDIT.md`](audit/REINVESTMENT_AUDIT.md), [`audit/SECURITY_AUDIT.md`](audit/SECURITY_AUDIT.md).
