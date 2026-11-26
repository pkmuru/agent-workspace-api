"""Configuration, read once at start.

- `settings`: from config.yaml, then config.<APP_ENV>.yaml on top. Nothing else.
- `credentials`: from environment variables (locally: .env). Nothing else.

Every setting and its meaning is in config.yaml; this file only says what a valid value is.
"""

import os
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
    YamlConfigSettingsSource,
)

# The project folder (the one with config.yaml), wherever the app is started from.
ROOT = Path(__file__).resolve().parents[2]

# Which config.<APP_ENV>.yaml to read: dev (default), prod, or test (set by the tests).
APP_ENV = os.environ.get("APP_ENV", "dev")
if not (ROOT / f"config.{APP_ENV}.yaml").is_file():
    raise RuntimeError(f"APP_ENV={APP_ENV!r}, but there is no config.{APP_ENV}.yaml in {ROOT}")

NonEmpty = Annotated[str, Field(min_length=1)]

# extra="forbid": a misspelt key in a YAML file stops the start, instead of being ignored.
NO_UNKNOWN_KEYS = ConfigDict(extra="forbid")


class EntraSettings(BaseModel):
    model_config = NO_UNKNOWN_KEYS

    tenant_id: NonEmpty
    client_id: NonEmpty
    api_audience: list[NonEmpty] = Field(min_length=1)
    required_scope: NonEmpty


class DatabaseSettings(BaseModel):
    model_config = NO_UNKNOWN_KEYS

    host: NonEmpty
    port: int
    name: NonEmpty
    user: NonEmpty
    ssl_mode: Literal["disable", "prefer", "require", "verify-ca", "verify-full"]
    # A plain lowercase name: it goes unquoted into the connection's search_path.
    schema_name: Annotated[str, Field(pattern=r"^[a-z_][a-z0-9_]*$", max_length=63)]


class Settings(BaseSettings):
    """config.yaml, with config.<APP_ENV>.yaml on top."""

    model_config = SettingsConfigDict(
        yaml_file=[ROOT / "config.yaml", ROOT / f"config.{APP_ENV}.yaml"],
        extra="forbid",
    )

    entra: EntraSettings
    database: DatabaseSettings
    cors_origins: list[NonEmpty]

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        """Read the YAML files only (no environment variables, no .env).

        deep_merge: config.<APP_ENV>.yaml changes single keys of a section (e.g. database.host)
        and the other keys of that section stay as in config.yaml.
        """
        return (YamlConfigSettingsSource(settings_cls, deep_merge=True),)


class Credentials(BaseSettings):
    """Environment variables (locally: .env; in Azure: app settings). Never in a YAML file."""

    model_config = SettingsConfigDict(env_file=ROOT / ".env", extra="ignore")

    # SecretStr keeps a value out of logs and error messages.
    database_password: SecretStr
    # Only needed to call other APIs for the user (on-behalf-of); see app/core/security.py.
    entra_client_secret: SecretStr | None = None


# A missing, empty or misspelt value stops the start, with a message that names it.
settings = Settings()
credentials = Credentials()
