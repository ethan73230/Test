from datetime import datetime, timedelta, timezone
from decimal import Decimal as D

from fastapi.testclient import TestClient

from axon.adapters.coinbase import INFO
from axon.api.app import create_app
from axon.domain.events import Side, Trade
from axon.domain.seed import build_registry
from axon.ingest.service import TradeIngestor
from axon.storage.db import Store

T0 = datetime(2026, 1, 2, 3, 4, 0, tzinfo=timezone.utc)


class FakeAdapter:
    info = INFO


def test_migrations_up_down_up(tmp_path):
    s = Store(tmp_path / "a.db")
    assert s.schema_version() == 1
    s.migrate(0)
    assert s.schema_version() == 0
    s.migrate()
    assert s.schema_version() == 1 and s.ping()


def _ingestor(tmp_path):
    reg = build_registry()
    inst = reg.instruments["coinbase:spot:BTC-USD"]
    store = Store(tmp_path / "i.db")
    store.upsert_instruments(reg.instruments.values())
    return store, inst, TradeIngestor(store, FakeAdapter(), [inst])


def mk(inst, seq, sec, px="100"):
    return Trade(inst.instrument_id, str(seq), D(px), D("1"), Side.BUY, T0 + timedelta(seconds=sec), seq)


def test_ingest_dedup_coverage_and_gap_detection(tmp_path):
    store, inst, ing = _ingestor(tmp_path)
    ing.ingest_batch(inst, [mk(inst, 1, 1), mk(inst, 2, 2)], T0 + timedelta(seconds=10))
    ing.ingest_batch(inst, [mk(inst, 2, 2), mk(inst, 3, 20)], T0 + timedelta(seconds=30))   # 2 = doublon
    st = ing.states[inst.instrument_id]
    assert st.inserted == 3 and st.duplicates == 1 and st.gaps == 0
    assert len(store.coverage(inst.instrument_id)) == 1
    ing.ingest_batch(inst, [mk(inst, 10, 100)], T0 + timedelta(seconds=110))               # 4..9 manquants
    assert st.gaps == 1 and len(store.coverage(inst.instrument_id)) == 2
    # contrainte d'unicité : même si le cache de dédup est vidé, la base refuse le doublon
    ing.dedup._seen.clear()
    ing.ingest_batch(inst, [mk(inst, 1, 1)], T0 + timedelta(seconds=200))
    assert store.counts()["trades"] == 4


def test_point_in_time_query_excludes_future_availability(tmp_path):
    store, inst, ing = _ingestor(tmp_path)
    ing.ingest_batch(inst, [mk(inst, 1, 1)], T0 + timedelta(seconds=5))
    ing.ingest_batch(inst, [mk(inst, 2, 2)], T0 + timedelta(seconds=500))  # connue seulement à +500 s
    as_of = T0 + timedelta(seconds=60)
    seen = store.trades(inst.instrument_id, 0, 9e12, as_of=as_of)
    assert [t.venue_trade_id for t in seen] == ["1"]


def test_api_demo_mode_is_labelled_and_honest(tmp_path):
    app = create_app(mode="demo", db_path=str(tmp_path / "d.db"))
    with TestClient(app) as c:
        h = c.get("/api/health").json()
        by_id = {x["id"]: x for x in h["components"]}
        assert h["meta"]["mode"] == "demo"
        assert by_id["ingest"]["status"] == "DEGRADED"
        assert by_id["live_exec"]["status"] == "DISABLED" and by_id["paper"]["status"] == "DISABLED"
        r = c.get("/api/market/candles", params={"instrument_id": "coinbase:spot:BTC-USD", "interval": "1m",
                                                 "start": int((datetime.now(timezone.utc) - timedelta(hours=5)).timestamp())})
        body = r.json()
        assert r.status_code == 200 and body["meta"]["quality"] == "fixture"
        counts = body["meta"]["coverage"]["bucket_status_counts"]
        assert counts.get("gap", 0) >= 1 and counts.get("complete", 0) > 100
        assert c.get("/api/market/candles", params={"instrument_id": "nope:x", "interval": "1m"}).status_code == 404
        e = c.get("/api/market/candles", params={"instrument_id": "coinbase:spot:BTC-USD", "interval": "7m"})
        assert e.status_code == 400 and e.json()["error"]["code"] == "unsupported"
        big = c.get("/api/market/candles", params={"instrument_id": "coinbase:spot:BTC-USD", "interval": "1s",
                                                   "start": 0, "end": 10_000})
        assert big.status_code == 400
        s = c.get("/api/market/summary").json()["data"]
        assert {x["instrument_id"] for x in s} >= {"coinbase:spot:BTC-USD", "kraken:spot:SOL-USD"}
        assert c.get("/").status_code == 200


def test_api_live_mode_without_network_reports_not_ready(tmp_path):
    app = create_app(mode="live", db_path=str(tmp_path / "l.db"), start_ingest=False)
    with TestClient(app) as c:
        comps = {x["id"]: x for x in c.get("/api/health").json()["components"]}
        assert comps["history"]["status"] == "DEGRADED"       # aucune donnée : pas de fausse coche verte
        s = c.get("/api/market/summary").json()["data"]
        assert all(x["status"] == "unavailable" for x in s)


async def test_malformed_payload_is_quarantined_and_not_stored(tmp_path):
    import pytest
    from axon.domain.events import ValidationError

    class BadAdapter:
        info = INFO

        async def fetch_trades(self, *a, **k):
            raise ValidationError("price: doit être > 0 (reçu -5)")

    reg = build_registry()
    inst = reg.instruments["coinbase:spot:BTC-USD"]
    store = Store(tmp_path / "q.db")
    ing = TradeIngestor(store, BadAdapter(), [inst])
    with pytest.raises(ValidationError):
        await ing._poll_one(inst)
    assert store.counts()["quarantine"] == 1 and store.counts()["trades"] == 0
    assert ing.states[inst.instrument_id].quarantined == 1


def test_book_endpoint_is_honestly_unavailable_without_feed(tmp_path):
    app = create_app(mode="demo", db_path=str(tmp_path / "b.db"))
    with TestClient(app) as c:
        r = c.get("/api/market/book", params={"instrument_id": "kraken:spot:BTC-USD"})
        assert r.status_code == 503 and r.json()["error"]["code"] == "unavailable"
        assert c.get("/api/market/book", params={"instrument_id": "nope"}).status_code == 404
