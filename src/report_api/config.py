from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="API_", env_file=".env", extra="ignore")

    llm: str = "anthropic:claude-haiku-5-5"
    llm_timeout_seconds: float = 45
    database_url: str = "postgresql+asyncpg://reports:reports@localhost:5432/reports"
    redis_url: str = "redis://localhost:6379/0"
    cache_ttl_seconds: int = 86_400
    rate_limit: int = 30  # requests per window for each key
    rate_window_seconds: int = 60


@lru_cache
def get_settings() -> Settings:
    return Settings()
