# AXON — terminal de recherche crypto (Vague A)

Ce dépôt contient la première tranche verticale d'AXON : registre d'instruments, contrats d'adaptateurs, ingestion
Coinbase/Kraken (REST public, sans clé), stockage validé, bougies agrégées depuis les transactions, moteur de carnet L2,
API et espace de travail web avec console de démarrage à états réels.

**Aucun ordre, paper ou réel, ne peut être passé : ces capacités n'existent pas encore dans le code.**
Rien ici n'est un conseil financier ; la rentabilité d'une stratégie est une hypothèse à mesurer.

## Démarrer

```bash
python -m venv .venv && source .venv/bin/activate        # Windows : .venv\Scripts\activate
pip install -e ".[dev]"
python -m pytest -q                                      # 42 tests, hors ligne

# 1) vérifier les API réelles (lecture seule, sans clé) — À FAIRE EN PREMIER
python -m scripts.smoke_live                             # rapport dans docs/evidence/

# 2a) mode live : collecte réelle Coinbase + Kraken
AXON_MODE=live uvicorn axon.api.app:create_app --factory --port 8000

# 2b) mode démo isolé : données synthétiques étiquetées, base séparée axon_demo.db
AXON_MODE=demo uvicorn axon.api.app:create_app --factory --port 8001
```

Ouvrir http://localhost:8000. Raccourcis : `Ctrl+K` palette, `/` ligne de commande, `Échap` fermer.

Variables : `AXON_MODE` (`live` | `demo`, défaut `live`), `AXON_DB` (chemin SQLite, défaut `axon_<mode>.db`).
Aucune variable secrète n'est utilisée.

## Structure

```
axon/domain     instruments, enveloppe d'événements, univers initial
axon/market     CandleAggregator, L2Book
axon/adapters   contrats + Coinbase + Kraken + backoff/circuit breaker
axon/storage    SQLite + migrations réversibles
axon/ingest     ingestion bornée, couverture ; générateur démo
axon/api        FastAPI
web/            UI statique ; vendor/ = lightweight-charts 4.2.3 (Apache-2.0)
fixtures/       réponses au format documenté des fournisseurs
docs/           plan, catalogue de données, politique de risque, matrice d'acceptation, preuves
scripts/        test de fumée en direct
```

## Limites actuelles

- Les adaptateurs n'ont **pas** encore été vérifiés contre les API réelles (réseau bloqué dans l'environnement où ils ont
  été écrits). Lancer `scripts.smoke_live` d'abord ; en cas d'écart, corriger l'adaptateur avant de faire confiance aux données.
- L'historique commence au lancement de la collecte (pas de backfill) ; la vue 1d n'a de sens qu'après plusieurs jours.
- Interrogation REST toutes les ~2 s : pas encore de WebSocket, ni de carnet L2 réel.
- Les 15 modules d'intelligence, les agents, le paper trading et le risque sont au backlog (`docs/AXON_IMPLEMENTATION_PLAN.md`).

## Rollback

Projet autonome. `python -c "from axon.storage.db import Store; Store('axon_live.db').migrate(0)"` annule le schéma ;
supprimer les fichiers `axon_*.db` remet à zéro.

Graphiques : [TradingView Lightweight Charts™](https://www.tradingview.com/) — Copyright TradingView, Inc., Apache-2.0.
