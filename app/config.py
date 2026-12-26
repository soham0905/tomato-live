"""Runtime settings kept entirely in environment variables."""

from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_env: str = "local"
    database_url: str
    database_url_sync: str
    redis_url: str
    celery_broker_url: str
    celery_result_backend: str
    jwt_secret: str = Field(min_length=24)
    payment_webhook_secret: str = Field(min_length=12)
    enable_eval_endpoints: bool = False
    bootstrap_admin_email: str | None = None
    bootstrap_admin_password: str | None = Field(default=None, min_length=10)
    location_ttl_seconds: int = 60
    offer_ttl_seconds: int = 30
    rate_limit_per_minute: int = Field(default=12000, ge=1)


@lru_cache
def settings() -> Settings:
    return Settings()

