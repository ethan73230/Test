from datetime import datetime, timezone
from decimal import Decimal as D

from axon.market.orderbook import BookState, Delta, L2Book

T = datetime(2026, 1, 2, tzinfo=timezone.utc)


def snap(book, seq=10):
    book.apply_snapshot(seq, [(D("99"), D("2")), (D("98"), D("5"))], [(D("101"), D("1")), (D("102"), D("4"))], T)


def test_snapshot_then_contiguous_deltas_reconstruct_exactly():
    b = L2Book("i")
    snap(b)
    b.apply_delta(Delta(11, "bid", D("99"), D("3"), T))      # modification
    b.apply_delta(Delta(12, "ask", D("101"), D("0"), T))     # annulation/exécution totale du niveau
    b.apply_delta(Delta(13, "bid", D("100"), D("1"), T))     # nouveau niveau
    assert b.state is BookState.LIVE
    assert b.levels() == {"bids": [("100", "1"), ("99", "3"), ("98", "5")], "asks": [("102", "4")]}
    assert b.mid() == D("101") and b.spread_bps() == D("2") / D("101") * 10000


def test_sequence_gap_invalidates_and_resnapshot_replays_buffer():
    b = L2Book("i")
    snap(b)
    b.apply_delta(Delta(11, "bid", D("99"), D("3"), T))
    b.apply_delta(Delta(13, "bid", D("97"), D("1"), T))      # 12 manquant
    assert b.state is BookState.INVALID and not b.usable and b.gaps == 1
    b.apply_delta(Delta(14, "ask", D("103"), D("2"), T))     # tamponné tant qu'invalide
    # resynchronisation : snapshot à seq 13 ; seul le delta 14 doit être rejoué
    b.apply_snapshot(13, [(D("99"), D("3")), (D("97"), D("1"))], [(D("101"), D("1"))], T)
    assert b.state is BookState.LIVE and b.last_sequence == 14
    assert ("103", "2") in b.levels()["asks"]


def test_deltas_before_snapshot_are_buffered_and_stale_ones_dropped():
    b = L2Book("i")
    b.apply_delta(Delta(9, "bid", D("50"), D("1"), T))       # antérieur au snapshot → ignoré
    b.apply_delta(Delta(11, "bid", D("99"), D("7"), T))
    assert b.state is BookState.SYNCING
    snap(b, 10)
    assert b.state is BookState.LIVE and b.bids[D("99")] == D("7") and D("50") not in b.bids


def test_crossed_book_invalidated():
    b = L2Book("i")
    snap(b)
    b.apply_delta(Delta(11, "bid", D("101.5"), D("1"), T))
    assert b.state is BookState.INVALID and "croisé" in b.invalid_reason


def test_duplicate_delta_ignored():
    b = L2Book("i")
    snap(b)
    b.apply_delta(Delta(11, "bid", D("99"), D("3"), T))
    b.apply_delta(Delta(11, "bid", D("99"), D("9"), T))
    assert b.bids[D("99")] == D("3")


def test_imbalance_and_zero_denominator():
    b = L2Book("i")
    assert b.imbalance(D(10)) is None
    snap(b)
    bid, ask = b.depth_within_bps(D(200))   # ±2 % autour de 100
    assert bid == D("99") * 2 + D("98") * 5 and ask == D("101") + D("102") * 4
    assert b.imbalance(D(200)) == (bid - ask) / (bid + ask)
