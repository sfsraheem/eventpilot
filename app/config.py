from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """App settings loaded from environment / .env. No secrets in code."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "postgresql+psycopg://eventpilot:eventpilot@localhost:5433/eventpilot"
    test_database_url: str = (
        "postgresql+psycopg://eventpilot:eventpilot@localhost:5433/eventpilot_test"
    )


@lru_cache
def get_settings() -> Settings:
    return Settings()
