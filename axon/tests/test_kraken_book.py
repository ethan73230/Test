"""Carnet Kraken WS v2 : empreinte, troncature, suppression, resouscription. Fixtures, pas le flux réel."""
import asyncio
import json
import zlib
from datetime import datetime, timezone
from decimal import Decimal as D

import pytest

from axon.adapters.kraken_ws import ChecksummedBook, KrakenBookFeed, _fmt, exponent_of, kraken_checksum
from axon.market.orderbook import BookState

T = datetime(2026, 12, 9, tzinfo=timezone.utc)


def test_formatting_matches_kraken_guide_examples():
    # exemples du guide Kraken : 45285.2 → 452852 ; 0.00100000 → 100000
    assert _fmt(D("45285.2"), -1) == "452852"
    assert _fmt(D("0.001"), -8) == "100000"          # précision restaurée depuis l'instrument
    assert _fmt(D("1.54571953"), -8) == "154571953"
    assert exponent_of(D("0.1")) == -1 and exponent_of(D("0.00000001")) == -8 and exponent_of(D("0.01")) == -2


def test_checksum_is_crc32_of_asks_then_bids_top10():
    asks = [(D("45285.2"), D("0.001")), (D("45286.4"), D("1.54571953"))]
    bids = [(D("45283.5"), D("0.1")), (D("45283.4"), D("1.54582015"))]
    expected = zlib.crc32(b"452852100000" b"452864154571953" b"45283510000000" b"452834154582015") & 0xFFFFFFFF
    assert kraken_checksum(asks, bids, -1, -8) == expected
    many = [(D(100 + i), D(1)) for i in range(15)]
    assert kraken_checksum(many, [], 0, 0) == kraken_checksum(many[:10], [], 0, 0)   # 10 niveaux seulement


def lv(p, q):
    return {"price": D(p), "qty": D(q)}


def snap_msg(book_levels_bids, book_levels_asks, exp=(-1, -8)):
    asks = sorted(((D(x["price"]), D(x["qty"])) for x in book_levels_asks))
    bids = sorted(((D(x["price"]), D(x["qty"])) for x in book_levels_bids), reverse=True)
    return {"bids": book_levels_bids, "asks": book_levels_asks, "checksum": kraken_checksum(asks, bids, *exp)}


def checksum_of(book):
    return kraken_checksum(sorted(book.asks.items()), sorted(book.bids.items(), reverse=True), book.price_exp, book.qty_exp)


def test_snapshot_update_delete_and_truncate():
    b = ChecksummedBook("kraken:spot:BTC-USD", depth=3, price_exp=-1, qty_exp=-8)
    data = snap_msg([lv("100.0", "1"), lv("99.9", "2"), lv("99.8", "3")], [lv("100.1", "1"), lv("100.2", "2"), lv("100.3", "3")])
    b.on_message("snapshot", data, T)
    assert b.state is BookState.LIVE and b.checksum_ok == 1
    # nouveau meilleur bid : le 4e niveau (99.8) doit sortir par troncature, sans qty=0 envoyé ;
    # empreinte attendue calculée sur une copie indépendante de l'état final
    ref = ChecksummedBook("ref", depth=3, price_exp=-1, qty_exp=-8)
    ref.bids = {D("100.05"): D("5"), D("100.0"): D("1"), D("99.9"): D("2")}
    ref.asks = {D("100.2"): D("2"), D("100.3"): D("3")}
    b.on_message("update", {"bids": [lv("100.05", "5")], "asks": [lv("100.1", "0")], "checksum": checksum_of(ref)}, T)
    assert D("99.8") not in b.bids and D("100.1") not in b.asks          # tronqué ; qty=0 supprimé
    assert b.state is BookState.LIVE and b.checksum_ok == 2
    assert b.best_bid()[0] == D("100.05") and b.best_ask()[0] == D("100.2")


