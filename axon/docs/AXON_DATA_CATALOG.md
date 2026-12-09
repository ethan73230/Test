# AXON — catalogue de données

Aucune donnée n'est présentée comme active tant qu'un test de fumée en direct n'a pas réussi (`verified_live`).

## Sources

| source_id | Plateforme | Endpoints | Auth | Capacités | Côté agresseur | Statut |
|---|---|---|---|---|---|---|
| `coinbase.exchange.rest` | Coinbase Exchange | `GET /products/{id}/trades`, `GET /products/{id}/candles` | aucune | trades_rest, candles_rest | `side` = côté **maker** → agresseur = opposé | implémenté, **non vérifié en direct** |
| `kraken.spot.rest` | Kraken Spot | `GET /0/public/Trades`, `GET /0/public/OHLC` | aucune | trades_rest, candles_rest | `b`/`s` = côté taker | implémenté, **non vérifié en direct** |
| `demo.fixture` | — | générateur local `axon/ingest/demo.py` (graine 7) | — | trades | aléatoire | **synthétique**, qualité `fixture` |
| `registry.seed` | — | `axon/domain/seed.py` | — | instruments | — | valeurs d'amorçage à remplacer par les métadonnées des plateformes |

Documentation consultée le 2026-12-08 : docs.cdp.coinbase.com (trades, candles), docs.kraken.com (Trades, book v2).
Points relevés : Coinbase limite à 300 bougies par requête et accepte les granularités 60/300/900/3600/21600/86400 s ;
la doc Coinbase décrit tantôt 5 tantôt 6 champs par bougie (les deux sont acceptés et le test de fumée tranche) ;
le curseur `last` de Kraken n'a pas la même unité que `time`. Les pages de limites de débit n'ont pas été lues en détail :
AXON reste sous ~3 req/s par plateforme en attendant.

Identifiants nécessaires : **aucun** pour la Vague A. Aucune variable d'environnement secrète n'est lue.
Variables lues : `AXON_MODE` (`live` | `demo`), `AXON_DB` (chemin SQLite).

## Univers (Vague A)

| instrument_id | venue_symbol | tick | lot | type |
|---|---|---|---|---|
| coinbase:spot:BTC-USD | BTC-USD | 0.01 | 1e-8 | spot |
| coinbase:spot:ETH-USD | ETH-USD | 0.01 | 1e-8 | spot |
| coinbase:spot:SOL-USD | SOL-USD | 0.01 | 1e-8 | spot |
| kraken:spot:BTC-USD | XBTUSD | 0.1 | 1e-8 | spot |
| kraken:spot:ETH-USD | ETHUSD | 0.01 | 1e-8 | spot |
| kraken:spot:SOL-USD | SOLUSD | 0.01 | 1e-8 | spot |

Cotation en **USD** uniquement. USDT/USDC seront des actifs de cotation distincts ; aucune conversion implicite.

## Jeux de données stockés

| Table | Contenu | Clé / unicité | Rétention |
|---|---|---|---|
| `raw_events` | enveloppe complète + payload JSON + provenance | `event_id` (sha256 tronqué de source+type+clé naturelle) | illimitée en Vague A (à borner : voir plan A.15) |
| `trades` | transaction normalisée (prix/taille en TEXT décimal) | `(instrument_id, venue_trade_id)` | idem |
| `coverage` | segments où le flux de transactions est contigu | `(instrument, source, start_ts)` | idem |
| `quarantine` | lignes rejetées + raison | auto | idem |
| `official_candles` | bougies fournisseur, drapeau `incomplete` | `(instrument, source, interval, t)` | prête, non alimentée |

## Sémantique

- **Horodatages** : tous en UTC ; un horodatage sans fuseau est refusé. `event_time` (plateforme) sert à l'analytique,
  `received_at` à la latence, `available_at` aux requêtes point-in-time (`as_of`).
- **Couverture** : un saut de `trade_id` ouvre un nouveau segment. Hypothèse : IDs séquentiels par produit sur les deux
  plateformes — **à confirmer** par `scripts/smoke_live.py` (champ `contiguous`).
- **Statuts de bougie** : `complete`, `incomplete` (en cours), `partial` (transactions présentes mais couverture
  incomplète), `empty` (couvert, aucune transaction), `gap` (non couvert après le début de collecte),
  `before_history` (avant toute collecte). Les intervalles sans transaction n'ont **pas** d'OHLC (aucun forward-fill).
- **Volume** : achat agresseur, vente agresseur et côté inconnu sont comptés séparément.
