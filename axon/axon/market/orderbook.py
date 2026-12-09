"""Carnet d'ordres L2 : snapshot + deltas séquencés.

États : EMPTY → SYNCING (deltas tamponnés en attente de snapshot) → LIVE ; tout trou de séquence,
carnet croisé ou delta antérieur au snapshot fait passer à INVALID : le carnet n'est plus
utilisable pour une décision tant qu'un nouveau snapshot n'a pas été appliqué.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from enum import Enum


class BookState(str, Enum):
    EMPTY = "empty"
    SYNCING = "syncing"
    LIVE = "live"
    INVALID = "invalid"


@dataclass
class Delta:
    sequence: int
    side: str           # "bid" | "ask"
    price: Decimal
    size: Decimal       # 0 = suppression du niveau
    event_time: datetime


@dataclass
class L2Book:
    instrument_id: str
    max_buffer: int = 10_000
    state: BookState = BookState.EMPTY
    bids: dict[Decimal, Decimal] = field(default_factory=dict)
    asks: dict[Decimal, Decimal] = field(default_factory=dict)
    last_sequence: int | None = None
    last_event_time: datetime | None = None
    invalid_reason: str | None = None
    gaps: int = 0
    _buffer: deque = field(default_factory=deque)

    # --- cycle de vie --------------------------------------------------------------------
    def apply_snapshot(self, sequence: int, bids: list[tuple[Decimal, Decimal]],
                       asks: list[tuple[Decimal, Decimal]], event_time: datetime) -> None:
        self.bids = {p: s for p, s in bids if s > 0}
        self.asks = {p: s for p, s in asks if s > 0}
        self.last_sequence = sequence
        self.last_event_time = event_time
        self.state = BookState.LIVE
        self.invalid_reason = None
        # rejouer les deltas tamponnés postérieurs au snapshot
        buffered = sorted(self._buffer, key=lambda d: d.sequence)
        self._buffer.clear()
        for d in buffered:
            if d.sequence <= sequence:
                continue
            self.apply_delta(d)
            if self.state is BookState.INVALID:
                return
        self._check_crossed()

    def apply_delta(self, d: Delta) -> None:
        if self.state in (BookState.EMPTY, BookState.SYNCING, BookState.INVALID):
            self.state = BookState.SYNCING if self.state is not BookState.INVALID else BookState.INVALID
            if len(self._buffer) >= self.max_buffer:
                self._buffer.popleft()
            self._buffer.append(d)
            return
        assert self.last_sequence is not None
        if d.sequence <= self.last_sequence:
            return  # doublon ou ancien : ignoré
        if d.sequence != self.last_sequence + 1:
            self.invalidate(f"trou de séquence : attendu {self.last_sequence + 1}, reçu {d.sequence}")
            self.gaps += 1
            self._buffer.append(d)
            return
        if d.size < 0 or d.price <= 0:
            self.invalidate(f"delta invalide seq={d.sequence}")
            return
        levels = self.bids if d.side == "bid" else self.asks
        if d.size == 0:
            levels.pop(d.price, None)
        else:
            levels[d.price] = d.size
        self.last_sequence = d.sequence
        self.last_event_time = d.event_time
        self._check_crossed()

    def invalidate(self, reason: str) -> None:
        self.state = BookState.INVALID
        self.invalid_reason = reason

    def _check_crossed(self) -> None:
        bb, ba = self.best_bid(), self.best_ask()
        if bb and ba and bb[0] >= ba[0]:
            self.invalidate(f"carnet croisé : bid {bb[0]} ≥ ask {ba[0]}")

    # --- lecture -------------------------------------------------------------------------
    @property
    def usable(self) -> bool:
        return self.state is BookState.LIVE

    def best_bid(self):
        return max(self.bids.items()) if self.bids else None

    def best_ask(self):
        return min(self.asks.items()) if self.asks else None

    def mid(self) -> Decimal | None:
        bb, ba = self.best_bid(), self.best_ask()
        return (bb[0] + ba[0]) / 2 if bb and ba else None

    def spread_bps(self) -> Decimal | None:
        bb, ba, m = self.best_bid(), self.best_ask(), self.mid()
        return (ba[0] - bb[0]) / m * Decimal(10_000) if m else None

    def depth_within_bps(self, bps: Decimal) -> tuple[Decimal, Decimal]:
        """Notionnel (cotation) bid et ask dans ±bps autour du mid."""
        m = self.mid()
        if m is None:
            return Decimal(0), Decimal(0)
        lo, hi = m * (1 - bps / 10_000), m * (1 + bps / 10_000)
        bid = sum((p * s for p, s in self.bids.items() if p >= lo), Decimal(0))
        ask = sum((p * s for p, s in self.asks.items() if p <= hi), Decimal(0))
        return bid, ask

    def imbalance(self, bps: Decimal) -> Decimal | None:
        bid, ask = self.depth_within_bps(bps)
        total = bid + ask
        return (bid - ask) / total if total > 0 else None

    def levels(self, n: int = 20) -> dict:
        return {
            "bids": [(str(p), str(s)) for p, s in sorted(self.bids.items(), reverse=True)[:n]],
            "asks": [(str(p), str(s)) for p, s in sorted(self.asks.items())[:n]],
        }
