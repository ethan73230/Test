from datetime import datetime, timedelta, timezone
from decimal import Decimal as D

import pytest

from axon.domain.events import Side, Trade
from axon.market.candles import CandleAggregator, bucket_start, check_against_official

I = "coinbase:spot:BTC-USD"
T0 = datetime(2026, 1, 2, 3, 4, 0, tzinfo=timezone.utc)


def tr(tid, px, sz, sec, side=Side.BUY, seq=None):
    return Trade(I, str(tid), D(px), D(sz), side, T0 + timedelta(seconds=sec), seq if seq is not None else tid)


def test_bucket_alignment_utc_and_week_monday():
    ts = datetime(2026, 1, 2, 3, 4, 59, 999999, tzinfo=timezone.utc)
    assert bucket_start(ts, "1m") == datetime(2026, 1, 2, 3, 4, tzinfo=timezone.utc)
    assert bucket_start(ts, "4h") == datetime(2026, 1, 2, 0, 0, tzinfo=timezone.utc)
    assert bucket_start(ts, "1w").weekday() == 0  # lundi
    # frontière exacte : 03:05:00.000 appartient à l'intervalle suivant
    assert bucket_start(datetime(2026, 1, 2, 3, 5, tzinfo=timezone.utc), "1m").minute == 5


def test_ohlcv_from_trades_with_arrival_out_of_order():
    agg = CandleAggregator("1m")
    # arrivées dans le désordre ; ouverture/clôture doivent suivre l'heure d'événement puis la séquence
    for t in (tr(3, "103", "1", 50), tr(1, "100", "2", 5, Side.SELL), tr(2, "105", "0.5", 5),
              tr(4, "99", "1", 59, Side.UNKNOWN)):
        agg.add(t)
    c = agg.candle(T0, now=T0 + timedelta(minutes=2))
    assert (c.open, c.high, c.low, c.close) == (D("100"), D("105"), D("99"), D("99"))
    assert c.volume == D("4.5") and c.trade_count == 4
    assert c.buy_volume == D("1.5") and c.sell_volume == D("2") and c.unknown_side_volume == D("1")
    assert c.notional == D("100") * 2 + D("105") * D("0.5") + D("103") + D("99")
    assert c.status == "complete"


def test_duplicate_trade_is_idempotent():
    agg = CandleAggregator("1m")
    agg.add(tr(1, "100", "1", 1))
    agg.add(tr(1, "100", "1", 1))
    assert agg.candle(T0, T0 + timedelta(minutes=5)).volume == D("1")


def test_incomplete_current_bucket():
    agg = CandleAggregator("1m")
    agg.add(tr(1, "100", "1", 1))
    assert agg.candle(T0, now=T0 + timedelta(seconds=30)).status == "incomplete"


def test_empty_vs_gap_distinguished_and_no_fake_candles():
    agg = CandleAggregator("1m")
    agg.add(tr(1, "100", "1", 10))
    agg.add(tr(2, "101", "1", 250))  # 03:08:10
    now = T0 + timedelta(minutes=10)
    coverage = [(T0, T0 + timedelta(minutes=2))]  # flux couvert seulement 03:04–03:06
    s = agg.series(T0, T0 + timedelta(minutes=6), now, coverage)
    status = [c.status for c in s]
    assert status[0] == "complete"     # 03:04 couvert, avec transactions
    assert status[1] == "empty"        # 03:05 couvert, sans transaction → vide (pas de fausse bougie)
    assert status[2] == "gap"          # 03:06 hors couverture → trou de flux
    assert status[4] == "partial"      # 03:08 transactions présentes mais couverture absente
    assert all(c.open is None for c in s if c.status in ("empty", "gap"))


def test_late_trade_produces_deterministic_correction():
    agg = CandleAggregator("1m")
    agg.add(tr(1, "100", "1", 1))
    now = T0 + timedelta(minutes=2)
    first = agg.series(T0, T0 + timedelta(minutes=1), now, [(T0, now)])[0]
    corrected_bucket = agg.add(tr(2, "90", "1", 30))
    assert corrected_bucket == T0
    second = agg.series(T0, T0 + timedelta(minutes=1), now, [(T0, now)])[0]
    assert second.revision == first.revision + 1 and second.low == D("90")


def test_unsupported_interval():
    with pytest.raises(ValueError):
        CandleAggregator("7m")


def test_consistency_against_official_candle():
    agg = CandleAggregator("1m")
    for t in (tr(1, "100", "1", 1), tr(2, "110", "1", 2), tr(3, "95", "1", 3), tr(4, "105", "1", 4)):
        agg.add(t)
    c = agg.candle(T0, T0 + timedelta(minutes=1))
    assert check_against_official(c, {"open": "100", "high": "110", "low": "95", "close": "105", "volume": "4"}) == []
    assert check_against_official(c, {"open": "100", "high": "111", "low": "95", "close": "105"}) != []


def test_buckets_before_any_coverage_are_before_history_not_gap():
    agg = CandleAggregator("1m")
    agg.add(tr(1, "100", "1", 10))
    now = T0 + timedelta(minutes=3)
    s = agg.series(T0 - timedelta(minutes=3), now, now, [(T0, now)])
    assert [c.status for c in s[:3]] == ["before_history"] * 3 and s[3].status == "complete"
    assert all(c.status == "before_history" for c in agg.series(T0, now, now, []) if c.trade_count == 0)
