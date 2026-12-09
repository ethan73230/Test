"""Kraken Spot WebSocket v2 — carnet L2 public contrôlé par empreinte CRC32.

Sources (docs.kraken.com, consultées le 2026-12-09) :
- wss://ws.kraken.com/v2, canal `book`, profondeurs 10/25/100/500/1000 ; messages `snapshot` puis `update`,
  chacun avec `symbol`, `bids`, `asks` (objets price/qty), `checksum`, `timestamp`.
- Guide « book v2 » : empreinte = CRC32 non signé de (10 meilleurs asks croissants, puis 10 meilleurs bids
  décroissants), chaque niveau = prix puis quantité sans le point décimal et sans zéros de tête, avec toutes
  les décimales de l'instrument. `qty = 0` supprime le niveau. Le client doit tronquer son carnet à la
  profondeur souscrite après chaque mise à jour (pas de qty=0 pour les niveaux qui sortent de la fenêtre).

Kraken n'envoie pas de numéro de séquence sur ce canal : l'intégrité repose sur l'empreinte. Une empreinte
fausse invalide le carnet et déclenche une resouscription (nouveau snapshot).
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
import zlib
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal

from ..domain.events import ValidationError
from ..market.orderbook import BookState, L2Book
from .base import AdapterHealth, Backoff

log = logging.getLogger("axon.kraken_ws")

WS_URL = "wss://ws.kraken.com/v2"
DEPTHS = (10, 25, 100, 500, 1000)


def _fmt(value: Decimal, exponent: int) -> str:
    """Formate avec la précision de l'instrument, retire le point et les zéros de tête."""
    q = value.quantize(Decimal(1).scaleb(exponent))
    s = format(q, "f").replace(".", "").lstrip("0")
    return s or "0"


def kraken_checksum(asks: list[tuple[Decimal, Decimal]], bids: list[tuple[Decimal, Decimal]],
                    price_exp: int, qty_exp: int) -> int:
    """asks triés croissants, bids triés décroissants ; seuls les 10 premiers comptent."""
    payload = "".join(_fmt(p, price_exp) + _fmt(q, qty_exp) for p, q in asks[:10])
    payload += "".join(_fmt(p, price_exp) + _fmt(q, qty_exp) for p, q in bids[:10])
    return zlib.crc32(payload.encode()) & 0xFFFFFFFF


@dataclass
class ChecksummedBook(L2Book):
    """Carnet sans séquence, validé par empreinte à chaque message."""
    depth: int = 25
    price_exp: int = -1          # exposant décimal du tick (ex. 0.1 → -1)
    qty_exp: int = -8
    checksum_ok: int = 0
    checksum_fail: int = 0
    messages: int = 0
    last_received_at: datetime | None = None   # horloge locale : sert à la fraîcheur (l'heure plateforme sert à l'analytique)

    def _apply_levels(self, side: dict, levels: list[dict]) -> None:
        for lv in levels:
            price = Decimal(str(lv["price"]))
            qty = Decimal(str(lv["qty"]))
            if price <= 0 or qty < 0:
                raise ValidationError(f"niveau invalide {lv!r}")
            if qty == 0:
                side.pop(price, None)
            else:
                side[price] = qty

    def _truncate(self) -> None:
        for p in sorted(self.bids, reverse=True)[self.depth:]:
            del self.bids[p]
        for p in sorted(self.asks)[self.depth:]:
            del self.asks[p]

    def _verify(self, expected: int | None) -> None:
        if expected is None:
            self.invalidate("message sans empreinte")
            return
        asks = sorted(self.asks.items())
        bids = sorted(self.bids.items(), reverse=True)
        got = kraken_checksum(asks, bids, self.price_exp, self.qty_exp)
        if got != int(expected):
            self.checksum_fail += 1
            self.invalidate(f"empreinte CRC32 fausse : calculée {got}, attendue {expected}")
        else:
            self.checksum_ok += 1

    def on_message(self, msg_type: str, data: dict, event_time: datetime) -> None:
        self.messages += 1
        self.last_received_at = datetime.now(timezone.utc)
        if msg_type == "snapshot":
            self.bids, self.asks = {}, {}
            self._apply_levels(self.bids, data.get("bids", []))
            self._apply_levels(self.asks, data.get("asks", []))
            self._truncate()
            self.state = BookState.LIVE
            self.invalid_reason = None
        elif msg_type == "update":
            if self.state is not BookState.LIVE:
                return  # en attente d'un nouveau snapshot
            self._apply_levels(self.bids, data.get("bids", []))
            self._apply_levels(self.asks, data.get("asks", []))
            self._truncate()
        else:
            return
        self.last_event_time = event_time
        self._verify(data.get("checksum"))
        if self.state is BookState.LIVE:
            self._check_crossed()

    def stats(self) -> dict:
        return {"state": self.state.value, "invalid_reason": self.invalid_reason, "depth": self.depth,
                "checksum_ok": self.checksum_ok, "checksum_fail": self.checksum_fail, "messages": self.messages,
                "last_event_time": self.last_event_time.isoformat() if self.last_event_time else None,
                "last_received_at": self.last_received_at.isoformat() if self.last_received_at else None,
                "clock_skew_s": (self.last_received_at - self.last_event_time).total_seconds()
                if self.last_received_at and self.last_event_time else None}


