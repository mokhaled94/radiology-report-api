import asyncio
import os

import fakeredis
import pytest
from fastapi.testclient import TestClient
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from report_api.config import Settings
from report_api.db import ApiKey, Base
from report_api.extractor import ExtractionError
from report_api.keys import create_key
from report_api.main import create_app
from report_api.schemas import Finding, StructuredReport

REPORT = "CT chest. Findings: 6 mm nodule in the right upper lobe. No effusion."
RESULT = StructuredReport(
    modality="CT",
    body_region="chest",
    findings=[
        Finding(
            description="nodule", location="right upper lobe", status="present", measurement="6 mm"
        )
    ],
    summary="A 6 mm nodule.",
    follow_up=None,
)


class FakeExtractor:
    model = "fake"

    def __init__(self):
        self.calls = 0
        self.error = None

    async def extract(self, report):
        self.calls += 1
        if self.error:
            raise ExtractionError(self.error)
        return RESULT


class Env:
    def __init__(self, tmp_path):
        # Set TEST_DATABASE_URL and TEST_REDIS_URL to run against the real services.
        self.url = os.getenv("TEST_DATABASE_URL", f"sqlite+aiosqlite:///{tmp_path}/t.db")
        redis_url = os.getenv("TEST_REDIS_URL")
        self.redis = (
            Redis.from_url(redis_url, decode_responses=True)
            if redis_url
            else fakeredis.FakeAsyncRedis(decode_responses=True)
        )
        self.extractor = FakeExtractor()
        settings = Settings(database_url=self.url, rate_limit=3)
        self.app = create_app(settings, self.extractor, self.redis)
        self.keys = asyncio.run(self.prepare(redis_url))

    async def prepare(self, redis_url):
        if redis_url:
            async with Redis.from_url(redis_url) as r:
                await r.flushdb()
        engine = create_async_engine(self.url)
        async with engine.begin() as c:
            await c.run_sync(Base.metadata.drop_all)
            await c.run_sync(Base.metadata.create_all)
        async with async_sessionmaker(engine)() as s:
            keys = [await create_key(s, name) for name in ("alice", "bob")]
            stored = await s.get(ApiKey, 1)
            assert stored.key_hash not in keys and len(stored.key_hash) == 64
        await engine.dispose()
        return keys


@pytest.fixture
def env(tmp_path):
    return Env(tmp_path)


@pytest.fixture
def client(env):
    with TestClient(env.app) as c:
        yield c


def predict(client, key, report=REPORT):
    return client.post("/predict", json={"report": report}, headers={"X-API-Key": key})


def test_requires_a_valid_key(client):
    assert client.post("/predict", json={"report": REPORT}).status_code == 401
    assert predict(client, "rr_wrong").status_code == 401
    assert client.get("/history").status_code == 401


def test_second_identical_report_comes_from_cache(client, env):
    first = predict(client, env.keys[0]).json()
    second = predict(client, env.keys[0], f"  {REPORT}\n").json()
    assert (first["cached"], second["cached"], env.extractor.calls) == (False, True, 1)
    assert first["result"] == second["result"] == RESULT.model_dump()


def test_rate_limit_is_per_key(client, env):
    left = [predict(client, env.keys[0]).headers["X-RateLimit-Remaining"] for _ in range(3)]
    assert left == ["2", "1", "0"]
    blocked = predict(client, env.keys[0])
    assert blocked.status_code == 429
    assert 1 <= int(blocked.headers["Retry-After"]) <= 60
    assert predict(client, env.keys[1]).status_code == 200


def test_history_is_private_and_paged(client, env):
    for _ in range(3):
        predict(client, env.keys[0])
    mine = {"X-API-Key": env.keys[0]}
    rows = client.get("/history?limit=2", headers=mine).json()
    assert len(rows) == 2 and rows[0]["id"] > rows[1]["id"]
    older = client.get(f"/history?before_id={rows[1]['id']}", headers=mine).json()
    assert len(older) == 1
    assert client.get("/history", headers={"X-API-Key": env.keys[1]}).json() == []


def test_model_failure_is_502_and_not_cached(client, env):
    env.extractor.error = "TimeoutError"
    response = predict(client, env.keys[0])
    assert response.status_code == 502 and "Timeout" not in response.text
    env.extractor.error = None
    assert predict(client, env.keys[0]).json()["cached"] is False


def test_input_is_validated(client, env):
    assert predict(client, env.keys[0], "short").status_code == 422


def test_health_and_metrics(client, env):
    assert client.get("/health").json() == {"database": "ok", "redis": "ok"}
    predict(client, env.keys[0])
    client.get("/random-path")
    body = client.get("/metrics").text
    assert 'path="/predict"' in body and 'path="unmatched"' in body
    assert "random-path" not in body


def test_redis_outage_blocks_paid_calls(tmp_path):
    env = Env(tmp_path)
    down = Redis(host="127.0.0.1", port=1, socket_connect_timeout=0.2)
    app = create_app(Settings(database_url=env.url), env.extractor, down)
    with TestClient(app) as client:
        assert predict(client, env.keys[0]).status_code == 503
        assert client.get("/health").status_code == 503
    assert env.extractor.calls == 0
