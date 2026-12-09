"""Registre canonique des actifs, plateformes et instruments.

Règles :
- un actif est identifié par (chaîne, adresse de contrat) quand il en a une, jamais par son seul ticker ;
- USD, USDT et USDC sont des devises de cotation distinctes ; aucune conversion implicite ;
- toutes les quantités de prix/taille sont des Decimal exacts.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from enum import Enum


class InstrumentKind(str, Enum):
    SPOT = "spot"
    PERPETUAL = "perpetual"
    FUTURE = "future"
    OPTION = "option"


class ContractType(str, Enum):
    NONE = "none"        # spot
    LINEAR = "linear"    # règlement dans la devise de cotation
    INVERSE = "inverse"  # règlement dans l'actif de base, taille exprimée en devise de cotation


class InstrumentStatus(str, Enum):
    ACTIVE = "active"
    HALTED = "halted"
    DELISTED = "delisted"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class Asset:
    asset_id: str                    # ex. "btc", "usdc:ethereum:0xa0b8…"
    symbol: str                      # ticker affiché, non unique
    name: str
    chain: str | None = None         # None pour un actif natif hors contrat (BTC) ou une monnaie fiat
    contract_address: str | None = None
    decimals: int | None = None
    is_fiat: bool = False

    def __post_init__(self) -> None:
        if self.contract_address and not self.chain:
            raise ValueError(f"{self.asset_id}: adresse de contrat sans chaîne")


@dataclass(frozen=True)
class Venue:
    venue_id: str
    name: str
    kind: str                        # "cex" | "dex"
    docs_url: str


@dataclass(frozen=True)
class Instrument:
    instrument_id: str               # canonique : "<venue>:<kind>:<BASE>-<QUOTE>[...]"
    venue_id: str
    venue_symbol: str                # identifiant d'origine du fournisseur, conservé tel quel
    kind: InstrumentKind
    base_asset: str
    quote_asset: str
    settle_asset: str
    tick_size: Decimal
    lot_size: Decimal
    contract_type: ContractType = ContractType.NONE
    contract_multiplier: Decimal = Decimal(1)
    expiry: datetime | None = None
    strike: Decimal | None = None
    option_type: str | None = None   # "call" | "put"
    order_types: tuple[str, ...] = ()
    status: InstrumentStatus = InstrumentStatus.ACTIVE

    def __post_init__(self) -> None:
        if self.tick_size <= 0 or self.lot_size <= 0:
            raise ValueError(f"{self.instrument_id}: tick/lot doivent être > 0")
        if self.kind is InstrumentKind.SPOT and self.contract_type is not ContractType.NONE:
            raise ValueError(f"{self.instrument_id}: un spot n'a pas de type de contrat")
        if self.kind in (InstrumentKind.PERPETUAL, InstrumentKind.FUTURE) and self.contract_type is ContractType.NONE:
            raise ValueError(f"{self.instrument_id}: un dérivé doit être linéaire ou inverse")
        if self.kind is InstrumentKind.FUTURE and self.expiry is None:
            raise ValueError(f"{self.instrument_id}: une future à échéance exige une date d'échéance")
        if self.kind is InstrumentKind.OPTION and (self.strike is None or self.option_type not in ("call", "put") or self.expiry is None):
            raise ValueError(f"{self.instrument_id}: option incomplète (strike/type/échéance)")

    # --- conversions de contrats ---------------------------------------------------------
    def notional_in_quote(self, contracts: Decimal, price: Decimal) -> Decimal:
        """Notionnel en devise de cotation pour `contracts` contrats à `price`.

        spot / linéaire : contracts × multiplicateur × prix
        inverse        : contracts × multiplicateur (le contrat vaut un montant fixe en cotation)
        """
        if price <= 0:
            raise ValueError("prix non positif")
        if self.contract_type is ContractType.INVERSE:
            return contracts * self.contract_multiplier
        return contracts * self.contract_multiplier * price

    def base_quantity(self, contracts: Decimal, price: Decimal) -> Decimal:
        """Quantité équivalente en actif de base."""
        if price <= 0:
            raise ValueError("prix non positif")
        if self.contract_type is ContractType.INVERSE:
            return contracts * self.contract_multiplier / price
        return contracts * self.contract_multiplier


@dataclass
class SymbolMapping:
    venue_id: str
    venue_symbol: str
    instrument_id: str
    valid_from: datetime
    valid_to: datetime | None = None


@dataclass
class InstrumentRegistry:
    assets: dict[str, Asset] = field(default_factory=dict)
    venues: dict[str, Venue] = field(default_factory=dict)
    instruments: dict[str, Instrument] = field(default_factory=dict)
    mappings: list[SymbolMapping] = field(default_factory=list)

    def add_asset(self, asset: Asset) -> None:
        existing = self.assets.get(asset.asset_id)
        if existing and existing != asset:
            raise ValueError(f"actif {asset.asset_id} déjà enregistré avec d'autres attributs")
        for a in self.assets.values():
            if (asset.contract_address and a.contract_address == asset.contract_address
                    and a.chain == asset.chain and a.asset_id != asset.asset_id):
                raise ValueError(f"contrat {asset.chain}:{asset.contract_address} déjà lié à {a.asset_id}")
        self.assets[asset.asset_id] = asset

    def add_venue(self, venue: Venue) -> None:
        self.venues[venue.venue_id] = venue

    def add_instrument(self, inst: Instrument, valid_from: datetime) -> None:
        for ref in (inst.base_asset, inst.quote_asset, inst.settle_asset):
            if ref not in self.assets:
                raise KeyError(f"{inst.instrument_id}: actif inconnu {ref}")
        if inst.venue_id not in self.venues:
            raise KeyError(f"{inst.instrument_id}: plateforme inconnue {inst.venue_id}")
        self.instruments[inst.instrument_id] = inst
        self.mappings.append(SymbolMapping(inst.venue_id, inst.venue_symbol, inst.instrument_id, valid_from))

    def resolve(self, venue_id: str, venue_symbol: str, at: datetime | None = None) -> Instrument:
        for m in reversed(self.mappings):
            if m.venue_id == venue_id and m.venue_symbol == venue_symbol:
                if at is None or (m.valid_from <= at and (m.valid_to is None or at < m.valid_to)):
                    return self.instruments[m.instrument_id]
        raise KeyError(f"symbole non mappé : {venue_id}/{venue_symbol}")

    def by_symbol(self, symbol: str) -> list[Asset]:
        """Tous les actifs partageant un ticker : l'appelant doit lever l'ambiguïté."""
        return [a for a in self.assets.values() if a.symbol.upper() == symbol.upper()]
