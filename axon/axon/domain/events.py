"""Enveloppe d'événements normalisés, validation, quarantaine et déduplication."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from enum import Enum
from typing import Any

SCHEMA_VERSION = 1


class Quality(str, Enum):
    OK = "ok"
    INFERRED = "inferred"      # champ dérivé (ex. côté agresseur inféré)
    DEGRADED = "degraded"      # source partielle / trou connu
    FIXTURE = "fixture"        # donnée de démo, jamais présentée comme réelle


class Side(str, Enum):
    BUY = "buy"
    SELL = "sell"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class Trade:
    instrument_id: str
    venue_trade_id: str
    price: Decimal
    size: Decimal
    aggressor: Side
    event_time: datetime
    sequence: int | None = None


@dataclass(frozen=True)
class EventEnvelope:
    event_id: str
    schema_version: int
    event_type: str
    source_id: str
    venue_id: str
    instrument_id: str
    event_time: datetime
    received_at: datetime
    available_at: datetime      # moment où la donnée est devenue connaissable (backtests)
    sequence: int | None
    quality: Quality
    payload: dict[str, Any]
    provenance: dict[str, Any] = field(default_factory=dict)


class ValidationError(ValueError):
    pass


def utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        raise ValidationError("horodatage sans fuseau : refusé (UTC exigé)")
    return dt.astimezone(timezone.utc)


def dec(value: Any, name: str, positive: bool = True) -> Decimal:
    if isinstance(value, float):
        # les flottants perdent la précision : les adaptateurs doivent transmettre des chaînes
        raise ValidationError(f"{name}: flottant refusé, passer une chaîne décimale")
    try:
        d = Decimal(str(value))
    except (InvalidOperation, TypeError):
        raise ValidationError(f"{name}: décimal invalide {value!r}") from None
    if not d.is_finite():
        raise ValidationError(f"{name}: non fini")
    if positive and d <= 0:
        raise ValidationError(f"{name}: doit être > 0 (reçu {d})")
    return d


def deterministic_event_id(source_id: str, event_type: str, natural_key: str) -> str:
    """Même événement source → même ID : base de l'idempotence."""
    return hashlib.sha256(f"{source_id}|{event_type}|{natural_key}".encode()).hexdigest()[:32]


def trade_envelope(trade: Trade, *, source_id: str, venue_id: str, received_at: datetime,
                   quality: Quality, provenance: dict[str, Any] | None = None) -> EventEnvelope:
    et = utc(trade.event_time)
    ra = utc(received_at)
    return EventEnvelope(
        event_id=deterministic_event_id(source_id, "trade", f"{trade.instrument_id}|{trade.venue_trade_id}"),
        schema_version=SCHEMA_VERSION,
        event_type="trade",
        source_id=source_id,
        venue_id=venue_id,
        instrument_id=trade.instrument_id,
        event_time=et,
        received_at=ra,
        available_at=ra,  # en direct : connaissable à réception
        sequence=trade.sequence,
        quality=quality,
        payload={
            "venue_trade_id": trade.venue_trade_id,
            "price": str(trade.price),
            "size": str(trade.size),
            "aggressor": trade.aggressor.value,
        },
        provenance=provenance or {},
    )


@dataclass
class QuarantineRecord:
    source_id: str
    reason: str
    raw: str
    received_at: datetime


class Deduplicator:
    """Mémoire bornée des IDs vus (LRU simple) ; la contrainte d'unicité en base reste la garantie finale."""

    def __init__(self, capacity: int = 200_000) -> None:
        self.capacity = capacity
        self._seen: dict[str, None] = {}

    def seen(self, event_id: str) -> bool:
        if event_id in self._seen:
            return True
        self._seen[event_id] = None
        if len(self._seen) > self.capacity:
            self._seen.pop(next(iter(self._seen)))
        return False


def raw_dump(obj: Any) -> str:
    return json.dumps(obj, default=str, sort_keys=True)[:20_000]
