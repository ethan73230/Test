from datetime import datetime, timezone
from decimal import Decimal as D

import pytest

from axon.domain.events import Deduplicator, Quality, Side, Trade, ValidationError, dec, trade_envelope
from axon.domain.instruments import (Asset, ContractType, Instrument, InstrumentKind, InstrumentRegistry, Venue)
from axon.domain.seed import EPOCH, build_registry

T0 = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)


def test_seed_registry_resolves_original_symbols():
    r = build_registry()
    assert r.resolve("kraken", "XBTUSD").instrument_id == "kraken:spot:BTC-USD"
    assert r.resolve("coinbase", "BTC-USD").instrument_id == "coinbase:spot:BTC-USD"
    with pytest.raises(KeyError):
        r.resolve("kraken", "BTCUSDT")


def test_same_ticker_different_contracts_are_not_merged():
    r = InstrumentRegistry()
    r.add_asset(Asset("pepe:ethereum:0xaaa", "PEPE", "Pepe A", chain="ethereum", contract_address="0xaaa"))
    r.add_asset(Asset("pepe:solana:So1", "PEPE", "Pepe B", chain="solana", contract_address="So1"))
    assert len(r.by_symbol("pepe")) == 2
    with pytest.raises(ValueError):
        r.add_asset(Asset("pepe-dup", "PEPE", "x", chain="ethereum", contract_address="0xaaa"))


def test_usdt_and_usd_are_distinct_quotes():
    r = build_registry()
    r.add_asset(Asset("usdt:ethereum:0xdac1", "USDT", "Tether", chain="ethereum", contract_address="0xdac1", decimals=6))
    assert "usdt:ethereum:0xdac1" != "usd"
    assert all(i.quote_asset == "usd" for i in r.instruments.values())


def _registry_with_derivs():
    r = build_registry()
    r.add_venue(Venue("x", "X", "cex", "https://example.invalid"))
    return r


def test_inverse_vs_linear_conversion():
    r = _registry_with_derivs()
    inverse = Instrument("x:perp:BTC-USD", "x", "BTCUSD", InstrumentKind.PERPETUAL, "btc", "usd", "btc",
                         D("0.5"), D("1"), ContractType.INVERSE, D("100"))
    linear = Instrument("x:perp:BTC-USD-L", "x", "BTCUSDL", InstrumentKind.PERPETUAL, "btc", "usd", "usd",
                        D("0.5"), D("0.001"), ContractType.LINEAR, D("0.001"))
    r.add_instrument(inverse, EPOCH)
    r.add_instrument(linear, EPOCH)
    # 10 contrats inverses de 100 USD = 1000 USD de notionnel, soit 0.02 BTC à 50 000
    assert inverse.notional_in_quote(D(10), D(50000)) == D(1000)
    assert inverse.base_quantity(D(10), D(50000)) == D("0.02")
    # 20 contrats linéaires de 0.001 BTC = 0.02 BTC = 1000 USD à 50 000
    assert linear.base_quantity(D(20), D(50000)) == D("0.020")
    assert linear.notional_in_quote(D(20), D(50000)) == D(1000)


def test_invalid_instruments_rejected():
    with pytest.raises(ValueError):
        Instrument("x:fut", "x", "F", InstrumentKind.FUTURE, "btc", "usd", "usd", D("1"), D("1"), ContractType.LINEAR)
    with pytest.raises(ValueError):
        Instrument("x:spot", "x", "S", InstrumentKind.SPOT, "btc", "usd", "usd", D("1"), D("1"), ContractType.LINEAR)
    with pytest.raises(ValueError):
        Instrument("x:spot", "x", "S", InstrumentKind.SPOT, "btc", "usd", "usd", D("0"), D("1"))


def test_decimal_validation_rejects_floats_and_nonpositive():
    assert dec("60000.01", "p") == D("60000.01")
    for bad in (0.1, "-1", "0", "abc", "NaN", "Infinity"):
        with pytest.raises(ValidationError):
            dec(bad, "p")


def test_envelope_is_deterministic_and_dedup_works():
    t = Trade("coinbase:spot:BTC-USD", "42", D("1"), D("1"), Side.BUY, T0, 42)
    a = trade_envelope(t, source_id="s", venue_id="coinbase", received_at=T0, quality=Quality.OK)
    b = trade_envelope(t, source_id="s", venue_id="coinbase", received_at=T0, quality=Quality.OK)
    assert a.event_id == b.event_id
    d = Deduplicator(capacity=2)
    assert not d.seen(a.event_id) and d.seen(a.event_id)


def test_naive_timestamp_rejected():
    t = Trade("i", "1", D("1"), D("1"), Side.BUY, datetime(2026, 1, 1), 1)
    with pytest.raises(ValidationError):
        trade_envelope(t, source_id="s", venue_id="v", received_at=T0, quality=Quality.OK)
