"""Test de fumée EN DIRECT, lecture seule, endpoints publics sans clé.

À lancer sur une machine qui a accès à Internet :   python -m scripts.smoke_live
Vérifie les hypothèses que les fixtures ne peuvent pas prouver :
  1. les réponses réelles se parsent sans erreur ;
  2. les trade_id sont contigus par produit (base de la détection de trous) ;
  3. la disposition des bougies Coinbase (5 ou 6 champs) ;
  4. la cohérence bougie officielle vs agrégat de nos transactions sur une minute close ;
  5. la dernière ligne OHLC Kraken correspond bien à l'intervalle en cours.
Écrit un rapport JSON dans docs/evidence/smoke_live_<date>.json. N'envoie aucun ordre.
"""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from axon.adapters.coinbase import CoinbaseAdapter
from axon.adapters.kraken import KrakenAdapter
from axon.market.candles import CandleAggregator, bucket_start, check_against_official


def contiguity(trades):
    ids = sorted(int(t.venue_trade_id) for t in trades)
    holes = [(a, b) for a, b in zip(ids, ids[1:]) if b - a != 1]
    return {"n": len(ids), "min": ids[0] if ids else None, "max": ids[-1] if ids else None, "holes": holes[:10],
            "contiguous": not holes}


async def main() -> int:
    report: dict = {"run_at": datetime.now(timezone.utc).isoformat(), "checks": {}}
    ok = True
    cb, kr = CoinbaseAdapter(), KrakenAdapter()
    try:
        now = datetime.now(timezone.utc)
        minute = bucket_start(now, "1m") - timedelta(minutes=2)   # minute close, à comparer
        # remonter page par page (en-tête CB-AFTER) jusqu'à couvrir toute la minute visée
        trades, cursor, pages = [], None, 0
        while pages < 15:
            page, cursor = await cb.fetch_trades_older("BTC-USD", "coinbase:spot:BTC-USD", cursor)
            pages += 1
            trades += page
            if not page or not cursor or min(t.event_time for t in page) < minute:
                break
            await asyncio.sleep(0.4)   # reste sous les limites de débit publiques
        report["checks"]["coinbase_trades"] = contiguity(trades) | {"pages": pages}
        official = await cb.fetch_candles("BTC-USD", 60, minute, minute + timedelta(minutes=1))
        report["checks"]["coinbase_candle_fields"] = sorted(official[0].keys()) if official else None
        agg = CandleAggregator("1m")
        for t in trades:
            agg.add(t)
        ours = agg.candle(minute, now)
        match = [c for c in official if c["t"] == int(minute.timestamp())]
        covered = bool(trades) and min(t.event_time for t in trades) < minute
        if match and covered:
            report["checks"]["coinbase_candle_consistency"] = {
                "minute": minute.isoformat(), "trades_in_minute": ours.trade_count,
                "ours": {"o": str(ours.open), "h": str(ours.high), "l": str(ours.low), "c": str(ours.close), "v": str(ours.volume)},
                "official": {k: str(v) for k, v in match[0].items()},
                "issues": check_against_official(ours, {k: str(v) for k, v in match[0].items()})}
        else:
            ok = False
            report["checks"]["coinbase_candle_consistency"] = {
                "skipped": f"minute non couverte après {pages} pages", "official_found": bool(match)}
    except Exception as e:  # noqa: BLE001
        ok = False
        report["checks"]["coinbase_error"] = f"{type(e).__name__}: {e}"
    try:
        trades, last = await kr.fetch_trades("XBTUSD", "kraken:spot:BTC-USD")
        report["checks"]["kraken_trades"] = contiguity(trades) | {"last_cursor": last}
        ohlc = await kr.fetch_candles("XBTUSD", 60)
        cur = int(bucket_start(datetime.now(timezone.utc), "1m").timestamp())
        report["checks"]["kraken_ohlc_last_is_current"] = bool(ohlc) and ohlc[-1]["t"] == cur
    except Exception as e:  # noqa: BLE001
        ok = False
        report["checks"]["kraken_error"] = f"{type(e).__name__}: {e}"
    report["health"] = [cb.health.as_dict(), kr.health.as_dict()]
    out = Path("docs/evidence")
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"smoke_live_{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}.json"
    path.write_text(json.dumps(report, indent=2, default=str))
    print(json.dumps(report, indent=2, default=str))
    print(f"\nRapport : {path}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
