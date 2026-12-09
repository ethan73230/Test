# AXON — matrice d'acceptation

Commande : `python -m pytest -q` → **51 passed** (2026-12-09, Python 3.13, environnement hors ligne).
Captures : `docs/evidence/screenshots/` (mode démo étiqueté et mode live hors ligne).
Test de fumée en direct : `docs/evidence/smoke_live_20261209T064610Z.json` → **échec attendu** : hôtes refusés par le proxy
de l'environnement de développement. À relancer sur une machine connectée.

## Plateforme de données (Vague A)

| Exigence de la directive | Test | Résultat |
|---|---|---|
| Actifs par chaîne+contrat ; pas de fusion de tickers identiques | `test_same_ticker_different_contracts_are_not_merged` | ✅ |
| USD/USDT distincts | `test_usdt_and_usd_are_distinct_quotes` | ✅ |
| Conversion inverse vs linéaire | `test_inverse_vs_linear_conversion` | ✅ |
| Identifiants d'origine conservés, mapping résolu | `test_seed_registry_resolves_original_symbols` | ✅ |
| Décimaux exacts ; flottants refusés | `test_decimal_validation_rejects_floats_and_nonpositive`, `test_kraken_trades_taker_side_and_exact_decimals` | ✅ |
| UTC obligatoire | `test_naive_timestamp_rejected` | ✅ |
| Événements malformés mis en quarantaine (rejet typé) | `test_coinbase_malformed_rows_rejected[0-2]`, bougie incohérente + `test_malformed_payload_is_quarantined_and_not_stored` | ✅ |
| Idempotence / déduplication | `test_envelope_is_deterministic_and_dedup_works`, `test_ingest_dedup_coverage_and_gap_detection` | ✅ |
| Point-in-time : rien de futur dans une requête `as_of` | `test_point_in_time_query_excludes_future_availability` | ✅ |
| Migrations réversibles | `test_migrations_up_down_up` | ✅ |
| Bougies : alignement UTC, frontières, semaine au lundi | `test_bucket_alignment_utc_and_week_monday` | ✅ |
| Ouverture/clôture par ordre temporel+séquence, pas d'arrivée | `test_ohlcv_from_trades_with_arrival_out_of_order` | ✅ |
| Vide ≠ trou ; pas de fausse bougie | `test_empty_vs_gap_distinguished_and_no_fake_candles`, `test_buckets_before_any_coverage_are_before_history_not_gap` | ✅ |
| Corrections tardives déterministes | `test_late_trade_produces_deterministic_correction` | ✅ |
| Cohérence avec bougie officielle | `test_consistency_against_official_candle` (fixture) | ✅ fixture / ⏳ direct |
| Carnet : rejeu exact, annulation, nouveau niveau | `test_snapshot_then_contiguous_deltas_reconstruct_exactly` | ✅ |
| Carnet : trou de séquence → invalidation → resnapshot + rejeu du tampon | `test_sequence_gap_invalidates_and_resnapshot_replays_buffer` | ✅ |
| Carnet croisé invalidé | `test_crossed_book_invalidated` | ✅ |
| Déséquilibre avec dénominateur nul | `test_imbalance_and_zero_denominator` | ✅ |
| Limite de débit / panne explicites | `test_rate_limit_and_outage_update_health`, `test_kraken_error_semantics` | ✅ |
| Capacité non prise en charge explicite | `test_unsupported_granularity_is_explicit`, API `7m` → 400 `unsupported` | ✅ |
| Backoff plafonné avec jitter, circuit breaker | `test_backoff_is_capped_and_jittered`, `test_circuit_breaker_opens_then_half_opens` | ✅ |
| Intégration réelle Coinbase/Kraken : parsing, santé | `docs/evidence/smoke_live_20261209T090807Z_user_windows.json` (poste utilisateur) | ✅ **vérifié en direct** (1000 trades chacun, READY, ~70–80 ms) |
| Contiguïté des trade_id (base de la détection de trous) | idem, champ `contiguous` | ✅ **vérifié en direct** sur BTC (Coinbase et Kraken) |
| Disposition des bougies Coinbase | idem : 6 champs avec volume | ✅ vérifié en direct |
| Dernière ligne OHLC Kraken = intervalle en cours | idem | ✅ vérifié en direct |
| Bougie agrégée = bougie officielle Coinbase | `smoke_live.py` avec remontée paginée (CB-AFTER) | ⏳ premier essai sauté (fenêtre trop courte) ; script corrigé, à relancer |

| Carnet Kraken : empreinte CRC32, troncature, qty=0, resouscription | `tests/test_kraken_book.py` (dont bout en bout contre un serveur WebSocket local) | ✅ fixtures · ⏳ direct |
| Fraîcheur du carnet sur l'heure de réception, pas l'heure plateforme | `test_end_to_end_against_local_websocket_server` | ✅ |

## UI

| Exigence | Preuve | Résultat |
|---|---|---|
| Console de démarrage à états réels, pas de fausse coche | `01_boot.png` (démo), `06_boot_live_offline.png` (OFFLINE réels) | ✅ |
| Entrée en mode dégradé lecture seule | bouton « Entrer » actif si la base est READY | ✅ |
| Mode démo visible partout | badge DÉMO + bandeau + `qualité fixture` (`02_workspace_demo.png`) | ✅ |
| Source / fraîcheur / qualité / méthode visibles | barre `chart-meta` | ✅ |
| Rafraîchissement sans réinitialiser le zoom | `setVisibleLogicalRange` restauré ; `05_after_refresh.png`, 0 erreur console | ✅ (vérifié visuellement, pas de test automatisé de plage) |
| Actions non implémentées désactivées avec raison | onglets Heatmap/Footprint/Dérivés/Positions… `disabled` + `title` ; palette indique la vague | ✅ |
| Métrique indisponible affichée comme telle | `07_workspace_live_offline.png` : `n/d`, `indispo.`, message graphique vide | ✅ |
| Couleur jamais seule | ▲/▼, ACHAT/VENTE, signe ± | ✅ |
| Navigation clavier | Ctrl+K, `/`, flèches, Entrée, Échap ; lignes de watchlist focusables | ✅ partiel (pas d'audit lecteur d'écran) |
| Panneaux redimensionnables / dispositions enregistrées | — | ❌ backlog A.16 |

## Modules 01–15

Tous `backlog` : aucune route, aucun outil d'agent, aucune vue. La palette de commandes les liste avec leur vague et
n'ouvre **aucune vue factice**.
