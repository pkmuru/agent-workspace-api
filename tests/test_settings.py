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
catalog:
  allowed_hosts: [Orders.Example.com]
  admin_users: ['012345', "7"]
  sensitivity_levels: [Internal, Confidential]
  context:
    - {name: user_gpn, description: The user's GPN, claims: [user_gpn]}
user_claims:
  gpn: user_gpn
m365_agents:
  proxy_url: ""
  scopes: []
  timeout_seconds: 60
  cache_seconds: 300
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
    assert read.catalog.allowed_hosts == ["orders.example.com"]  # lowercase, as a URL's host
    assert read.catalog.admin_users == ["012345", "7"]
    assert read.catalog.sensitivity_levels == ["Internal", "Confidential"]  # lowest first
    assert [(c.name, c.claims) for c in read.catalog.context] == [("user_gpn", ["user_gpn"])]


def test_a_context_variable_has_a_unique_name_and_a_claim(tmp_path):
    twice = (
        "catalog:\n  context:\n"
        "    - {name: gpn, description: a, claims: [x]}\n"
        "    - {name: gpn, description: b, claims: [y]}\n"
    )
    with pytest.raises(ValidationError, match="context variable names must be unique: gpn"):
        read_settings(tmp_path, prod=twice)
    no_claim = "catalog:\n  context:\n    - {name: gpn, description: a, claims: []}\n"
    with pytest.raises(ValidationError, match=r"catalog\.context\.0\.claims"):
        read_settings(tmp_path, prod=no_claim)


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
        ("catalog:\n  allowed_hosts: ['']\n", "catalog.allowed_hosts.0"),
        ("catalog:\n  admin_users: ['']\n", "catalog.admin_users.0"),
        ("catalog:\n  sensitivity_levels: ['']\n", "catalog.sensitivity_levels.0"),
        ("user_claims:\n  gpn: ''\n", "user_claims.gpn"),
    ],
)
def test_wrong_settings_stop_the_start(tmp_path, prod, error):
    with pytest.raises(ValidationError, match=error):
        read_settings(tmp_path, prod=prod)


@pytest.mark.parametrize("unquoted", ["12345678", "012323"])
def test_a_gpn_written_as_a_number_stops_the_start(tmp_path, unquoted):
    """Unquoted, YAML reads 12345678 as a number and 012323 as the octal number 5331."""
    with pytest.raises(ValidationError, match=r"catalog\.admin_users\.0") as error:
        read_settings(tmp_path, prod=f"catalog:\n  admin_users: [{unquoted}, '012323']\n")
    assert "must be a string in quotes, e.g. '012345'" in str(error.value)
    assert "an unquoted number loses its leading zeros" in str(error.value)


def test_the_database_url_uses_psycopg_and_hides_the_password():
    assert DATABASE_URL.drivername == "postgresql+psycopg"
    assert "nothing" not in str(DATABASE_URL)  # the tests' password (conftest.py)


def test_the_database_url_puts_only_the_app_schema_on_the_search_path():
    assert DATABASE_URL.query["options"] == "-csearch_path=staat"  # config.yaml
