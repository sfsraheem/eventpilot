from dataclasses import dataclass
from functools import lru_cache
from typing import Literal

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class AgentSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    llm_provider: Literal["anthropic", "openai"] = "anthropic"
    llm_model: str = "claude-sonnet-5-5"
    anthropic_api_key: SecretStr | None = None
    openai_api_key: SecretStr | None = None
    event_api_url: str = "http://localhost:8000"
    # Budgets and recovery limits (guardrails). Exceeding a budget aborts the run cleanly.
    max_steps: int = 60
    max_llm_calls: int = 5
    max_cost_usd: float = 0.50
    max_replans: int = 2
    max_retries_per_step: int = 2
    retry_backoff_s: float = 0.5

    def limits(self) -> "Limits":
        return Limits(
            max_steps=self.max_steps, max_llm_calls=self.max_llm_calls, max_cost_usd=self.max_cost_usd,
            max_replans=self.max_replans, max_retries_per_step=self.max_retries_per_step,
            retry_backoff_s=self.retry_backoff_s,
        )


@dataclass(frozen=True)
class Limits:
    max_steps: int = 60
    max_llm_calls: int = 5
    max_cost_usd: float = 0.50
    max_replans: int = 2
    max_retries_per_step: int = 2
    retry_backoff_s: float = 0.0


@lru_cache
def get_agent_settings() -> AgentSettings:
    return AgentSettings()
