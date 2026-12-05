# Limites connues

Liste honnête de ce que le système **ne fait pas**, fait partiellement, ou n'a pas pu être vérifié.

## Vérifié une seule fois avec l'API réelle

- **Un seul appel réel à l'API Anthropic** a été effectué, par le propriétaire sur sa machine
  (2026-12-05, `tests/test_real_api.py`) : une mission du Strategy Analyst réussie en un appel,
  `claude-opus-5-5`, 3 582 + 109 tokens, coût calculé 0,0165 USD, 2 cents débités
  ([rapport](rapports_proprietaire/2026-12-05-windows11.txt)). Ce coût est calculé à partir de la table de
  tarifs de `config/settings.json` ; il n'a pas été rapproché de la facture de la Console.
- Le reste du client réel a été testé avec un client factice (forme des requêtes, normalisation des
  réponses, coûts, chaîne `live`). Le repli serveur, les refus du modèle et les réponses longues n'ont
  pas été observés en réel.
- Conséquence : la **qualité des décisions** de Claude dans ce rôle (pertinence des opportunités,
  respect des consignes en situation réelle, coût moyen d'un cycle) n'est pas encore mesurée : aucun cycle
  multi-agents réel n'a été exécuté.
- La recherche web (outil serveur `web_search_20260209`) et le comptage exact des tokens n'ont jamais été
  exercés réellement. `fetch_url` a été testé avec un récupérateur factice ; le récupérateur HTTP réel
  (`urllib`) n'a pas été exécuté contre Internet (seule sa revalidation des redirections est testée).

## Simulé

- Les cycles de démonstration (`--llm demo`) utilisent un comportement **prédéfini** par rôle (sorties
  marquées « [DÉMO SIMULÉE] ») : ce n'est pas de l'intelligence artificielle, c'est un banc d'essai de la
  plomberie (budgets, outils, délégation, comptabilité).
- En environnement `simulation`, les dépenses sont « exécutées » sans argent (`SIM-…`), les messages de
  prospection approuvés passent en `sent_simulated`, les offres en `published_simulated`.
- Les revenus du scénario de la section 15 sont simulés (acteur `simulation`) dans une base dédiée.

## Non implémenté (choix de conception ou hors périmètre)

- **Exécution de paiements réels** : volontairement absente. Le propriétaire paie lui-même, puis
  confirme dans la CLI (`owner pay`), qui comptabilise le montant réellement payé.
- **Connexion à un prestataire de paiement** (Stripe, PayPal, banque) : les encaissements réels sont
  saisis par le propriétaire (`owner record-revenue`, référence externe unique). Pas de webhooks.
- **Envoi d'e-mails, publication sur des plateformes, réseaux sociaux, signature de contrats** : aucun
  connecteur. Les agents produisent des brouillons ; le propriétaire exécute lui-même l'action externe.
- **Exécution de code** : le Software Engineer écrit des fichiers mais ne peut pas les exécuter ni les
  tester (pas d'outil d'exécution, par sécurité).
- **Exécution autonome continue / planificateur** : un cycle est lancé explicitement. Pour une exécution
  périodique, utiliser un planificateur externe (ex. `cron`) — la commande respecte l'arrêt d'urgence.
- **PostgreSQL** : SQLite uniquement ; procédure de migration décrite dans `ARCHITECTURE.md`.
- **Multi-devises, TVA, mentions légales de facturation, comptabilité légale** : non traitées (USD
  uniquement ; les factures sont des brouillons internes).
- **Authentification du tableau de bord** : aucune (écoute locale par défaut).
- **Restauration de sauvegarde** : pas de commande dédiée ; restaurer = remplacer le fichier de base par
  une sauvegarde de `data/backups/` (base arrêtée).
- **Mémoire sémantique** : la mémoire est recherchée par mots-clés (`LIKE`), sans plongements vectoriels.

## Limites des contrôles

- Les déclencheurs SQL et les chaînes d'empreintes protègent contre les erreurs et les agents, pas contre
  un administrateur malveillant ayant accès au fichier de base (voir `SECURITY_AUDIT.md`).
- La détection d'injection de prompt et de faux témoignages repose sur des motifs (français/anglais) ;
  elle est contournable, d'où la règle : rien n'est publié ou envoyé sans le propriétaire.
- Le coût IA dépend de la table de tarifs de `config/settings.json`, à maintenir à jour. L'engagement est
  calculé au pire cas (deux tentatives avec repli serveur, tarif maximal des modèles de repli), ce qui
  réduit fortement `max_tokens` quand le budget restant d'un agent est faible : avec 1 USD par agent
  spécialisé et Claude Opus 5.5, un agent dispose de quelques appels seulement par plafond.
- Le plafond quotidien suit le jour UTC.
- Le ROI d'un investissement est une mesure avant/après, sans attribution causale.
- Le système a été testé sur Linux (Python 3.13.18, SQLite 3.53.1) et par le propriétaire sous Windows 11
  (Python 3.13.9, SQLite 3.50.4, Git Bash) ; macOS non testé.