def test_wrong_checksum_invalidates_and_updates_wait_for_snapshot():
    b = ChecksummedBook("i", depth=10, price_exp=-1, qty_exp=-8)
    b.on_message("snapshot", snap_msg([lv("100.0", "1")], [lv("100.1", "1")]), T)
    b.on_message("update", {"bids": [lv("100.0", "2")], "asks": [], "checksum": 12345}, T)
    assert b.state is BookState.INVALID and b.checksum_fail == 1 and "CRC32" in b.invalid_reason
    b.on_message("update", {"bids": [lv("99.0", "2")], "asks": [], "checksum": 1}, T)
    assert D("99.0") not in b.bids                                      # ignoré tant qu'invalide
    b.on_message("snapshot", snap_msg([lv("100.0", "2")], [lv("100.1", "1")]), T)
    assert b.state is BookState.LIVE


def test_missing_checksum_and_invalid_level_rejected():
    b = ChecksummedBook("i", price_exp=-1, qty_exp=-8)
    b.on_message("snapshot", {"bids": [lv("100.0", "1")], "asks": [lv("100.1", "1")]}, T)
    assert b.state is BookState.INVALID
    feed = KrakenBookFeed({"BTC/USD": ChecksummedBook("i", price_exp=-1, qty_exp=-8)})
    bad = feed.handle(json.dumps({"channel": "book", "type": "snapshot",
                                  "data": [{"symbol": "BTC/USD", "bids": [{"price": -1, "qty": 1}], "asks": [], "checksum": 0}]}))
    assert bad == ["BTC/USD"]


def test_feed_handle_ignores_other_channels_and_flags_resubscribe():
    book = ChecksummedBook("i", price_exp=-1, qty_exp=-8)
    feed = KrakenBookFeed({"BTC/USD": book})
    assert feed.handle(json.dumps({"channel": "heartbeat"})) == []
    ok = snap_msg([lv("100.0", "1")], [lv("100.1", "1")])
    raw = json.dumps({"channel": "book", "type": "snapshot", "data": [{"symbol": "BTC/USD", **{
        "bids": [{"price": 100.0, "qty": 1}], "asks": [{"price": 100.1, "qty": 1}], "checksum": ok["checksum"]}}]})
    assert feed.handle(raw) == [] and book.usable
    bad = json.dumps({"channel": "book", "type": "update", "data": [{"symbol": "BTC/USD", "bids": [], "asks": [], "checksum": 7}]})
    assert feed.handle(bad) == ["BTC/USD"]


async def test_end_to_end_against_local_websocket_server():
    """Serveur local : snapshot correct, update à empreinte fausse → le client doit se désabonner puis se réabonner."""
    import websockets
    received = []
    exp = (-1, -8)

    async def server(ws):
        async for raw in ws:
            msg = json.loads(raw)
            received.append(msg["method"])
            if msg["method"] == "subscribe":
                s = snap_msg([lv("100.0", "1")], [lv("100.1", "1")], exp)
                await ws.send(json.dumps({"channel": "book", "type": "snapshot", "data": [{
                    "symbol": "BTC/USD", "bids": [{"price": 100.0, "qty": 1}], "asks": [{"price": 100.1, "qty": 1}],
                    "checksum": s["checksum"], "timestamp": "2026-12-09T12:00:00.000000Z"}]}))
                if received.count("subscribe") == 1:
                    await ws.send(json.dumps({"channel": "book", "type": "update", "data": [{
                        "symbol": "BTC/USD", "bids": [{"price": 100.0, "qty": 2}], "asks": [], "checksum": 999,
                        "timestamp": "2026-12-09T12:00:01.000000Z"}]}))

    async with websockets.serve(server, "127.0.0.1", 0) as srv:
        port = srv.sockets[0].getsockname()[1]
        book = ChecksummedBook("kraken:spot:BTC-USD", price_exp=-1, qty_exp=-8)
        feed = KrakenBookFeed({"BTC/USD": book}, url=f"ws://127.0.0.1:{port}")
        task = asyncio.create_task(feed.run())
        for _ in range(100):
            await asyncio.sleep(0.05)
            if received.count("subscribe") >= 2 and book.usable:
                break
        feed.stop()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert received[:3] == ["subscribe", "unsubscribe", "subscribe"]
    assert book.usable and book.checksum_fail == 1 and book.checksum_ok == 2 and feed.resubscribes == 1
    assert feed.health.status.value == "READY"
    assert book.stats()["last_received_at"] is not None and book.stats()["clock_skew_s"] is not None
