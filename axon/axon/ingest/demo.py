"""Mode DÉMO : transactions synthétiques déterministes, étiquetées `fixture` de bout en bout.

Ces données ne sont PAS des prix de marché. Elles servent uniquement à faire tourner l'interface
et les tests hors ligne. L'API renvoie `mode="demo"` et `quality="fixture"`, l'UI affiche un bandeau.
Une plage de 3 minutes sans couverture est volontairement insérée pour montrer le rendu « gap ».
"""
from __future__ import annotations

import random
from datetime import datetime, timedelta, timezone
from decimal import ROUND_HALF_EVEN, Decimal

from ..domain.events import Quality, Side, Trade, trade_envelope
from ..domain.instruments import InstrumentRegistry
from ..storage.db import Store

DEMO_START_PRICE = {"btc": "50000", "eth": "3000", "sol": "100"}  # valeurs arbitraires, non réalistes à dessein


def load_demo(store: Store, registry: InstrumentRegistry, now: datetime, hours: int = 6, seed: int = 7) -> int:
    rng = random.Random(seed)
    n = 0
    start = (now - timedelta(hours=hours)).replace(second=0, microsecond=0)
    gap_from = start + timedelta(hours=hours / 2)
    gap_to = gap_from + timedelta(minutes=3)
    for inst in registry.instruments.values():
        price = Decimal(DEMO_START_PRICE[inst.base_asset])
        t = start
        seq = 1
        seg_start = t
        segments = []
        while t < now:
            t += timedelta(milliseconds=rng.randint(300, 4000))
            if gap_from <= t < gap_to:
                if seg_start is not None:
                    segments.append((seg_start, gap_from))
                    seg_start = None
                seq += rng.randint(5, 40)  # IDs sautés : trou de flux simulé
                continue
            if seg_start is None:
                seg_start = gap_to
            drift = Decimal(str(rng.gauss(0, 0.00035)))
            price = (price * (1 + drift)).quantize(inst.tick_size, rounding=ROUND_HALF_EVEN)
            size = Decimal(str(round(rng.expovariate(8 if inst.base_asset == "btc" else 1.5), 6))) + Decimal("0.0001")
            side = Side.BUY if rng.random() < 0.5 else Side.SELL
            tr = Trade(inst.instrument_id, str(seq), price, size, side, t, seq)
            env = trade_envelope(tr, source_id="demo.fixture", venue_id=inst.venue_id, received_at=t,
                                 quality=Quality.FIXTURE, provenance={"generator": "axon.ingest.demo", "seed": seed})
            store.insert_trade(env, tr)
            seq += 1
            n += 1
        segments.append((seg_start, now))
        for a, b in segments:
            store.extend_coverage(inst.instrument_id, "demo.fixture", a.timestamp(), b.timestamp(), None, None, False)
    return n
