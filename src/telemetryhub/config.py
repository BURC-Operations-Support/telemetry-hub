import os
from collections.abc import Hashable, Mapping
from dataclasses import dataclass
from pathlib import Path

import yaml
from yaml.nodes import MappingNode

DEFAULT_POSTGRES_PORT = 5432
DEFAULT_POSTGRES_CONNECT_TIMEOUT = 5

_POSTGRES_ENV = {
    "host": "POSTGRES_HOST",
    "port": "POSTGRES_PORT",
    "database": "POSTGRES_DB",
    "connect_timeout": "POSTGRES_CONNECT_TIMEOUT",
}


class ConfigError(ValueError):
    """Application configuration could not be loaded or validated."""


@dataclass(frozen=True)
class PostgresConfig:
    host: str
    database: str
    port: int = DEFAULT_POSTGRES_PORT
    connect_timeout: int = DEFAULT_POSTGRES_CONNECT_TIMEOUT


@dataclass(frozen=True)
class AppConfig:
    postgres: PostgresConfig


class _ConfigLoader(yaml.SafeLoader):
    def construct_mapping(self, node: MappingNode, deep: bool = False) -> dict[Hashable, object]:
        keys: set[str] = set()
        for key, _ in node.value:
            # App configuration uses plain string keys and explicit layers.
            # Reject merge keys and duplicates before PyYAML can replace values.
            if key.tag != "tag:yaml.org,2002:str" or not isinstance(key.value, str):
                raise ConfigError(f"Expected a string YAML key at line {key.start_mark.line + 1}.")
            if key.value in keys:
                raise ConfigError(f"Duplicate YAML key at line {key.start_mark.line + 1}.")
            keys.add(key.value)
        return super().construct_mapping(node, deep=deep)


def _read_yaml(path: str | Path) -> Mapping[str, object]:
    try:
        contents = Path(path).read_text(encoding="utf-8")
    except FileNotFoundError:
        raise ConfigError(f"Configuration file does not exist: {path}") from None
    except OSError, UnicodeError:
        raise ConfigError(f"Cannot read configuration file as UTF-8: {path}") from None

    try:
        root: object = yaml.load(contents, Loader=_ConfigLoader)
    except ConfigError:
        raise
    except yaml.MarkedYAMLError as exc:
        mark = exc.problem_mark
        location = f" at line {mark.line + 1}, column {mark.column + 1}" if mark else ""
        raise ConfigError(f"Malformed YAML in {path}{location}.") from None
    except yaml.YAMLError, ValueError, RecursionError:
        raise ConfigError(f"Cannot parse configuration YAML in {path}.") from None

    if not isinstance(root, dict):
        raise ConfigError("Configuration YAML must contain a mapping at the root.")
    if root.keys() - {"postgres"}:
        raise ConfigError("Unknown configuration section. Supported section: postgres.")
    postgres = root.get("postgres", {})
    if not isinstance(postgres, dict):
        raise ConfigError("postgres must be a mapping.")
    if postgres.keys() - _POSTGRES_ENV.keys():
        raise ConfigError(
            "Unknown postgres field. Supported fields: host, port, database, connect_timeout."
        )
    return postgres


def _require_text(value: object, field: str) -> str:
    if not isinstance(value, str) or not value.strip() or "\x00" in value:
        raise ConfigError(f"{field} must be a non-empty string without NUL characters.")
    return value


def _require_integer(value: object, field: str, maximum: int) -> int:
    if type(value) is not int or not 1 <= value <= maximum:
        raise ConfigError(f"{field} must be an integer from 1 to {maximum}.")
    return value


def _env_integer(value: str, field: str) -> int:
    if value.isascii() and value.isdecimal():
        try:
            return int(value)
        except ValueError:
            pass
    raise ConfigError(f"{field} must be an integer written in decimal digits.")


def _validate_fields(fields: Mapping[str, object]) -> None:
    # Validate each explicitly supplied layer before it can be overridden.
    for name in ("host", "database"):
        if name in fields:
            _require_text(fields[name], f"postgres.{name}")
    for name, maximum in (("port", 65535), ("connect_timeout", 2147483647)):
        if name in fields:
            _require_integer(fields[name], f"postgres.{name}", maximum)


def load_config(
    path: str | Path | None = None, *, environ: Mapping[str, str] | None = None
) -> AppConfig:
    """Load validated settings from defaults, explicit YAML, and environment overrides."""
    file_fields = _read_yaml(path) if path is not None else {}
    _validate_fields(file_fields)
    env = os.environ if environ is None else environ
    fields = dict(file_fields)
    for name, variable in _POSTGRES_ENV.items():
        if variable in env:
            fields[name] = (
                _env_integer(env[variable], variable)
                if name in ("port", "connect_timeout")
                else env[variable]
            )

    for name in ("host", "database"):
        if name not in fields:
            raise ConfigError(
                f"Missing postgres.{name}. Set it in YAML or via {_POSTGRES_ENV[name]}."
            )

    return AppConfig(
        postgres=PostgresConfig(
            host=_require_text(fields["host"], "postgres.host"),
            database=_require_text(fields["database"], "postgres.database"),
            port=_require_integer(
                fields.get("port", DEFAULT_POSTGRES_PORT), "postgres.port", 65535
            ),
            connect_timeout=_require_integer(
                fields.get("connect_timeout", DEFAULT_POSTGRES_CONNECT_TIMEOUT),
                "postgres.connect_timeout",
                2147483647,
            ),
        )
    )


def validate_config(config: AppConfig) -> None:
    """Validate a directly constructed application configuration."""
    postgres = config.postgres
    _validate_fields(
        {
            "host": postgres.host,
            "database": postgres.database,
            "port": postgres.port,
            "connect_timeout": postgres.connect_timeout,
        }
    )
