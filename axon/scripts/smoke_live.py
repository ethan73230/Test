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


def open_diagnostic(trades, minute, official):
    """Teste quelle définition de l'ouverture reproduit la bougie officielle."""
    from decimal import Decimal
    end = minute + timedelta(minutes=1)
    inside = [t for t in trades if minute <= t.event_time < end]
    before = [t for t in trades if t.event_time < minute]
    off = Decimal(str(official["open"]))
    by_time = min(inside, key=lambda t: (t.event_time, int(t.venue_trade_id))) if inside else None
    by_id = min(inside, key=lambda t: int(t.venue_trade_id)) if inside else None
    prev = max(before, key=lambda t: (t.event_time, int(t.venue_trade_id))) if before else None
    first_ts = by_time.event_time if by_time else None
    same_ts = [t for t in inside if t.event_time == first_ts]
    row = lambda t: None if t is None else {"id": t.venue_trade_id, "time": t.event_time.isoformat(), "price": str(t.price)}  # noqa: E731
    return {
        "official_open": str(off),
        "H1_previous_close": row(prev), "H1_matches": prev is not None and prev.price == off,
        "H2_first_by_id": row(by_id), "H2_matches": by_id is not None and by_id.price == off,
        "H3_first_by_time": row(by_time), "H3_matches": by_time is not None and by_time.price == off,
        "trades_sharing_first_timestamp": [row(t) for t in same_ts][:10],
        "id_order_equals_time_order": [t.venue_trade_id for t in sorted(inside, key=lambda t: (t.event_time, int(t.venue_trade_id)))]
                                      == [t.venue_trade_id for t in sorted(inside, key=lambda t: int(t.venue_trade_id))],
        "first_5_in_minute_by_time": [row(t) for t in sorted(inside, key=lambda t: (t.event_time, int(t.venue_trade_id)))[:5]],
        "last_3_before_minute": [row(t) for t in sorted(before, key=lambda t: (t.event_time, int(t.venue_trade_id)))[-3:]],
    }


async def main() -> int:
    report: dict = {"run_at": datetime.now(timezone.utc).isoformat(), "checks": {}}
    ok = True
    cb, kr = CoinbaseAdapter(), KrakenAdapter()
    try:
        now = datetime.now(timezone.utc)
        n_min = 10
        last_closed = bucket_start(now, "1m") - timedelta(minutes=1)   # dernière minute close
        first_min = last_closed - timedelta(minutes=n_min - 1)
        # remonter page par page (en-tête CB-AFTER) jusqu'à couvrir les n_min minutes + la précédente
        trades, cursor, pages = [], None, 0
        while pages < 30:
            page, cursor = await cb.fetch_trades_older("BTC-USD", "coinbase:spot:BTC-USD", cursor)
            pages += 1
            trades += page
            if not page or not cursor or min(t.event_time for t in page) < first_min - timedelta(seconds=30):
                break
            await asyncio.sleep(0.4)   # reste sous les limites de débit publiques
        report["checks"]["coinbase_trades"] = contiguity(trades) | {"pages": pages}
        official = await cb.fetch_candles("BTC-USD", 60, first_min, last_closed + timedelta(minutes=1))
        report["checks"]["coinbase_candle_fields"] = sorted(official[0].keys()) if official else None
        off_by_t = {c["t"]: c for c in official}
        agg = CandleAggregator("1m")
        for t in trades:
            agg.add(t)
        earliest = min(t.event_time for t in trades) if trades else now
        minutes, tally = [], {"compared": 0, "identical": 0, "discriminating": 0,
                              "H1_previous_close": 0, "H2_first_by_id": 0, "H3_first_by_time": 0}
        m = first_min
        while m <= last_closed:
            off = off_by_t.get(int(m.timestamp()))
            if off is None or earliest >= m:
                minutes.append({"minute": m.isoformat(), "skipped": "bougie officielle absente" if off is None else "non couverte"})
            else:
                ours = agg.candle(m, now)
                offs = {k: str(v) for k, v in off.items()}
                issues = check_against_official(ours, offs)
                d = open_diagnostic(trades, m, off)
                tally["compared"] += 1
                tally["identical"] += not issues
                # minute discriminante : la clôture précédente et la 1re transaction ont des prix différents
                disc = bool(d["H1_previous_close"] and d["H3_first_by_time"]
                            and d["H1_previous_close"]["price"] != d["H3_first_by_time"]["price"])
                if disc:
                    tally["discriminating"] += 1
                    for h, key in (("H1_previous_close", "H1_matches"), ("H2_first_by_id", "H2_matches"),
                                   ("H3_first_by_time", "H3_matches")):
                        tally[h] += bool(d[key])
                minutes.append({"minute": m.isoformat(), "n": ours.trade_count, "issues": issues,
                                "official_open": d["official_open"],
                                "prev_close": (d["H1_previous_close"] or {}).get("price"),
                                "first_by_time": (d["H3_first_by_time"] or {}).get("price"),
                                "id_order_equals_time_order": d["id_order_equals_time_order"],
                                "discriminating": disc})
            m += timedelta(minutes=1)
        report["checks"]["coinbase_candle_consistency"] = {"summary": tally, "minutes": minutes}
        if tally["compared"] == 0:
            ok = False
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
    # carnet Kraken WS v2 : 10 s de flux réel, toutes les empreintes CRC32 doivent être justes
    try:
        from decimal import Decimal
        from axon.adapters.kraken_ws import ChecksummedBook, KrakenBookFeed
        books = {"BTC/USD": ChecksummedBook("kraken:spot:BTC-USD", depth=10, price_exp=-1, qty_exp=-8),
                 "ETH/USD": ChecksummedBook("kraken:spot:ETH-USD", depth=10, price_exp=-2, qty_exp=-8),
                 "SOL/USD": ChecksummedBook("kraken:spot:SOL-USD", depth=10, price_exp=-2, qty_exp=-8)}
        feed = KrakenBookFeed(books, depth=10)
        task = asyncio.create_task(feed.run())
        await asyncio.sleep(10)
        feed.stop()
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        report["checks"]["kraken_ws_book"] = {
            sym: b.stats() | {"spread_bps": str(b.spread_bps()) if b.usable and b.spread_bps() is not None else None}
            for sym, b in books.items()} | {"reconnects": feed.reconnects, "resubscribes": feed.resubscribes,
                                             "health": feed.health.as_dict()}
        if any(b.checksum_fail or b.checksum_ok == 0 for b in books.values()):
            ok = False
    except Exception as e:  # noqa: BLE001
        ok = False
        report["checks"]["kraken_ws_error"] = f"{type(e).__name__}: {e}"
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
