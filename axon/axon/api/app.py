"""API HTTP AXON (Vague A). Routes internes, pas des endpoints de fournisseurs.

Chaque réponse porte un bloc `meta` : schema_version, as_of, mode, source_ids, quality, coverage, freshness.
Modes : `live` (adaptateurs publics réels), `demo` (fixtures synthétiques étiquetées).
"""
from __future__ import annotations

import asyncio
import os
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from ..adapters.base import HealthStatus
from ..domain.seed import build_registry
from ..market.candles import INTERVALS, CandleAggregator
from ..storage.db import Store

SCHEMA_VERSION = 1
WEB_DIR = Path(__file__).resolve().parents[2] / "web"
MAX_CANDLES = 2000


class Runtime:
    def __init__(self, mode: str, db_path: str) -> None:
        self.mode = mode
        self.registry = build_registry()
        self.store = Store(db_path)
        self.store.upsert_instruments(self.registry.instruments.values())
        self.ingestors = []
        self.book_feed = None          # KrakenBookFeed en mode live
        self.books: dict = {}          # instrument_id → ChecksummedBook
        self.tasks: list[asyncio.Task] = []
        self.started_at = datetime.now(timezone.utc)


def error(status: int, code: str, message: str):
    raise HTTPException(status_code=status, detail={"code": code, "message": message})


