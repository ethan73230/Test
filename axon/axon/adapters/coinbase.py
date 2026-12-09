"""Coinbase Exchange — API REST publique (sans authentification).

Sources vérifiées (docs.cdp.coinbase.com, consultées le 2026-12-08) :
- GET /products/{id}/trades : champs trade_id, side, size, price, time ; pagination before/after/limit.
  `side` est le côté de l'ordre MAKER → le côté agresseur est l'opposé.
- GET /products/{id}/candles : granularity ∈ {60,300,900,3600,21600,86400}, 300 bougies max par requête ;
  éléments [time, low, high, open, close, volume] (la doc décrit parfois 5 champs : les deux formes sont acceptées).
Non vérifié en direct depuis l'environnement de développement (réseau sortant bloqué) : `verified_live=False`.
"""
from __future__ import annotations

import time
from datetime import datetime, timezone
from decimal import Decimal

import httpx

from ..domain.events import Side, Trade, ValidationError, dec
from .base import AdapterError, AdapterHealth, AdapterInfo, Capability

BASE_URL = "https://api.exchange.coinbase.com"
GRANULARITIES = (60, 300, 900, 3600, 21600, 86400)

INFO = AdapterInfo(
    source_id="coinbase.exchange.rest",
    venue_id="coinbase",
    capabilities=frozenset({Capability.TRADES_REST, Capability.CANDLES_REST, Capability.AGGRESSOR_SIDE}),
    auth_required=False,
    docs_url="https://docs.cdp.coinbase.com/exchange/reference/exchangerestapi_getproducttrades",
    rate_limit_note="Limites publiques par IP, voir la page Rate Limits de Coinbase ; AXON interroge au plus 1 req/s par produit.",
    candle_granularities_s=GRANULARITIES,
)


def parse_time(s: str) -> datetime:
    if not isinstance(s, str):
        raise ValidationError(f"time invalide {s!r}")
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        raise ValidationError(f"time invalide {s!r}") from None
    if dt.tzinfo is None:
        raise ValidationError("time sans fuseau")
    return dt.astimezone(timezone.utc)


def parse_trade(raw: dict, instrument_id: str) -> Trade:
    if not isinstance(raw, dict):
        raise ValidationError("transaction non-objet")
    for k in ("trade_id", "side", "size", "price", "time"):
        if k not in raw:
            raise ValidationError(f"champ manquant {k}")
    maker = raw["side"]
    if maker == "buy":
        aggressor = Side.SELL
    elif maker == "sell":
        aggressor = Side.BUY
    else:
        aggressor = Side.UNKNOWN
    return Trade(
        instrument_id=instrument_id,
        venue_trade_id=str(int(raw["trade_id"])),
        price=dec(raw["price"], "price"),
        size=dec(raw["size"], "size"),
        aggressor=aggressor,
        event_time=parse_time(raw["time"]),
        sequence=int(raw["trade_id"]),
    )


def parse_candles(rows: list) -> list[dict]:
    out = []
    for row in rows:
        if not isinstance(row, list) or len(row) not in (5, 6):
            raise ValidationError(f"bougie mal formée {row!r}")
        t, low, high, open_, close = row[:5]
        c = {"t": int(t), "open": Decimal(str(open_)), "high": Decimal(str(high)),
             "low": Decimal(str(low)), "close": Decimal(str(close))}
        if len(row) == 6:
            c["volume"] = Decimal(str(row[5]))
        if not (c["low"] <= min(c["open"], c["close"]) and c["high"] >= max(c["open"], c["close"])):
            raise ValidationError(f"bougie incohérente {row!r}")
        out.append(c)
    return sorted(out, key=lambda c: c["t"])


class CoinbaseAdapter:
    info = INFO

    def __init__(self, client: httpx.AsyncClient | None = None) -> None:
        self.client = client or httpx.AsyncClient(base_url=BASE_URL, timeout=10.0,
                                                  headers={"User-Agent": "AXON/0.1 (research terminal)"})
        self.health = AdapterHealth(INFO.source_id)

    async def _get(self, path: str, params: dict) -> tuple[object, httpx.Response]:
        t0 = time.perf_counter()
        try:
            r = await self.client.get(path, params=params)
        except httpx.HTTPError as e:
            self.health.fail(f"réseau : {type(e).__name__}: {e}")
            raise AdapterError("unavailable", str(e)) from e
        if r.status_code == 429:
            self.health.fail("limite de débit (429)")
            raise AdapterError("rate_limited", "429")
        if r.status_code >= 400:
            self.health.fail(f"HTTP {r.status_code}")
            raise AdapterError("unavailable", f"HTTP {r.status_code}")
        self.health.ok((time.perf_counter() - t0) * 1000)
        return r.json(), r

    async def fetch_trades(self, venue_symbol: str, instrument_id: str, since: str | None = None):
        """Renvoie les transactions plus récentes que l'id `since` (exclu) et le nouveau curseur."""
        params = {"limit": 1000}
        if since:
            params["before"] = since  # Coinbase : `before` = page plus récente que cet id
        body, _ = await self._get(f"/products/{venue_symbol}/trades", params)
        if not isinstance(body, list):
            raise AdapterError("malformed", "réponse trades non-liste")
        trades = [parse_trade(x, instrument_id) for x in body]
        cursor = str(max(int(t.venue_trade_id) for t in trades)) if trades else since
        return trades, cursor

    async def fetch_trades_older(self, venue_symbol: str, instrument_id: str, after: str | None = None):
        """Page plus ancienne (backfill) : `after` = curseur renvoyé par l'en-tête CB-AFTER de la page précédente.

        Renvoie (transactions, curseur de la page encore plus ancienne ou None).
        """
        params: dict = {"limit": 1000}
        if after:
            params["after"] = after
        body, resp = await self._get(f"/products/{venue_symbol}/trades", params)
        if not isinstance(body, list):
            raise AdapterError("malformed", "réponse trades non-liste")
        trades = [parse_trade(x, instrument_id) for x in body]
        return trades, resp.headers.get("cb-after")

    async def fetch_candles(self, venue_symbol: str, granularity_s: int, start=None, end=None):
        if granularity_s not in GRANULARITIES:
            raise AdapterError("unsupported", f"granularité {granularity_s}s non prise en charge")
        params: dict = {"granularity": granularity_s}
        if start and end:
            if (end - start).total_seconds() / granularity_s > 300:
                raise AdapterError("unsupported", "plus de 300 bougies : paginer")
            params |= {"start": start.isoformat(), "end": end.isoformat()}
        body, _ = await self._get(f"/products/{venue_symbol}/candles", params)
        if not isinstance(body, list):
            raise AdapterError("malformed", "réponse candles non-liste")
        return parse_candles(body)
