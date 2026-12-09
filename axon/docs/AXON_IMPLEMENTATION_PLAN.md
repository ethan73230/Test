# AXON — plan de mise en œuvre et registre des tâches

Dernière mise à jour : 2026-12-09. Statuts : `backlog` · `en cours` · `implémenté` · `vérifié` · `bloqué`.
Une tâche n'est `vérifié` que si son test d'acceptation passe ; un test sur fixture ne vaut pas intégration réelle.

## 0. Constats de référence (audit du 2026-12-08)

- **Aucune base de code AXON existante n'a été trouvée.** Le fichier fourni ne contenait que la directive ; le seul
  dépôt GitHub accessible (`ethan73230/Test`) contient un bot de paper trading d'actions US (Yahoo Finance, GitHub
  Actions), un tableau de bord statique basé sur les skills MIT `day-trader-skill`, et deux sites sans rapport.
  Aucun mot « AXON », aucune crypto, aucun backend, aucune base de données. Décision de l'utilisateur : **créer AXON de zéro**.
  Conséquence : il n'existe ni identité visuelle ni écran de chargement à « préserver » ; ceux de ce dépôt sont nouveaux.
- **Pack visuel reçu** (`Gmail_4.zip`, 8 captures) : écrans de terminal financier multi-actifs (horloge multi-villes,
  graphiques comparatifs normalisés avec remplissage vert/rouge, tableaux denses à cellules colorées, treemap sectorielle,
  graphique avec Fibonacci/éventails, panneaux à barre de titre). Aucune capture crypto ; les références numérotées
  01–13 citées par la directive (heatmap de carnet, footprint, surface de volatilité, etc.) **ne sont pas dans le pack**.
  Utilisation : structure visuelle uniquement (densité, fond quasi noir, codes de fonction, barre d'horloges, bandes de
  panneaux). Aucune marque, aucun logo, aucune donnée du pack n'est reprise.
- **Environnement de développement** : réseau sortant restreint aux registres de paquets. Coinbase, Kraken, Bybit, OKX et
  Hyperliquid sont injoignables depuis ici (preuve : `docs/evidence/smoke_live_20261209T064610Z.json`). Les adaptateurs
  sont donc écrits d'après la documentation officielle et testés sur fixtures ; ils restent `verified_live=False`.

## 1. Architecture (Vague A)

```
fournisseur ──REST──▶ adaptateur (parse strict, Decimal, capacités, santé)
                         │ ValidationError → quarantaine (table quarantine)
                         ▼
                  enveloppe d'événement (event_id déterministe, event_time / received_at / available_at)
                         ▼
                  SQLite : raw_events ─1:1─ trades (unicité instrument+trade_id), coverage, official_candles
                         ▼
                  analytique déterministe (CandleAggregator, L2Book)
                         ▼
                  API FastAPI /api/* (bloc meta : mode, qualité, couverture, fraîcheur)
                         ▼
                  UI statique (lightweight-charts, Apache-2.0, attribution TradingView affichée)
```

Décisions et compromis :

| Décision | Raison | Compromis / sortie |
|---|---|---|
| Python 3.11+ / FastAPI / SQLite | stack minimale, Decimal natif, tests rapides, aucun service à installer | passage à PostgreSQL+Timescale quand la charge mesurée le justifie (schéma portable, prix en TEXT décimal) |
| REST en interrogation bornée d'abord, WebSocket ensuite | vérifiable sur fixtures, détection de trous par contiguïté des trade_id | latence de 2 s ; WS = prochaine tranche (Vague A-2) |
| Bougies agrégées localement depuis les transactions | contrôle total : vide vs trou vs avant-historique, corrections tardives | historique limité à la durée de collecte ; backfill officiel prévu (table `official_candles` prête) |
| UI sans étape de build (HTML/CSS/JS + lib vendorisée) | zéro dépendance front, auditabilité | à migrer vers un bundler typé quand l'UI dépassera ~3 modules |
| lightweight-charts 4.2.3 | licence Apache-2.0, canvas, performant | pas de heatmap/footprint natifs : rendu canvas dédié prévu en Vague B |
| Mode `demo` séparé (base `axon_demo.db`) | captures et tests hors ligne | données synthétiques **étiquetées partout**, jamais mélangées au mode live |

## 2. Registre des tâches

