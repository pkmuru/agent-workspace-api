"""Configuration: the YAML files, the password, and the errors for wrong values.

Each test writes its own config.yaml, config.prod.yaml or .env into a temporary folder.
"""

from pathlib import Path

import pytest
from pydantic import ValidationError
from pydantic_settings import SettingsConfigDict

from app.core.config import Credentials, Settings
from app.core.db import DATABASE_URL

BASE_YAML = """
entra:
  tenant_id: tenant
  client_id: client
  api_audience: ["api://one", "two"]
  required_scope: access_as_user
database:
  host: localhost
  port: 5432
  name: app
  user: app
  ssl_mode: prefer
  schema_name: staat
cors_origins:
  - http://localhost:5173
"""


def read_settings(folder: Path, prod: str = "") -> Settings:
    (folder / "config.yaml").write_text(BASE_YAML)
    (folder / "config.prod.yaml").write_text(prod)

    class FromFolder(Settings):
        model_config = SettingsConfigDict(yaml_file=[folder / "config.yaml", folder / "config.prod.yaml"])

    return FromFolder()


def read_credentials(folder: Path, dotenv: str) -> Credentials:
    (folder / ".env").write_text(dotenv)

    class FromFolder(Credentials):
        model_config = SettingsConfigDict(env_file=folder / ".env")

    return FromFolder()


def test_prod_changes_single_keys(tmp_path):
    read = read_settings(tmp_path, prod="database:\n  host: db.example\n  ssl_mode: require\n")
    assert read.database.host == "db.example"
    assert read.database.ssl_mode == "require"
    # The rest of the section stays as in config.yaml.
    assert (read.database.name, read.database.user, read.database.port) == ("app", "app", 5432)
    assert read.entra.api_audience == ["api://one", "two"]


def test_settings_come_only_from_the_yaml_files(tmp_path, monkeypatch):
    monkeypatch.setenv("CORS_ORIGINS", "left over from an old setup")
    monkeypatch.setenv("DATABASE", '{"host": "elsewhere"}')
    read = read_settings(tmp_path)
    assert read.cors_origins == ["http://localhost:5173"]
    assert read.database.host == "localhost"


def test_the_password_comes_from_dotenv_and_is_never_shown(tmp_path, monkeypatch):
    monkeypatch.delenv("DATABASE_PASSWORD")  # set by conftest.py
    read = read_credentials(tmp_path, "DATABASE_PASSWORD=pa55-w0rd\nSOMETHING_ELSE=1\n")
    assert read.database_password.get_secret_value() == "pa55-w0rd"
    assert "pa55-w0rd" not in repr(read)


def test_the_password_from_the_environment_wins_over_dotenv(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_PASSWORD", "from-azure")
    read = read_credentials(tmp_path, "DATABASE_PASSWORD=from-dotenv\n")
    assert read.database_password.get_secret_value() == "from-azure"


def test_the_password_is_required(tmp_path, monkeypatch):
    monkeypatch.delenv("DATABASE_PASSWORD")
    with pytest.raises(ValidationError, match="database_password"):
        read_credentials(tmp_path, "")


@pytest.mark.parametrize(
    ("prod", "error"),
    [
        ("entra:\n  tenant_id: ''\n", "entra.tenant_id"),
        ("entra:\n  api_audience: []\n", "entra.api_audience"),
        ("entra:\n  required_scope: ''\n", "entra.required_scope"),
        ("cors_origins: ['']\n", "cors_origins.0"),
        ("database:\n  ssl_mode: required\n", "database.ssl_mode"),  # not a valid value
        ("database:\n  ssl_mod: require\n", "database.ssl_mod"),  # misspelt key
        ("database:\n  schema_name: ''\n", "database.schema_name"),
        ("database:\n  schema_name: 'staat,public'\n", "database.schema_name"),  # one schema
        ("database:\n  schema_name: Staat\n", "database.schema_name"),  # would need quoting
        ("databse:\n  host: x\n", "databse"),  # misspelt section
    ],
)
def test_wrong_settings_stop_the_start(tmp_path, prod, error):
    with pytest.raises(ValidationError, match=error):
        read_settings(tmp_path, prod=prod)


def test_the_database_url_uses_psycopg_and_hides_the_password():
    assert DATABASE_URL.drivername == "postgresql+psycopg"
    assert "nothing" not in str(DATABASE_URL)  # the tests' password (conftest.py)


def test_the_database_url_puts_only_the_app_schema_on_the_search_path():
    assert DATABASE_URL.query["options"] == "-csearch_path=staat"  # config.yaml
