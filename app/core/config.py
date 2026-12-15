"""Configuration, read once at start.

- `settings`: from config.yaml, then config.<APP_ENV>.yaml on top. Nothing else.
- `credentials`: from environment variables (locally: .env). Nothing else.

Every setting and its meaning is in config.yaml; this file only says what a valid value is.
"""

import os
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, BaseModel, BeforeValidator, ConfigDict, Field, SecretStr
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


def quoted(value: Any) -> Any:
    """A GPN must be written in quotes: YAML reads 012345 as a number and drops the leading zero
    (or, worse, reads it as an octal number), so it would never match the token's GPN."""
    if not isinstance(value, str):
        raise ValueError(
            f"must be a string in quotes, e.g. '012345', not the YAML number {value!r}: "
            "an unquoted number loses its leading zeros"
        )
    return value


Gpn = Annotated[str, BeforeValidator(quoted), Field(min_length=1)]


class ContextVariable(BaseModel):
    """A value the MCP server fills in from the signed-in user's token: "${context.<name>}" in a
    tool's query, body, headers or error messages. Never an argument the agent sets."""

    model_config = NO_UNKNOWN_KEYS

    name: Annotated[str, Field(pattern=r"^[A-Za-z_][A-Za-z0-9_]*$")]
    description: NonEmpty
    # Claims of the user's token for the MCP server; the first one the token carries is the value.
    claims: list[NonEmpty] = Field(min_length=1)


def unique_names(variables: list[ContextVariable]) -> list[ContextVariable]:
    names = [variable.name for variable in variables]
    if duplicates := sorted({name for name in names if names.count(name) > 1}):
        raise ValueError(f"context variable names must be unique: {', '.join(duplicates)}")
    return variables


class CatalogSettings(BaseModel):
    model_config = NO_UNKNOWN_KEYS

    # Lowercase, as urllib reports a URL's host. Empty: any host.
    allowed_hosts: list[Annotated[str, Field(min_length=1), AfterValidator(str.lower)]]
    admin_users: list[Gpn]
    # Lowest first: the order decides which of two labels is the higher one.
    sensitivity_levels: list[Annotated[str, Field(min_length=1, max_length=64)]]
    context: Annotated[list[ContextVariable], AfterValidator(unique_names)]


class UserClaimsSettings(BaseModel):
    model_config = NO_UNKNOWN_KEYS

    gpn: NonEmpty


class M365AgentsSettings(BaseModel):
    model_config = NO_UNKNOWN_KEYS

    # Empty: not set up; GET /api/m365-agents answers 503.
    proxy_url: str
    # Empty: the user's token goes to the proxy unchanged; else exchanged for these (on-behalf-of).
    scopes: list[NonEmpty]
    timeout_seconds: Annotated[float, Field(gt=0)]
    cache_seconds: Annotated[float, Field(ge=0)]


class Settings(BaseSettings):
    """config.yaml, with config.<APP_ENV>.yaml on top."""

    model_config = SettingsConfigDict(
        yaml_file=[ROOT / "config.yaml", ROOT / f"config.{APP_ENV}.yaml"],
        extra="forbid",
    )

    entra: EntraSettings
    database: DatabaseSettings
    catalog: CatalogSettings
    user_claims: UserClaimsSettings
    m365_agents: M365AgentsSettings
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
