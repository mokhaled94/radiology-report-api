import hashlib
import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.security import APIKeyHeader
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest
from pydantic import ValidationError
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from . import limits
from .config import Settings, get_settings
from .db import ApiKey, Base, Prediction
from .extractor import PROMPT_VERSION, ExtractionError, Extractor, LlmExtractor
from .keys import find_key
from .schemas import HistoryItem, PredictionOut, ReportIn, StructuredReport

log = logging.getLogger("uvicorn.error")

REQUESTS = Counter("http_requests_total", "HTTP requests", ["method", "path", "status"])
LATENCY = Histogram(
    "http_request_duration_seconds",
    "Request latency",
    ["path"],
    buckets=(0.005, 0.025, 0.1, 0.5, 1, 2.5, 5, 10, 30, 60),
)
CACHE = Counter("prediction_cache_total", "Cache lookups", ["outcome"])
LLM_ERRORS = Counter("llm_errors_total", "Failed model calls", ["reason"])


def create_app(
    settings: Settings | None = None,
    extractor: Extractor | None = None,
    redis: Redis | None = None,
) -> FastAPI:
    cfg = settings or get_settings()
    model = extractor or LlmExtractor(cfg.llm, cfg.llm_timeout_seconds)
    engine = create_async_engine(cfg.database_url, pool_pre_ping=True)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    store = redis or Redis.from_url(
        cfg.redis_url, socket_timeout=2, socket_connect_timeout=2, decode_responses=True
    )

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        yield
        await store.aclose()
        await engine.dispose()

    app = FastAPI(
        title="Radiology Report API",
        version="0.1.0",
        description="Turns free-text radiology reports into structured data. Send only "
        "de-identified text. Output is for research and engineering, not clinical use.",
        lifespan=lifespan,
    )

    @app.middleware("http")
    async def measure(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        start, status = time.perf_counter(), 500
        try:
            response = await call_next(request)
            status = response.status_code
            return response
        finally:
            # Use the route template: raw paths would create unlimited label values.
            path = getattr(request.scope.get("route"), "path", "unmatched")
            REQUESTS.labels(request.method, path, status).inc()
            LATENCY.labels(path).observe(time.perf_counter() - start)

    async def session() -> AsyncIterator[AsyncSession]:
        async with sessions() as s:
            yield s

    Session = Annotated[AsyncSession, Depends(session)]
    header = APIKeyHeader(name="X-API-Key", auto_error=False)

    async def authenticate(db: Session, key: Annotated[str | None, Depends(header)]) -> ApiKey:
        found = await find_key(db, key) if key else None
        if not found:
            raise HTTPException(401, "Missing or invalid API key")
        return found

    Caller = Annotated[ApiKey, Depends(authenticate)]

    async def rate_limit(caller: Caller, response: Response) -> None:
        try:
            allowed, left, wait = await limits.check(
                store, str(caller.id), cfg.rate_limit, cfg.rate_window_seconds
            )
        except RedisError:
            # Each request costs money, so an unavailable limiter means no.
            raise HTTPException(503, "Rate limiter unavailable") from None
        if not allowed:
            raise HTTPException(429, "Rate limit exceeded", {"Retry-After": str(wait)})
        response.headers["X-RateLimit-Remaining"] = str(left)

    async def read_cache(key: str) -> StructuredReport | None:
        try:
            raw = await store.get(key)
            return StructuredReport.model_validate_json(raw) if raw else None
        except (RedisError, ValidationError):
            return None  # a broken cache only costs speed

    @app.post("/predict", dependencies=[Depends(rate_limit)])
    async def predict(body: ReportIn, caller: Caller, db: Session) -> PredictionOut:
        """Extract structured findings from one report."""
        start = time.perf_counter()
        report = " ".join(body.report.split())
        digest = hashlib.sha256(report.encode()).hexdigest()
        cache_key = f"prediction:{PROMPT_VERSION}:{model.model}:{digest}"

        result = await read_cache(cache_key)
        cached = result is not None
        CACHE.labels("hit" if cached else "miss").inc()
        if result is None:
            try:
                result = await model.extract(report)
            except ExtractionError as exc:
                LLM_ERRORS.labels(str(exc)).inc()
                log.warning("model call failed: %s", exc)
                raise HTTPException(502, "The model could not process this report") from None
            try:
                await store.set(cache_key, result.model_dump_json(), ex=cfg.cache_ttl_seconds)
            except RedisError:
                log.warning("cache write failed")

        latency = round((time.perf_counter() - start) * 1000, 1)
        row = Prediction(
            api_key_id=caller.id,
            input_hash=digest,
            model=model.model,
            result=result.model_dump(),
            cached=cached,
            latency_ms=latency,
        )
        db.add(row)
        await db.commit()
        return PredictionOut(
            id=row.id, result=result, model=model.model, cached=cached, latency_ms=latency
        )

    @app.get("/history")
    async def history(
        caller: Caller,
        db: Session,
        limit: Annotated[int, Query(ge=1, le=100)] = 20,
        before_id: Annotated[int | None, Query(description="Page back from this id")] = None,
    ) -> list[HistoryItem]:
        """Your own predictions, newest first."""
        query = select(Prediction).where(Prediction.api_key_id == caller.id)
        if before_id is not None:
            query = query.where(Prediction.id < before_id)
        rows = await db.scalars(query.order_by(Prediction.id.desc()).limit(limit))
        return [HistoryItem.model_validate(r, from_attributes=True) for r in rows]

    @app.get("/health")
    async def health(db: Session, response: Response) -> dict[str, str]:
        """Check that PostgreSQL and Redis answer."""
        checks = {"database": "ok", "redis": "ok"}
        try:
            await db.execute(text("SELECT 1"))
        except Exception:
            checks["database"] = "down"
        try:
            await store.ping()
        except RedisError:
            checks["redis"] = "down"
        if "down" in checks.values():
            response.status_code = 503
        return checks

    @app.get("/metrics", include_in_schema=False)
    async def metrics() -> Response:
        return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)

    return app
