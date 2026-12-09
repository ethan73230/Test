"""Univers initial restreint (Vague A) : BTC, ETH, SOL au comptant contre USD sur Coinbase et Kraken.

Les tailles de tick/lot ci-dessous sont des valeurs d'amorçage. Elles doivent être
remplacées par les métadonnées de la plateforme (Coinbase /products, Kraken /AssetPairs)
dès que celles-ci sont joignables ; voir docs/AXON_DATA_CATALOG.md.
"""
from datetime import datetime, timezone
from decimal import Decimal as D

from .instruments import Asset, Instrument, InstrumentKind, InstrumentRegistry, Venue

EPOCH = datetime(2020, 1, 1, tzinfo=timezone.utc)

UNIVERSE = [
    # (venue, venue_symbol, base, tick, lot)
    ("coinbase", "BTC-USD", "btc", "0.01", "0.00000001"),
    ("coinbase", "ETH-USD", "eth", "0.01", "0.00000001"),
    ("coinbase", "SOL-USD", "sol", "0.01", "0.00000001"),
    ("kraken", "XBTUSD", "btc", "0.1", "0.00000001"),
    ("kraken", "ETHUSD", "eth", "0.01", "0.00000001"),
    ("kraken", "SOLUSD", "sol", "0.01", "0.00000001"),
]


def build_registry() -> InstrumentRegistry:
    r = InstrumentRegistry()
    r.add_asset(Asset("usd", "USD", "Dollar américain", is_fiat=True))
    r.add_asset(Asset("btc", "BTC", "Bitcoin", chain="bitcoin", decimals=8))
    r.add_asset(Asset("eth", "ETH", "Ether", chain="ethereum", decimals=18))
    r.add_asset(Asset("sol", "SOL", "Solana", chain="solana", decimals=9))
    r.add_venue(Venue("coinbase", "Coinbase Exchange", "cex", "https://docs.cdp.coinbase.com/exchange/"))
    r.add_venue(Venue("kraken", "Kraken", "cex", "https://docs.kraken.com/api/"))
    for venue, sym, base, tick, lot in UNIVERSE:
        r.add_instrument(Instrument(
            instrument_id=f"{venue}:spot:{base.upper()}-USD",
            venue_id=venue, venue_symbol=sym, kind=InstrumentKind.SPOT,
            base_asset=base, quote_asset="usd", settle_asset="usd",
            tick_size=D(tick), lot_size=D(lot), order_types=("market", "limit"),
        ), valid_from=EPOCH)
    return r
