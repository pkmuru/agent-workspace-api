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


class CatalogSettings(BaseModel):
    model_config = NO_UNKNOWN_KEYS

    # Lowercase, as urllib reports a URL's host. Empty: any host.
    allowed_hosts: list[Annotated[str, Field(min_length=1), AfterValidator(str.lower)]]
    admin_users: list[Gpn]
    # Lowest first: the order decides which of two labels is the higher one.
    sensitivity_levels: list[Annotated[str, Field(min_length=1, max_length=64)]]


class UserClaimsSettings(BaseModel):
    model_config = NO_UNKNOWN_KEYS

    gpn: NonEmpty


class FilesSettings(BaseModel):
    """Files made for a user (/api/files). Every key has a default, so the section may be left out."""

    model_config = NO_UNKNOWN_KEYS

    retention_days: int = Field(default=30, ge=1, le=365)
    # Azure's rule for a container name: 3 to 63 lowercase letters, digits and single hyphens,
    # starting and ending with a letter or digit.
    container: str = Field(
        default="generated-files", min_length=3, max_length=63, pattern=r"^[a-z0-9]+(-[a-z0-9]+)*$"
    )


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
    files: FilesSettings = FilesSettings()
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


def blank_is_none(value: Any) -> Any:
    """An empty environment variable is one that is not set."""
    return None if isinstance(value, str) and not value.strip() else value


class Credentials(BaseSettings):
    """Environment variables (locally: .env; in Azure: app settings). Never in a YAML file."""

    model_config = SettingsConfigDict(env_file=ROOT / ".env", extra="ignore")

    # SecretStr keeps a value out of logs and error messages.
    database_password: SecretStr
    # Only needed to call other APIs for the user (on-behalf-of); see app/core/security.py.
    entra_client_secret: SecretStr | None = None
    # The storage account that keeps the files made for users (app/core/storage.py). Without it
    # (or empty), the file routes answer 503 and everything else works.
    azure_storage_connection_string: Annotated[SecretStr | None, BeforeValidator(blank_is_none)] = None


# A missing, empty or misspelt value stops the start, with a message that names it.
settings = Settings()
credentials = Credentials()
