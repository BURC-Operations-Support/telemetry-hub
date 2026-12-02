from dataclasses import FrozenInstanceError
from pathlib import Path

import pytest

from telemetryhub.config import AppConfig, ConfigError, PostgresConfig, load_config, validate_config


@pytest.fixture
def config_path(tmp_path: Path) -> Path:
    return tmp_path / "config.yaml"


def test_load_config_defaults_and_explicit_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("POSTGRES_HOST", "ambient.example")
    monkeypatch.setenv("POSTGRES_PORT", "invalid")
    config = load_config(environ={"POSTGRES_HOST": "db.example", "POSTGRES_DB": "telemetry"})
    assert config == AppConfig(PostgresConfig("db.example", "telemetry", 5432, 5))
    validate_config(config)
    with pytest.raises(FrozenInstanceError):
        setattr(config.postgres, "host", "other.example")


def test_yaml_precedence_and_environment_overrides(config_path: Path) -> None:
    config_path.write_text(
        "postgres:\n  host: local-db.example\n  database: telemetry\n"
        "  port: 5433\n  connect_timeout: 10\n",
        encoding="utf-8",
    )
    assert load_config(config_path, environ={}).postgres == PostgresConfig(
        "local-db.example", "telemetry", 5433, 10
    )
    assert load_config(
        config_path,
        environ={
            "POSTGRES_HOST": "remote-db.example",
            "POSTGRES_DB": "remote_telemetry",
            "POSTGRES_PORT": "6543",
            "POSTGRES_CONNECT_TIMEOUT": "11",
        },
    ).postgres == PostgresConfig("remote-db.example", "remote_telemetry", 6543, 11)


def test_path_is_explicit(config_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(config_path.parent)
    config_path.write_text("postgres: {host: db.example, database: telemetry}", encoding="utf-8")
    monkeypatch.setenv("POSTGRES_HOST", "ambient.example")
    with pytest.raises(ConfigError, match=r"postgres.host.*POSTGRES_HOST"):
        load_config(environ={})
    with pytest.raises(ConfigError, match="does not exist"):
        load_config("missing.yaml", environ={"POSTGRES_HOST": "db", "POSTGRES_DB": "telemetry"})


@pytest.mark.parametrize(
    ("contents", "message"),
    [
        ("postgres: [database: redaction-sentinel", "Malformed YAML"),
        ("postgres: !!python/object:builtins.object {}", "Malformed YAML"),
        ("postgres: {port: 5432, port: 5433}", "Duplicate YAML key"),
        ("postgres: {1: invalid}", "Expected a string YAML key"),
        ("[]", "mapping at the root"),
        ("", "mapping at the root"),
        ("postgres: null", "postgres must be a mapping"),
        ("other: {}", "Unknown configuration section"),
        ("postgres: {password: redaction-sentinel}", "Unknown postgres field"),
        ("postgres: {host: 123}", r"postgres.host"),
        ("postgres: {database: true}", r"postgres.database"),
        ('postgres: {port: "5432"}', r"postgres.port"),
        ("postgres: {port: 65536}", r"postgres.port"),
        ("postgres: {port: true}", r"postgres.port"),
        ("postgres: {connect_timeout: 0}", r"postgres.connect_timeout"),
        ("postgres: {connect_timeout: 2.5}", r"postgres.connect_timeout"),
    ],
)
def test_reject_invalid_yaml(config_path: Path, contents: str, message: str) -> None:
    config_path.write_text(contents, encoding="utf-8")
    with pytest.raises(ConfigError, match=message) as error:
        load_config(config_path, environ={"POSTGRES_HOST": "safe-host", "POSTGRES_PORT": "5432"})
    assert "redaction-sentinel" not in str(error.value)


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"POSTGRES_PORT": "invalid"}, "POSTGRES_PORT"),
        ({"POSTGRES_PORT": "0"}, r"postgres.port"),
        ({"POSTGRES_CONNECT_TIMEOUT": "+4"}, "POSTGRES_CONNECT_TIMEOUT"),
        ({"POSTGRES_CONNECT_TIMEOUT": "2147483648"}, r"postgres.connect_timeout"),
        ({"POSTGRES_HOST": ""}, r"postgres.host"),
        ({"POSTGRES_DB": " "}, r"postgres.database"),
    ],
)
def test_invalid_environment_overrides(overrides: dict[str, str], message: str) -> None:
    with pytest.raises(ConfigError, match=message):
        load_config(environ={"POSTGRES_HOST": "db", "POSTGRES_DB": "telemetry", **overrides})


def test_required_database_and_direct_validation() -> None:
    with pytest.raises(ConfigError, match=r"postgres.database.*POSTGRES_DB"):
        load_config(environ={"POSTGRES_HOST": "db"})
    with pytest.raises(ConfigError, match=r"postgres.port"):
        validate_config(AppConfig(PostgresConfig("db", "telemetry", port=0)))
