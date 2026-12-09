"""Agrégation de bougies OHLCV à partir de vraies transactions horodatées.

- intervalles UTC fixes alignés sur l'époque Unix ;
- ouverture/clôture selon (event_time, séquence, id de transaction) — jamais selon l'ordre d'arrivée ;
- une transaction tardive recalcule l'intervalle concerné (correction déterministe, révision incrémentée) ;
- un intervalle sans transaction pendant que le flux était couvert est « empty » (pas de fausse bougie) ;
- un intervalle hors couverture du flux est « gap » ; les deux sont distincts ;
- l'intervalle en cours est marqué incomplet.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from ..domain.events import Side, Trade

INTERVALS: dict[str, int] = {
    "1s": 1, "5s": 5, "15s": 15, "30s": 30,
    "1m": 60, "3m": 180, "5m": 300, "15m": 900, "30m": 1800,
    "1h": 3600, "4h": 14400, "1d": 86400, "1w": 604800,
}
# 1w : aligné sur le lundi 00:00 UTC ; 1mo : calendrier, géré séparément (non implémenté en Vague A)
_MONDAY_OFFSET = 4 * 86400  # 1970-01-01 était un jeudi


def bucket_start(ts: datetime, interval: str) -> datetime:
    secs = INTERVALS[interval]
    epoch = int(ts.timestamp())
    if interval == "1w":
        start = ((epoch - _MONDAY_OFFSET) // secs) * secs + _MONDAY_OFFSET
    else:
        start = (epoch // secs) * secs
    return datetime.fromtimestamp(start, tz=timezone.utc)


@dataclass
class Candle:
    start: datetime
    interval: str
    open: Decimal | None
    high: Decimal | None
    low: Decimal | None
    close: Decimal | None
    volume: Decimal
    buy_volume: Decimal
    sell_volume: Decimal
    unknown_side_volume: Decimal
    notional: Decimal
    trade_count: int
    status: str            # complete | incomplete | partial | empty | gap | before_history
    revision: int = 0

    def as_dict(self) -> dict:
        f = lambda d: None if d is None else str(d)  # noqa: E731
        return {
            "t": int(self.start.timestamp()), "interval": self.interval,
            "o": f(self.open), "h": f(self.high), "l": f(self.low), "c": f(self.close),
            "v": str(self.volume), "vb": str(self.buy_volume), "vs": str(self.sell_volume),
            "vu": str(self.unknown_side_volume), "notional": str(self.notional),
            "n": self.trade_count, "status": self.status, "rev": self.revision,
        }


def _order_key(t: Trade):
    tid = t.venue_trade_id
    return (t.event_time, t.sequence if t.sequence is not None else -1,
            int(tid) if tid.isdigit() else 0, tid)


@dataclass
class CandleAggregator:
    interval: str
    _trades: dict[datetime, dict[str, Trade]] = field(default_factory=dict)
    _revisions: dict[datetime, int] = field(default_factory=dict)
    _emitted: set[datetime] = field(default_factory=set)

    def __post_init__(self) -> None:
        if self.interval not in INTERVALS:
            raise ValueError(f"unité de temps non prise en charge : {self.interval}")

    def add(self, trade: Trade) -> datetime | None:
        """Ajoute une transaction ; renvoie le début de l'intervalle corrigé si elle est tardive."""
        b = bucket_start(trade.event_time, self.interval)
        bucket = self._trades.setdefault(b, {})
        if trade.venue_trade_id in bucket:
            return None  # doublon : idempotent
        bucket[trade.venue_trade_id] = trade
        if b in self._emitted:
            self._revisions[b] = self._revisions.get(b, 0) + 1
            return b
        return None

    def candle(self, b: datetime, now: datetime) -> Candle:
        trades = sorted(self._trades.get(b, {}).values(), key=_order_key)
        end = b + timedelta(seconds=INTERVALS[self.interval])
        zero = Decimal(0)
        if not trades:
            return Candle(b, self.interval, None, None, None, None, zero, zero, zero, zero, zero, 0,
                          "empty" if now >= end else "incomplete", self._revisions.get(b, 0))
        vol = sum((t.size for t in trades), zero)
        vb = sum((t.size for t in trades if t.aggressor is Side.BUY), zero)
        vs = sum((t.size for t in trades if t.aggressor is Side.SELL), zero)
        return Candle(
            start=b, interval=self.interval,
            open=trades[0].price, close=trades[-1].price,
            high=max(t.price for t in trades), low=min(t.price for t in trades),
            volume=vol, buy_volume=vb, sell_volume=vs, unknown_side_volume=vol - vb - vs,
            notional=sum((t.price * t.size for t in trades), zero),
            trade_count=len(trades),
            status="complete" if now >= end else "incomplete",
            revision=self._revisions.get(b, 0),
        )

    def series(self, start: datetime, end: datetime, now: datetime,
               coverage: list[tuple[datetime, datetime]]) -> list[Candle]:
        """Bougies sur [start, end). `coverage` = plages où le flux de transactions était complet."""
        secs = INTERVALS[self.interval]
        out: list[Candle] = []
        b = bucket_start(start, self.interval)
        history_start = min((cs for cs, _ in coverage), default=None)
        while b < end:
            c = self.candle(b, now)
            b_end = b + timedelta(seconds=secs)
            covered = any(cs <= b and b_end <= ce for cs, ce in coverage)
            if c.trade_count == 0 and (not coverage or b_end <= history_start):
                c.status = "before_history"   # avant toute collecte : ni vide, ni trou de flux
            elif c.trade_count == 0 and not covered and b_end <= now:
                c.status = "gap"
            elif c.trade_count > 0 and not covered and c.status == "complete":
                c.status = "partial"  # transactions présentes mais couverture du flux incomplète
            if c.status in ("complete", "empty"):
                self._emitted.add(b)
            out.append(c)
            b = b_end
        return out


def check_against_official(ours: Candle, official: dict, tolerance: Decimal = Decimal(0)) -> list[str]:
    """Compare une bougie agrégée à la bougie officielle de la plateforme ; renvoie les écarts."""
    issues = []
    for k, ours_v in (("open", ours.open), ("high", ours.high), ("low", ours.low), ("close", ours.close)):
        theirs = Decimal(str(official[k]))
        if ours_v is None or abs(ours_v - theirs) > tolerance:
            issues.append(f"{k}: agrégé={ours_v} officiel={theirs}")
    if "volume" in official:
        if abs(ours.volume - Decimal(str(official["volume"]))) > tolerance:
            issues.append(f"volume: agrégé={ours.volume} officiel={official['volume']}")
    return issues
