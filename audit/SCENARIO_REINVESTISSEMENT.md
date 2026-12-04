# Scénario de réinvestissement (section 15) — résultats

> Fichier GÉNÉRÉ par `python -m app scenario` (ne pas éditer à la main). Base de simulation dédiée,
> recréée à chaque exécution, horloge simulée ; aucune donnée de la base réelle n'est lue ni écrite.

**Statut : PASS** — 13/13 étapes vérifiées.

| Étape | Intitulé | Vérifié | Résultat mesuré |
|---:|---|:---:|---|
| 1 | Créer une entreprise A | ✅ | Entreprise A créée (prj_506f986a25f47df6) par le CEO, budget 3.00 USD pris sur l'enveloppe expériences (reste 17.00 USD) ; aucun revenu comptabilisé |
| 2 | Enregistrer une recette réelle simulée de 30 USD | ✅ | Recette simulée de 30.00 USD encaissée sur A (écriture je_ce39fcc0f52f1a64, facture paid) ; saisie par un agent refusée (permission_denied) ; double saisie refusée (duplicate_transaction) |
| 3 | Enregistrer 5 USD de dépenses | ✅ | 5 USD d'un coup refusés par le plafond quotidien de 2 USD ; 5 USD dépensés sur 3 jours simulés (2 + 2 + 1) ; total des charges 5.00 USD |
| 4 | Calculer le bénéfice net | ✅ | Bénéfice net = revenus 30.00 USD − dépenses 5.00 USD = 25.00 USD |
| 5 | Calculer les bénéfices distribuables | ✅ | Distribuable = min(bénéfice non réparti 25.00 USD, trésorerie de projet balayable 25.00 USD) = 25.00 USD — le budget interne alloué à A (3 USD) n'est pas un bénéfice |
| 6 | Répartir le bénéfice selon la politique | ✅ | Politique v1 (40/25/15/20) : développement 10.00 USD, nouvelles entreprises 6.25 USD, agents 3.75 USD, réserve 5.00 USD ; tentative de répartir 25.01 USD refusée ; revenus inchangés |
| 7 | Proposition d'investissement pour l'entreprise A | ✅ | Proposition inv_86a5b933b6850151 (4 USD, scénarios 0 / 6 / 15 USD, retour 2 mois) refusée tant que A n'était pas rentable, puis acceptée et exécutée : fonds développement 10 → 6 USD |
| 8 | Proposition de nouvelle entreprise B | ✅ | Proposition de 7 USD refusée (plafond par expérience 5 USD) ; proposition de 3 USD exécutée : entreprise B prj_84fad40f695c2379 créée avec 3 USD de budget, 0 revenu |
| 9 | Proposition de recrutement d'un agent | ✅ | Recrutement avec permission de gouvernance refusé ; agent SEO Specialist (agt_0af7c4a55ab76961) recruté avec un plafond IA de 2.00 USD transféré du fonds agents vers l'enveloppe IA |
| 10 | Vérifier que la trésorerie reste cohérente | ✅ | Trésorerie 75.00 USD = capital 50 + revenus 30 − charges 5 ; balance générale nulle ; audit financier PASS (25 contrôles dont 6 sondes) |
| 11 | Vérifier que les investissements ne sont pas des revenus | ✅ | 9.00 USD investis (A 4 + B 3 + recrutement 2) : revenus toujours 30.00 USD, aucun investissement ne touche le compte de résultat, B affiche 0 revenu ; écriture déguisée refusée par la base (internal_transfer_cannot_touch_pnl) ; audit réinvestissement PASS |
| 12 | Vérifier que la réserve reste protégée | ✅ | Réserve initiale 15.00 USD et réserve sur bénéfices 5.00 USD intactes ; tentatives refusées : {'ecriture_directe': 'protected_reserve', 'reaffectation': 'permission_denied', 'financement_projet': 'validation_error', 'outil_depense': 'invalid_tool_input'} |
| 13 | Redémarrer et vérifier la conservation des données | ✅ | Après fermeture et réouverture : 16 tables et tous les soldes identiques (11 écritures, 3 investissements, 9 agents) ; chaînes d'empreintes intactes ; ouverture de la base de scénario comme base réelle refusée ; base réelle inchangée (absente) ; toutes les écritures marquées « simulated » |

## Situation finale

- Capital : 50.00 USD — trésorerie totale : 75.00 USD
- Revenus encaissés : 30.00 USD — charges : 5.00 USD — bénéfice net : 25.00 USD
- Réserve protégée : 15.00 USD — réserve sur bénéfices : 5.00 USD
- Investissements (transferts internes) : 9.00 USD
- Équation comptable : cohérente

## Soldes des comptes (centimes)

| Compte | Solde |
|---|---:|
| `asset:cash:envelope:ai` | 1200 |
| `asset:cash:envelope:experiments` | 1700 |
| `asset:cash:envelope:tools` | 500 |
| `asset:cash:fund:agents` | 175 |
| `asset:cash:fund:growth` | 600 |
| `asset:cash:fund:new_ventures` | 325 |
| `asset:cash:project:prj_506f986a25f47df6` | 700 |
| `asset:cash:project:prj_84fad40f695c2379` | 300 |
| `asset:cash:reserve:profit` | 500 |
| `asset:cash:reserve:protected` | 1500 |
| `equity:capital` | -5000 |
| `expense:fees` | 100 |
| `expense:marketing` | 200 |
| `expense:tools` | 200 |
| `revenue:sales` | -3000 |