def create_app(mode: str | None = None, db_path: str | None = None, start_ingest: bool = True) -> FastAPI:
    mode = mode or os.environ.get("AXON_MODE", "live")
    if mode not in ("live", "demo"):
        raise ValueError("AXON_MODE doit valoir live ou demo")
    db_path = db_path or os.environ.get("AXON_DB", f"axon_{mode}.db")

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        rt = Runtime(mode, db_path)
        app.state.rt = rt
        if mode == "demo":
            from ..ingest.demo import load_demo
            if rt.store.counts()["trades"] == 0:
                load_demo(rt.store, rt.registry, datetime.now(timezone.utc))
        elif start_ingest:
            from ..adapters.coinbase import CoinbaseAdapter
            from ..adapters.kraken import KrakenAdapter
            from ..ingest.service import TradeIngestor
            from ..adapters.kraken_ws import ChecksummedBook, KrakenBookFeed, exponent_of
            ws_books = {}
            for inst in rt.registry.instruments.values():
                if inst.venue_id == "kraken":
                    book = ChecksummedBook(inst.instrument_id, depth=25, price_exp=exponent_of(inst.tick_size),
                                           qty_exp=exponent_of(inst.lot_size))
                    rt.books[inst.instrument_id] = book
                    ws_books[f"{inst.base_asset.upper()}/USD"] = book
            ws_url = os.environ.get("AXON_KRAKEN_WS_URL")  # surcharge réservée aux tests locaux
            rt.book_feed = KrakenBookFeed(ws_books, depth=25, **({"url": ws_url} if ws_url else {}))
            rt.tasks.append(asyncio.create_task(rt.book_feed.run()))
            for adapter in (CoinbaseAdapter(), KrakenAdapter()):
                insts = [i for i in rt.registry.instruments.values() if i.venue_id == adapter.info.venue_id]
                ing = TradeIngestor(rt.store, adapter, insts)
                rt.ingestors.append(ing)
                rt.tasks.append(asyncio.create_task(ing.run()))
        yield
        for ing in rt.ingestors:
            ing.stop()
        if rt.book_feed:
            rt.book_feed.stop()
        for t in rt.tasks:
            t.cancel()

    app = FastAPI(title="AXON", version="0.1.0", lifespan=lifespan)

    def rt() -> Runtime:
        return app.state.rt

    def meta(**kw) -> dict:
        base = {"schema_version": SCHEMA_VERSION, "as_of": datetime.now(timezone.utc).isoformat(), "mode": rt().mode,
                "estimated": False}
        base.update(kw)
        return base

    # ------------------------------------------------------------------ santé / démarrage
    @app.get("/api/health")
    def health():
        r = rt()
        comps = []
        try:
            r.store.ping()
            counts = r.store.counts()
            comps.append({"id": "database", "label": "Base de données", "status": "READY",
                          "detail": f"SQLite · {counts['trades']} transactions · {counts['quarantine']} en quarantaine"})
        except Exception as e:  # noqa: BLE001
            comps.append({"id": "database", "label": "Base de données", "status": "OFFLINE", "detail": str(e)[:200]})
            counts = {}
        if r.mode == "demo":
            comps.append({"id": "ingest", "label": "Ingestion marché", "status": "DEGRADED",
                          "detail": "Mode DÉMO : fixtures synthétiques, aucune donnée de marché réelle"})
        else:
            for ing in r.ingestors:
                h = ing.adapter.health
                status = h.status.value if h.status is not HealthStatus.UNKNOWN else "DEGRADED"
                detail = (f"dernier succès {h.last_success.isoformat()}" if h.last_success else "jamais joint") + \
                         (f" · erreur : {h.last_error}" if h.last_error else "")
                comps.append({"id": f"ingest:{ing.adapter.info.source_id}", "label": f"Ingestion {ing.adapter.info.venue_id}",
                              "status": status, "detail": detail,
                              "streams": [s.as_dict() for s in ing.states.values()]})
        if r.book_feed is not None:
            h = r.book_feed.health
            live = [b for b in r.books.values() if b.usable]
            status = "OFFLINE" if h.status.value == "OFFLINE" else ("READY" if len(live) == len(r.books) else "DEGRADED")
            comps.append({"id": "book:kraken", "label": "Carnet kraken (WS)", "status": status,
                          "detail": f"{len(live)}/{len(r.books)} carnets valides · empreintes OK "
                                    f"{sum(b.checksum_ok for b in r.books.values())} / fausses "
                                    f"{sum(b.checksum_fail for b in r.books.values())} · reconnexions {r.book_feed.reconnects}"
                                    + (f" · erreur : {h.last_error}" if h.last_error else "")})
        hist = "READY" if counts.get("trades") else "DEGRADED"
        comps.append({"id": "history", "label": "Stockage historique", "status": hist,
                      "detail": "transactions agrégées localement ; pas de backfill long en Vague A"})
        for cid, label, why in (
            ("agents", "Agents d'intelligence", "non implémentés (Vague F)"),
            ("risk", "Contrôle de risque", "non implémenté (Vague F) — aucun ordre possible"),
            ("paper", "Exécution paper", "non implémentée (Vague F)"),
            ("live_exec", "Exécution réelle", "désactivée par politique ; aucune clé, aucun chemin de code"),
        ):
            comps.append({"id": cid, "label": label, "status": "DISABLED", "detail": why})
        return {"meta": meta(), "components": comps}

    # ------------------------------------------------------------------ marché
    @app.get("/api/market/instruments")
    def instruments():
        out = []
        for i in rt().registry.instruments.values():
            out.append({"instrument_id": i.instrument_id, "venue_id": i.venue_id, "venue_symbol": i.venue_symbol,
                        "kind": i.kind.value, "base": i.base_asset, "quote": i.quote_asset, "settle": i.settle_asset,
                        "tick_size": str(i.tick_size), "lot_size": str(i.lot_size),
                        "contract_type": i.contract_type.value, "status": i.status.value})
        return {"meta": meta(source_ids=["registry.seed"]), "data": out}

    def _inst(instrument_id: str):
        inst = rt().registry.instruments.get(instrument_id)
        if not inst:
            error(404, "unsupported", f"instrument inconnu : {instrument_id}")
        return inst

    @app.get("/api/market/candles")
    def candles(instrument_id: str, interval: str = "1m", start: int | None = None, end: int | None = None,
                as_of: int | None = Query(None, description="date limite de disponibilité (Unix s) pour le rejeu")):
        _inst(instrument_id)
        if interval not in INTERVALS:
            error(400, "unsupported", f"unité de temps non prise en charge : {interval}")
        now = datetime.now(timezone.utc)
        if as_of is not None:
            now = min(now, datetime.fromtimestamp(as_of, tz=timezone.utc))
        secs = INTERVALS[interval]
        end_dt = datetime.fromtimestamp(end, tz=timezone.utc) if end is not None else now
        start_dt = datetime.fromtimestamp(start, tz=timezone.utc) if start is not None else end_dt - timedelta(seconds=secs * 300)
        if start_dt >= end_dt:
            error(400, "invalid_range", "start doit précéder end")
        if (end_dt - start_dt).total_seconds() / secs > MAX_CANDLES:
            error(400, "invalid_range", f"au plus {MAX_CANDLES} bougies par requête ; paginer")
        store = rt().store
        trades = store.trades(instrument_id, start_dt.timestamp(), end_dt.timestamp(),
                              as_of=now if as_of is not None else None)
        agg = CandleAggregator(interval)
        for t in trades:
            agg.add(t)
        cov = [(datetime.fromtimestamp(a, tz=timezone.utc), datetime.fromtimestamp(b, tz=timezone.utc))
               for a, b in store.coverage(instrument_id)]
        series = agg.series(start_dt, min(end_dt, now), now, cov)
        statuses = {}
        for c in series:
            statuses[c.status] = statuses.get(c.status, 0) + 1
        last_t = trades[-1].event_time if trades else None
        return {"meta": meta(source_ids=["demo.fixture" if rt().mode == "demo" else f"{instrument_id.split(':')[0]}.rest"],
                             quality="fixture" if rt().mode == "demo" else "ok",
                             coverage={"segments": [(a.isoformat(), b.isoformat()) for a, b in cov][-20:],
                                       "bucket_status_counts": statuses},
                             freshness={"last_trade_time": last_t.isoformat() if last_t else None,
                                        "age_s": (now - last_t).total_seconds() if last_t else None},
                             method="agrégation locale des transactions ; ouverture/clôture par (heure, séquence)"),
                "data": [c.as_dict() for c in series]}

    @app.get("/api/market/trades")
    def trades(instrument_id: str, limit: int = Query(50, ge=1, le=500)):
        _inst(instrument_id)
        rows = rt().store.last_trades(instrument_id, limit)
        return {"meta": meta(quality="fixture" if rt().mode == "demo" else "ok",
                             aggressor_method="côté taker fourni par la plateforme (Coinbase : opposé du côté maker)"),
                "data": rows}

    @app.get("/api/market/book")
    def book(instrument_id: str, levels: int = Query(25, ge=1, le=100)):
        inst = _inst(instrument_id)
        b = rt().books.get(instrument_id)
        if b is None:
            reason = ("Coinbase : le canal level2 exige une authentification et level2_batch (public) n'a ni "
                      "séquence ni empreinte, donc aucune détection de mise à jour perdue ; non branché."
                      if inst.venue_id == "coinbase" else "aucun flux de carnet pour cet instrument")
            if rt().mode == "demo":
                reason = "mode DÉMO : aucun carnet simulé n'est affiché"
            error(503, "unavailable", reason)
        now = datetime.now(timezone.utc)
        age = (now - b.last_received_at).total_seconds() if b.last_received_at else None  # heure de réception locale
        usable = b.usable and age is not None and age < 10
        bands = {}
        if usable:
            for bps in (10, 25, 50):
                bid, ask = b.depth_within_bps(Decimal(bps))
                imb = b.imbalance(Decimal(bps))
                bands[str(bps)] = {"bid_notional": str(bid), "ask_notional": str(ask),
                                   "imbalance": None if imb is None else str(imb)}
        return {"meta": meta(source_ids=["kraken.spot.ws.book"], quality="ok" if usable else "stale_or_invalid",
                             freshness={"last_received_at": b.last_received_at.isoformat() if b.last_received_at else None,
                                        "age_s": age, "basis": "heure de réception locale"},
                             method="carnet L2 Kraken WS v2 tronqué à la profondeur souscrite, validé par CRC32"),
                "data": {**b.stats(), "usable": usable,
                         "levels": b.levels(levels) if usable else {"bids": [], "asks": []},
                         "mid": str(b.mid()) if usable and b.mid() else None,
                         "spread_bps": str(b.spread_bps()) if usable and b.spread_bps() is not None else None,
                         "bands_bps": bands}}

    @app.get("/api/market/summary")
    def summary():
        """Barre d'état : dernier prix par instrument et variation sur la fenêtre réellement couverte."""
        store = rt().store
        now = datetime.now(timezone.utc)
        out = []
        for i in rt().registry.instruments.values():
            last = store.last_trades(i.instrument_id, 1)
            if not last:
                out.append({"instrument_id": i.instrument_id, "status": "unavailable"})
                continue
            lt = datetime.fromisoformat(last[0]["event_time"])
            window_start = now - timedelta(hours=24)
            first = store.trades(i.instrument_id, window_start.timestamp(), now.timestamp(), limit=1)
            first_px = first[0].price if first else None
            last_px = Decimal(last[0]["price"])
            cov = store.coverage(i.instrument_id)
            covered_from = min((a for a, _ in cov), default=None)
            out.append({
                "instrument_id": i.instrument_id, "last": str(last_px), "last_time": lt.isoformat(),
                "age_s": (now - lt).total_seconds(),
                "change_pct": str(((last_px / first_px) - 1) * 100) if first_px else None,
                "change_window_from": first[0].event_time.isoformat() if first else None,
                "covered_from": datetime.fromtimestamp(covered_from, tz=timezone.utc).isoformat() if covered_from else None,
                "status": "stale" if (now - lt).total_seconds() > 60 else "fresh",
            })
        return {"meta": meta(quality="fixture" if rt().mode == "demo" else "ok"), "data": out}

    @app.exception_handler(HTTPException)
    async def http_err(_, exc: HTTPException):
        return JSONResponse(status_code=exc.status_code, content={"error": exc.detail})

    # ------------------------------------------------------------------ UI statique
    if WEB_DIR.exists():
        app.mount("/static", StaticFiles(directory=WEB_DIR), name="static")

        @app.get("/")
        def index():
            return FileResponse(WEB_DIR / "index.html")

    return app


