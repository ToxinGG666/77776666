from functools import lru_cache
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "WeatherPulse"
    database_url: str | None = None
    postgres_url: str | None = None
    database_url_unpooled: str | None = None
    postgres_url_non_pooling: str | None = None

    cache_ttl_minutes: int = 10
    snapshot_ttl_days: int = 30
    default_lang: str = "zh_tw"
    default_units: str = "metric"
    weather_api_timeout_seconds: float = 8.0
    max_city_length: int = 80
    max_snapshot_bytes: int = 32_768
    recent_cities_limit: int = 8

    @property
    def effective_database_url(self) -> str | None:
        raw = (self.database_url or self.postgres_url or "").strip()
        return raw or None

    @property
    def effective_migration_url(self) -> str | None:
        raw = (
            self.database_url_unpooled
            or self.postgres_url_non_pooling
            or self.database_url
            or self.postgres_url
            or ""
        ).strip()
        return raw or None


@lru_cache
def get_settings() -> Settings:
    return Settings()