def exponent_of(step: Decimal) -> int:
    return step.normalize().as_tuple().exponent


def parse_ts(s: str | None) -> datetime:
    if not s:
        return datetime.now(timezone.utc)
    return datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(timezone.utc)


@dataclass
class KrakenBookFeed:
    """Client WebSocket : un abonnement `book` pour plusieurs symboles, reconnexion avec backoff."""
    symbols: dict[str, ChecksummedBook]          # "BTC/USD" → carnet
    depth: int = 25
    url: str = WS_URL
    health: AdapterHealth = field(default_factory=lambda: AdapterHealth("kraken.spot.ws.book"))
    reconnects: int = 0
    resubscribes: int = 0
    _stop: asyncio.Event = field(default_factory=asyncio.Event)

    def handle(self, raw: str | bytes) -> list[str]:
        """Traite un message ; renvoie la liste des symboles à resouscrire (empreinte fausse)."""
        msg = json.loads(raw, parse_float=Decimal)
        if msg.get("channel") != "book" or msg.get("type") not in ("snapshot", "update"):
            return []
        bad = []
        for data in msg.get("data", []):
            book = self.symbols.get(data.get("symbol"))
            if book is None:
                continue
            try:
                book.on_message(msg["type"], data, parse_ts(data.get("timestamp")))
            except ValidationError as e:
                book.invalidate(str(e))
            if book.state is BookState.INVALID:
                bad.append(data["symbol"])
        return bad

    def _sub(self, method: str, symbols: list[str]) -> str:
        return json.dumps({"method": method, "params": {"channel": "book", "symbol": symbols, "depth": self.depth}})

    async def run(self) -> None:
        import websockets
        backoff = Backoff(base_s=1, cap_s=30)
        while not self._stop.is_set():
            t0 = time.perf_counter()
            try:
                async with websockets.connect(self.url, open_timeout=10, ping_interval=20, ping_timeout=20,
                                              max_size=2**22) as ws:
                    await ws.send(self._sub("subscribe", list(self.symbols)))
                    first = True
                    while not self._stop.is_set():
                        raw = await asyncio.wait_for(ws.recv(), timeout=30)
                        if first:
                            self.health.ok((time.perf_counter() - t0) * 1000)
                            backoff.reset()
                            first = False
                        bad = self.handle(raw)
                        self.health.last_success = datetime.now(timezone.utc)
                        if bad:
                            self.resubscribes += 1
                            await ws.send(self._sub("unsubscribe", bad))
                            await ws.send(self._sub("subscribe", bad))
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001 — réseau, timeout, fermeture : on reconnecte
                self.health.fail(f"{type(e).__name__}: {e}")
                for b in self.symbols.values():
                    b.invalidate("connexion perdue : en attente d'un nouveau snapshot")
                self.reconnects += 1
                await asyncio.sleep(backoff.next_delay())

    def stop(self) -> None:
        self._stop.set()
