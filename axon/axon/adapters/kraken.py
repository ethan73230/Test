"""Kraken Spot — API REST publique.

Sources vérifiées (docs.kraken.com, consultées le 2026-12-08) :
- GET /0/public/Trades?pair=&since=&count= : chaque transaction =
  [price, volume, time (Unix s fractionnaire), "b"|"s", "m"|"l", misc, trade_id] ; `last` = curseur à
  réutiliser comme `since` (unité différente de `time`). "b"/"s" = côté de l'agresseur (taker).
- GET /0/public/OHLC : [time, open, high, low, close, vwap, volume, count] ; la dernière entrée
  est l'intervalle en cours (non engagé) — d'après la documentation Kraken, à confirmer par test de fumée.
Non vérifié en direct depuis l'environnement de développement : `verified_live=False`.
"""
from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from decimal import Decimal

import httpx

from ..domain.events import Side, Trade, ValidationError, dec
from .base import AdapterError, AdapterHealth, AdapterInfo, Capability

BASE_URL = "https://api.kraken.com"
INTERVALS_MIN = (1, 5, 15, 30, 60, 240, 1440, 10080, 21600)

INFO = AdapterInfo(
    source_id="kraken.spot.rest",
    venue_id="kraken",
    capabilities=frozenset({Capability.TRADES_REST, Capability.CANDLES_REST, Capability.AGGRESSOR_SIDE}),
    auth_required=False,
    docs_url="https://docs.kraken.com/api/docs/rest-api/get-recent-trades",
    rate_limit_note="Compteur d'appels publics par IP (voir docs Kraken) ; AXON interroge au plus 1 req/s.",
    candle_granularities_s=tuple(m * 60 for m in INTERVALS_MIN),
)


def _result(body: dict) -> dict:
    if not isinstance(body, dict):
        raise AdapterError("malformed", "réponse non-objet")
    errs = body.get("error") or []
    if errs:
        kind = "rate_limited" if any("Rate limit" in e or "Too many" in e for e in errs) else "unavailable"
        raise AdapterError(kind, "; ".join(errs))
    res = body.get("result")
    if not isinstance(res, dict):
        raise AdapterError("malformed", "champ result absent")
    return res


def _pair_rows(res: dict) -> list:
    keys = [k for k in res if k != "last"]
    if len(keys) != 1:
        raise AdapterError("malformed", f"clés de paire inattendues {keys}")
    return res[keys[0]]


def parse_trade(row: list, instrument_id: str) -> Trade:
    if not isinstance(row, list) or len(row) < 7:
        raise ValidationError(f"transaction mal formée {row!r}")
    price, vol, ts, bs, _ml, _misc, tid = row[:7]
    if isinstance(ts, float):
        raise ValidationError("horodatage flottant : décoder le JSON avec parse_float=Decimal")
    t = Decimal(str(ts))
    aggressor = {"b": Side.BUY, "s": Side.SELL}.get(bs, Side.UNKNOWN)
    return Trade(
        instrument_id=instrument_id,
        venue_trade_id=str(int(tid)),
        price=dec(price, "price"),
        size=dec(vol, "volume"),
        aggressor=aggressor,
        event_time=datetime.fromtimestamp(float(t), tz=timezone.utc),
        sequence=int(tid),
    )


def parse_ohlc(rows: list) -> list[dict]:
    out = []
    for i, row in enumerate(rows):
        if not isinstance(row, list) or len(row) < 8:
            raise ValidationError(f"OHLC mal formé {row!r}")
        t, o, h, l_, c, _vwap, v, n = row[:8]
        out.append({"t": int(t), "open": Decimal(o), "high": Decimal(h), "low": Decimal(l_),
                    "close": Decimal(c), "volume": Decimal(v), "count": int(n),
                    "incomplete": i == len(rows) - 1})
    return out


class KrakenAdapter:
    info = INFO

    def __init__(self, client: httpx.AsyncClient | None = None) -> None:
        self.client = client or httpx.AsyncClient(base_url=BASE_URL, timeout=10.0,
                                                  headers={"User-Agent": "AXON/0.1 (research terminal)"})
        self.health = AdapterHealth(INFO.source_id)

    async def _get(self, path: str, params: dict) -> dict:
        t0 = time.perf_counter()
        try:
            r = await self.client.get(path, params=params)
        except httpx.HTTPError as e:
            self.health.fail(f"réseau : {type(e).__name__}: {e}")
            raise AdapterError("unavailable", str(e)) from e
        if r.status_code >= 400:
            self.health.fail(f"HTTP {r.status_code}")
            raise AdapterError("rate_limited" if r.status_code == 429 else "unavailable", f"HTTP {r.status_code}")
        try:
            res = _result(json.loads(r.content, parse_float=Decimal))  # pas de perte de précision
        except AdapterError as e:
            self.health.fail(str(e))
            raise
        self.health.ok((time.perf_counter() - t0) * 1000)
        return res

    async def fetch_trades(self, venue_symbol: str, instrument_id: str, since: str | None = None):
        params: dict = {"pair": venue_symbol, "count": 1000}
        if since:
            params["since"] = since
        res = await self._get("/0/public/Trades", params)
        trades = [parse_trade(row, instrument_id) for row in _pair_rows(res)]
        return trades, str(res.get("last") or since or "")

    async def fetch_candles(self, venue_symbol: str, granularity_s: int, start=None, end=None):
        if granularity_s % 60 or granularity_s // 60 not in INTERVALS_MIN:
            raise AdapterError("unsupported", f"granularité {granularity_s}s non prise en charge")
        params: dict = {"pair": venue_symbol, "interval": granularity_s // 60}
        if start:
            params["since"] = int(start.timestamp())
        res = await self._get("/0/public/OHLC", params)
        return parse_ohlc(_pair_rows(res))
