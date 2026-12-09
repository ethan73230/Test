"""Tests des adaptateurs sur fixtures au format documenté. Ce ne sont PAS des tests d'intégration réelle."""
import json
from decimal import Decimal as D
from pathlib import Path

import httpx
import pytest

from axon.adapters import coinbase, kraken
from axon.adapters.base import AdapterError, Backoff, CircuitBreaker, HealthStatus
from axon.domain.events import Side, ValidationError

FX = Path(__file__).resolve().parents[1] / "fixtures"
I = "coinbase:spot:BTC-USD"


def load(p):
    return json.loads((FX / p).read_text())


def test_coinbase_side_is_maker_so_aggressor_is_inverted():
    trades = [coinbase.parse_trade(x, I) for x in load("coinbase/trades_btc_usd.json")]
    by_id = {t.venue_trade_id: t for t in trades}
    assert by_id["1003"].aggressor is Side.BUY      # maker sell → agresseur acheteur (up-tick)
    assert by_id["1002"].aggressor is Side.SELL     # maker buy → agresseur vendeur (down-tick)
    assert by_id["1002"].price == D("60000.50") and by_id["1002"].size == D("0.25000000")


@pytest.mark.parametrize("i", [0, 1, 2])
def test_coinbase_malformed_rows_rejected(i):
    with pytest.raises(ValidationError):
        coinbase.parse_trade(load("coinbase/trades_malformed.json")[i], I)


def test_coinbase_candles_parse_both_layouts_and_sort():
    rows = coinbase.parse_candles(load("coinbase/candles_btc_usd_60.json"))
    assert [r["t"] for r in rows] == sorted(r["t"] for r in rows)
    assert rows[0]["open"] == D("60000") and rows[0]["low"] == D("59990") and rows[0]["volume"] == D("1.5")
    five = coinbase.parse_candles([[1, "1", "3", "2", "2"]])
    assert "volume" not in five[0]
    with pytest.raises(ValidationError):
        coinbase.parse_candles([[1, "5", "3", "2", "2"]])  # low > open : incohérent


def test_kraken_trades_taker_side_and_exact_decimals():
    body = json.loads((FX / "kraken/trades_xbtusd.json").read_bytes(), parse_float=D)
    rows = kraken._pair_rows(kraken._result(body))
    trades = [kraken.parse_trade(r, "kraken:spot:BTC-USD") for r in rows]
    assert [t.aggressor for t in trades] == [Side.BUY, Side.SELL, Side.BUY]
    assert trades[1].event_time.microsecond == 250100
    with pytest.raises(ValidationError):
        kraken.parse_trade(["1", "1", 1.5, "b", "m", "", 1], "x")  # flottant refusé


def test_kraken_error_semantics():
    with pytest.raises(AdapterError) as e:
        kraken._result(load("kraken/error_ratelimit.json"))
    assert e.value.kind == "rate_limited"


def test_kraken_ohlc_marks_last_row_incomplete():
    body = json.loads((FX / "kraken/ohlc_xbtusd_1.json").read_bytes(), parse_float=D)
    rows = kraken.parse_ohlc(kraken._pair_rows(kraken._result(body)))
    assert [r["incomplete"] for r in rows] == [False, True]


async def _mock_adapter(cls, handler):
    transport = httpx.MockTransport(handler)
    return cls(httpx.AsyncClient(transport=transport, base_url="https://mock.invalid"))


async def test_coinbase_fetch_cursor_and_health():
    def handler(req):
        assert req.url.path == "/products/BTC-USD/trades"
        return httpx.Response(200, json=load("coinbase/trades_btc_usd.json"))
    a = await _mock_adapter(coinbase.CoinbaseAdapter, handler)
    trades, cursor = await a.fetch_trades("BTC-USD", I)
    assert cursor == "1003" and len(trades) == 3 and a.health.status is HealthStatus.READY


async def test_rate_limit_and_outage_update_health():
    a = await _mock_adapter(coinbase.CoinbaseAdapter, lambda r: httpx.Response(429))
    with pytest.raises(AdapterError) as e:
        await a.fetch_trades("BTC-USD", I)
    assert e.value.kind == "rate_limited" and a.health.status is HealthStatus.OFFLINE

    def boom(req):
        raise httpx.ConnectError("refused")
    b = await _mock_adapter(kraken.KrakenAdapter, boom)
    with pytest.raises(AdapterError):
        await b.fetch_trades("XBTUSD", "kraken:spot:BTC-USD")
    assert b.health.consecutive_failures == 1 and b.health.last_success is None


async def test_unsupported_granularity_is_explicit():
    a = await _mock_adapter(coinbase.CoinbaseAdapter, lambda r: httpx.Response(200, json=[]))
    with pytest.raises(AdapterError) as e:
        await a.fetch_candles("BTC-USD", 120)
    assert e.value.kind == "unsupported"


def test_backoff_is_capped_and_jittered():
    import random
    b = Backoff(base_s=1, cap_s=8, rng=random.Random(1))
    delays = [b.next_delay() for _ in range(10)]
    assert all(0 <= d <= 8 for d in delays)
    b.reset()
    assert b.attempt == 0


def test_circuit_breaker_opens_then_half_opens():
    cb = CircuitBreaker(threshold=2, cooldown_s=10)
    cb.record(False, 0)
    cb.record(False, 1)
    assert not cb.allow(5) and cb.allow(12)


async def test_coinbase_backfill_pagination_uses_cb_after_header():
    seen = []

    def handler(req):
        seen.append(req.url.params.get("after"))
        if req.url.params.get("after") is None:
            return httpx.Response(200, json=load("coinbase/trades_btc_usd.json"), headers={"CB-AFTER": "1001"})
        return httpx.Response(200, json=[], headers={})
    a = await _mock_adapter(coinbase.CoinbaseAdapter, handler)
    page, cursor = await a.fetch_trades_older("BTC-USD", I)
    assert len(page) == 3 and cursor == "1001"
    page2, cursor2 = await a.fetch_trades_older("BTC-USD", I, cursor)
    assert page2 == [] and cursor2 is None and seen == [None, "1001"]
