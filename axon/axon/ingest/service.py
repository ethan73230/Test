"""Service d'ingestion : interrogation REST bornée par instrument, validation, quarantaine, stockage,
suivi de couverture par contiguïté des IDs de transaction.

Hypothèse documentée (à confirmer par test de fumée) : les trade_id Coinbase et Kraken sont
séquentiels par produit. Un saut d'ID ouvre un nouveau segment de couverture : l'intervalle
manquant est affiché comme « gap », jamais comme absence de transactions.
"""
from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone

from ..adapters.base import AdapterError, Backoff, CircuitBreaker
from ..domain.events import (Deduplicator, Quality, QuarantineRecord, ValidationError, raw_dump,
                             trade_envelope)
from ..domain.instruments import Instrument
from ..storage.db import Store

log = logging.getLogger("axon.ingest")


@dataclass
class StreamState:
    instrument_id: str
    cursor: str | None = None
    last_seq: int | None = None
    last_event_time: datetime | None = None
    last_poll_ok: datetime | None = None
    inserted: int = 0
    duplicates: int = 0
    quarantined: int = 0
    gaps: int = 0
    lag_ms_p50: float | None = None
    _lags: list[float] = field(default_factory=list)

    def record_lag(self, ms: float) -> None:
        self._lags = (self._lags + [ms])[-500:]
        s = sorted(self._lags)
        self.lag_ms_p50 = s[len(s) // 2]

    def as_dict(self) -> dict:
        iso = lambda d: d.isoformat() if d else None  # noqa: E731
        return {"instrument_id": self.instrument_id, "last_seq": self.last_seq,
                "last_event_time": iso(self.last_event_time), "last_poll_ok": iso(self.last_poll_ok),
                "inserted": self.inserted, "duplicates": self.duplicates, "quarantined": self.quarantined,
                "gaps": self.gaps, "event_to_ingest_lag_ms_p50": self.lag_ms_p50}


class TradeIngestor:
    def __init__(self, store: Store, adapter, instruments: list[Instrument], poll_s: float = 2.0) -> None:
        self.store = store
        self.adapter = adapter
        self.instruments = instruments
        self.poll_s = poll_s
        self.states = {i.instrument_id: StreamState(i.instrument_id) for i in instruments}
        self.dedup = Deduplicator()
        self.breaker = CircuitBreaker()
        self._stop = asyncio.Event()

    def ingest_batch(self, inst: Instrument, raw_trades, received_at: datetime) -> None:
        """Chemin pur et testable : valide, déduplique, stocke, met à jour la couverture."""
        st = self.states[inst.instrument_id]
        source = self.adapter.info.source_id
        good = []
        for t in raw_trades:
            env = trade_envelope(t, source_id=source, venue_id=inst.venue_id, received_at=received_at,
                                 quality=Quality.OK, provenance={"adapter": source, "venue_symbol": inst.venue_symbol})
            if self.dedup.seen(env.event_id):
                st.duplicates += 1
                continue
            if self.store.insert_trade(env, t):
                st.inserted += 1
                good.append(t)
                st.record_lag((received_at - t.event_time).total_seconds() * 1000)
            else:
                st.duplicates += 1
        if not good:
            return
        good.sort(key=lambda t: (t.sequence or 0))
        first, last = good[0], good[-1]
        contiguous = st.last_seq is not None and first.sequence == st.last_seq + 1
        if st.last_seq is not None and first.sequence is not None and first.sequence > st.last_seq + 1:
            st.gaps += 1
        # contiguïté interne au lot
        seqs = [t.sequence for t in good if t.sequence is not None]
        internal_gap = any(b - a != 1 for a, b in zip(seqs, seqs[1:]))
        if internal_gap:
            st.gaps += 1
            contiguous = False
        self.store.extend_coverage(inst.instrument_id, source,
                                   first.event_time.timestamp(), received_at.timestamp(),
                                   first.sequence, last.sequence, contiguous)
        st.last_seq = max(st.last_seq or 0, last.sequence or 0)
        st.last_event_time = max(t.event_time for t in good)

    async def _poll_one(self, inst: Instrument) -> None:
        st = self.states[inst.instrument_id]
        try:
            raw, cursor = await self.adapter.fetch_trades(inst.venue_symbol, inst.instrument_id, st.cursor)
        except ValidationError as e:
            st.quarantined += 1
            self.store.quarantine(QuarantineRecord(self.adapter.info.source_id, str(e), raw_dump({"inst": inst.instrument_id}),
                                                   datetime.now(timezone.utc)))
            raise
        self.ingest_batch(inst, raw, datetime.now(timezone.utc))
        st.cursor = cursor
        st.last_poll_ok = datetime.now(timezone.utc)

    async def run(self) -> None:
        backoff = Backoff()
        while not self._stop.is_set():
            now = time.monotonic()
            if not self.breaker.allow(now):
                await asyncio.sleep(5)
                continue
            ok = True
            for inst in self.instruments:
                try:
                    await self._poll_one(inst)
                except (AdapterError, ValidationError) as e:
                    ok = False
                    log.warning("%s %s : %s", self.adapter.info.source_id, inst.instrument_id, e)
                await asyncio.sleep(0.35)  # espacement entre produits : reste sous ~3 req/s
            self.breaker.record(ok, time.monotonic())
            if ok:
                backoff.reset()
                delay = self.poll_s
            else:
                delay = max(self.poll_s, backoff.next_delay())
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=delay)
            except asyncio.TimeoutError:
                pass

    def stop(self) -> None:
        self._stop.set()
