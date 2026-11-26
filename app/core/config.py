"""Settings, read from the environment (and `.env` in development)."""

from typing import Annotated

from pydantic import BeforeValidator, Field, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


def _comma_separated(value: object) -> object:
    if isinstance(value, str):
        return [item.strip() for item in value.split(",") if item.strip()]
    return value


# `a,b` in the environment becomes ["a", "b"] (NoDecode: don't expect JSON).
CommaSeparated = Annotated[list[str], NoDecode, BeforeValidator(_comma_separated)]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    entra_tenant_id: str = Field(min_length=1)
    # Audiences of this API's app registration; a token for another API is refused.
    entra_api_audience: CommaSeparated = Field(min_length=1)
    entra_required_scope: str = ""

    database_url: str = Field(min_length=1)

    cors_origins: CommaSeparated = ["http://localhost:5173"]

    @field_validator("database_url")
    @classmethod
    def use_psycopg(cls, url: str) -> str:
        """A plain postgresql:// URL (what Azure and most tools hand out) means psycopg 3 here."""
        for prefix in ("postgresql://", "postgres://"):
            if url.startswith(prefix):
                return "postgresql+psycopg://" + url.removeprefix(prefix)
        return url


# Read once, when the app starts. A missing required value stops the start with a clear error.
settings = Settings()