| ID | Tâche | Statut | Preuve / blocage |
|---|---|---|---|
| A.1 | Audit dépôt + pack visuel | vérifié | §0 ci-dessus |
| A.2 | Registre d'instruments (actif par chaîne+contrat, inverse/linéaire, mapping de symboles) | vérifié | `tests/test_domain.py` (8 tests) |
| A.3 | Enveloppe d'événements, validation Decimal, quarantaine, dédup déterministe | vérifié | `tests/test_domain.py`, `tests/test_storage_ingest_api.py` |
| A.4 | Stockage SQLite + migrations up/down | vérifié | `test_migrations_up_down_up` |
| A.5 | Agrégation de bougies (1s→1w), vide/trou/avant-historique/partiel, corrections tardives | vérifié | `tests/test_candles.py` (10 tests) |
| A.6 | Carnet L2 snapshot/delta, trou de séquence → invalidation → resnapshot + rejeu | vérifié (moteur) | `tests/test_orderbook.py` ; **aucun flux L2 réel branché** |
| A.7 | Adaptateur Coinbase REST (trades, candles, backfill paginé) | vérifié en direct (parsing, contiguïté) | `docs/evidence/smoke_live_20261209T090807Z_user_windows.json` ; cohérence des bougies à relancer |
| A.8 | Adaptateur Kraken REST (trades, OHLC) | vérifié en direct | idem |
| A.9 | Ingestion bornée, backoff+jitter, circuit breaker, couverture | implémenté | `test_ingest_dedup_coverage_and_gap_detection` ; boucle réelle non exercée en direct |
| A.10 | API santé/instruments/bougies/trades/résumé | vérifié | `tests/test_storage_ingest_api.py` |
| A.11 | Console de démarrage à états réels, espace de travail, palette de commandes | vérifié (démo + live hors ligne) | `docs/evidence/screenshots/*.png` |
| A.12a | Carnet L2 Kraken WS v2 (profondeur 25), empreinte CRC32, troncature, resouscription sur empreinte fausse, reconnexion | implémenté ; vérifié contre serveur local | `tests/test_kraken_book.py` (7 tests dont bout en bout) ; **vérification en direct : `scripts.smoke_live` → `kraken_ws_book`** |
| A.12b | Carnet Coinbase | bloqué (choix assumé) | `level2` exige une authentification ; `level2_batch` public sans séquence ni empreinte → pas de détection de pertes ; affiché « indisponible » avec la raison |
| A.12c | Transactions par WebSocket (Coinbase `matches`, Kraken `trade`) | backlog | l'interrogation REST est vérifiée en direct et suffit pour l'instant |
| A.13 | Métadonnées instruments depuis Coinbase `/products` et Kraken `/AssetPairs` | backlog | valeurs d'amorçage dans `axon/domain/seed.py` |
| A.14 | Backfill de bougies officielles + contrôle de cohérence | backlog | table et fonction `check_against_official` prêtes |
| A.15 | Mesures p50/p95/p99 ingestion→affichage | backlog | p50 événement→ingestion seulement |
| A.16 | Redimensionnement/ancrage des panneaux, dispositions enregistrées | backlog | seules la sélection et l'unité de temps sont persistées |
| A.17 | Outils de dessin, indicateurs (SMA/EMA/RSI/VWAP…) | backlog | |
| B–G | Modules 01–15, agents, paper, risque | backlog | voir §3 |

## 3. Vagues suivantes (ordre de dépendance)

1. **A-2** : vérification en direct (smoke test sur une machine connectée) → WebSocket Coinbase/Kraken → métadonnées
   d'instruments → backfill officiel → mesures de latence. Porte : intégrité bougies/carnet vérifiée **sur données réelles**.
2. **B** : 01 LIQ heatmap (rendu canvas par tuiles, depuis `L2Book`), 03 FLOW footprint/CVD (le volume à côté inconnu est
   déjà suivi par bougie), 11 XVEN (Coinbase vs Kraken déjà dans le registre), puis 05 DERIV et 02 liquidations — qui
   exigent d'ajouter une plateforme de dérivés (Bybit/OKX/Hyperliquid, disponibilité en France à vérifier).
3. **C** : 04, 06, 07, 08, 12 — chacun bloqué par un choix de fournisseur sous licence (clé API, conditions de redistribution).
4. **D** : 09 MEM, 10 REGIME — la requête point-in-time `as_of` (sur `available_at`) existe déjà et est testée.
5. **E** : 13 LAB, 14 ORACLE.
6. **F** : 15 ALPHA, agents, paper, risque, kill switch.
7. **G** : finition, E2E, charge, sécurité.

## 4. Rollback

Projet neuf, indépendant de tout dépôt existant : rien à défaire ailleurs. Base : `Store.migrate(0)` exécute les `down`
dans l'ordre inverse ; ou supprimer `axon_live.db` / `axon_demo.db` (aucune donnée irremplaçable : tout est re-collectable).
