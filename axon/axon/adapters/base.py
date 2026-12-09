"""Contrats d'adaptateurs : capacités explicites, santé, sémantique d'erreur.

Aucune plateforme n'est supposée fournir tous les événements : l'UI et les agents interrogent
`capabilities` avant de proposer une vue.
"""
from __future__ import annotations

import random
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Protocol

from ..domain.events import Trade


class Capability(str, Enum):
    TRADES_REST = "trades_rest"
    TRADES_WS = "trades_ws"
    CANDLES_REST = "candles_rest"
    BOOK_L2_SNAPSHOT = "book_l2_snapshot"
    BOOK_L2_WS = "book_l2_ws"
    TICKER = "ticker"
    AGGRESSOR_SIDE = "aggressor_side"


class HealthStatus(str, Enum):
    READY = "READY"
    DEGRADED = "DEGRADED"
    OFFLINE = "OFFLINE"
    DISABLED = "DISABLED"
    UNKNOWN = "UNKNOWN"     # jamais contacté


class AdapterError(Exception):
    """Erreur typée ; `kind` ∈ unsupported | unauthorized | unavailable | stale | rate_limited | malformed."""

    def __init__(self, kind: str, message: str) -> None:
        super().__init__(message)
        self.kind = kind


@dataclass
class AdapterHealth:
    source_id: str
    status: HealthStatus = HealthStatus.UNKNOWN
    last_success: datetime | None = None
    last_error: str | None = None
    last_error_at: datetime | None = None
    consecutive_failures: int = 0
    last_latency_ms: float | None = None

    def ok(self, latency_ms: float) -> None:
        self.status = HealthStatus.READY
        self.last_success = datetime.now(timezone.utc)
        self.consecutive_failures = 0
        self.last_latency_ms = latency_ms

    def fail(self, err: str) -> None:
        self.consecutive_failures += 1
        self.last_error = err[:300]
        self.last_error_at = datetime.now(timezone.utc)
        self.status = HealthStatus.DEGRADED if self.last_success and self.consecutive_failures < 3 else HealthStatus.OFFLINE

    def as_dict(self) -> dict:
        iso = lambda d: d.isoformat() if d else None  # noqa: E731
        return {"source_id": self.source_id, "status": self.status.value, "last_success": iso(self.last_success),
                "last_error": self.last_error, "last_error_at": iso(self.last_error_at),
                "consecutive_failures": self.consecutive_failures, "last_latency_ms": self.last_latency_ms}


@dataclass(frozen=True)
class AdapterInfo:
    source_id: str
    venue_id: str
    capabilities: frozenset[Capability]
    auth_required: bool
    docs_url: str
    rate_limit_note: str
    candle_granularities_s: tuple[int, ...] = ()
    verified_live: bool = False   # True seulement après un test de fumée réussi contre l'API réelle


class MarketDataAdapter(Protocol):
    info: AdapterInfo
    health: AdapterHealth

    async def fetch_trades(self, venue_symbol: str, instrument_id: str, since: str | None = None) -> tuple[list[Trade], str | None]: ...
    async def fetch_candles(self, venue_symbol: str, granularity_s: int, start: datetime | None = None, end: datetime | None = None) -> list[dict]: ...


@dataclass
class Backoff:
    """Backoff exponentiel plafonné avec jitter complet."""
    base_s: float = 1.0
    cap_s: float = 60.0
    attempt: int = 0
    rng: random.Random = field(default_factory=random.Random)

    def next_delay(self) -> float:
        delay = min(self.cap_s, self.base_s * (2 ** self.attempt))
        self.attempt += 1
        return self.rng.uniform(0, delay)

    def reset(self) -> None:
        self.attempt = 0


@dataclass
class CircuitBreaker:
    threshold: int = 5
    cooldown_s: float = 120.0
    failures: int = 0
    opened_at: float | None = None

    def allow(self, now: float) -> bool:
        if self.opened_at is None:
            return True
        if now - self.opened_at >= self.cooldown_s:
            self.opened_at = None   # demi-ouvert : un essai
            self.failures = self.threshold - 1
            return True
        return False

    def record(self, success: bool, now: float) -> None:
        if success:
            self.failures, self.opened_at = 0, None
        else:
            self.failures += 1
            if self.failures >= self.threshold:
                self.opened_at = now
