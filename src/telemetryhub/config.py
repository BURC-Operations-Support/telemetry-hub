import os
from collections.abc import Hashable, Mapping
from dataclasses import dataclass
from math import isfinite
from pathlib import Path
from uuid import UUID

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
class DiagnosticJournalConfig:
    """Explicit non-secret, host-local journal location, limits and expected identity."""

    path: Path
    max_records: int
    max_payload_bytes: int
    max_batch_records: int
    expected_identity: UUID | None = None


@dataclass(frozen=True)
class DiagnosticRetryConfig:
    """Explicit retry delays and additive jitter bounds in seconds."""

    initial: float
    maximum: float
    jitter: float

    def __post_init__(self) -> None:
        initial = _delivery_seconds(self.initial, "retry.initial", positive=True)
        maximum = _delivery_seconds(self.maximum, "retry.maximum", positive=True)
        _delivery_seconds(self.jitter, "retry.jitter")
        if initial > maximum:
            raise ConfigError("Diagnostic retry initial delay must not exceed maximum.")


@dataclass(frozen=True)
class DiagnosticDeliveryConfig:
    """Non-secret opt-in scheduler policy. Only the provisional weight has a default."""

    journal_retry: DiagnosticRetryConfig
    destination_retry: DiagnosticRetryConfig
    dispatch_interval: float
    attempt_timeout: float
    important_weight: int = 4

    def __post_init__(self) -> None:
        if type(self.important_weight) is not int or self.important_weight < 1:
            raise ConfigError("diagnostic_delivery.important_weight must be a positive integer.")
        _delivery_seconds(self.dispatch_interval, "dispatch_interval")
        _delivery_seconds(self.attempt_timeout, "attempt_timeout", positive=True)
        if not all(
            type(retry) is DiagnosticRetryConfig
            for retry in (self.journal_retry, self.destination_retry)
        ):
            raise ConfigError("Diagnostic delivery requires explicit retry configurations.")


@dataclass(frozen=True)
class AppConfig:
    postgres: PostgresConfig
    diagnostic_journal: DiagnosticJournalConfig | None = None
    diagnostic_delivery: DiagnosticDeliveryConfig | None = None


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
    if root.keys() - {"postgres", "diagnostic_journal", "diagnostic_delivery"}:
        raise ConfigError(
            "Unknown configuration section. Supported sections: postgres, diagnostic_journal, diagnostic_delivery."
        )
    postgres = root.get("postgres", {})
    if not isinstance(postgres, dict):
        raise ConfigError("postgres must be a mapping.")
    if postgres.keys() - _POSTGRES_ENV.keys():
        raise ConfigError(
            "Unknown postgres field. Supported fields: host, port, database, connect_timeout."
        )
    return root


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
    root = _read_yaml(path) if path is not None else {}
    file_fields = root.get("postgres", {})
    assert isinstance(file_fields, Mapping)  # _read_yaml verifies section shape
    journal = _journal_config(root["diagnostic_journal"]) if "diagnostic_journal" in root else None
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
        ),
        diagnostic_journal=journal,
        diagnostic_delivery=(
            _delivery_config(root["diagnostic_delivery"]) if "diagnostic_delivery" in root else None
        ),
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
    if config.diagnostic_journal is not None:
        validate_diagnostic_journal_config(config.diagnostic_journal)


def _journal_config(section: object) -> DiagnosticJournalConfig:
    required = {"path", "max_records", "max_payload_bytes", "max_batch_records"}
    if (
        not isinstance(section, dict)
        or not required <= section.keys()
        or section.keys() - (required | {"expected_identity"})
    ):
        raise ConfigError("Invalid diagnostic_journal fields.")
    identity = None
    if "expected_identity" in section:
        value = _require_text(section["expected_identity"], "diagnostic_journal.expected_identity")
        try:
            identity = UUID(value)
        except ValueError:
            raise ConfigError("diagnostic_journal.expected_identity must be a UUIDv4.") from None
    config = DiagnosticJournalConfig(
        path=Path(_require_text(section["path"], "diagnostic_journal.path")),
        max_records=section["max_records"],
        max_payload_bytes=section["max_payload_bytes"],
        max_batch_records=section["max_batch_records"],
        expected_identity=identity,
    )
    validate_diagnostic_journal_config(config)
    return config


def validate_diagnostic_journal_config(config: DiagnosticJournalConfig) -> None:
    """Validate explicit settings without touching the filesystem."""
    for name, value in (
        ("max_records", config.max_records),
        ("max_payload_bytes", config.max_payload_bytes),
        ("max_batch_records", config.max_batch_records),
    ):
        _require_integer(value, f"diagnostic_journal.{name}", 2**63 - 1)
    if (
        not isinstance(config.path, Path)
        or not config.path.is_absolute()
        or "\x00" in str(config.path)
    ):
        raise ConfigError("diagnostic_journal.path must be an absolute local path.")
    if config.expected_identity is not None and (
        type(config.expected_identity) is not UUID or config.expected_identity.version != 4
    ):
        raise ConfigError("diagnostic_journal.expected_identity must be a UUIDv4.")


def _delivery_seconds(value: object, field: str, *, positive: bool = False) -> float:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            if isfinite(value) and (value > 0 if positive else value >= 0):
                return float(value)
        except OverflowError:
            pass
    raise ConfigError(
        f"diagnostic_delivery.{field} requires finite {'positive' if positive else 'nonnegative'} seconds."
    )


def _retry_config(section: object) -> DiagnosticRetryConfig:
    if not isinstance(section, dict) or section.keys() != {"initial", "maximum", "jitter"}:
        raise ConfigError("Diagnostic retry requires initial, maximum and jitter fields.")
    return DiagnosticRetryConfig(section["initial"], section["maximum"], section["jitter"])


def _delivery_config(section: object) -> DiagnosticDeliveryConfig:
    required = {"journal_retry", "destination_retry", "dispatch_interval", "attempt_timeout"}
    if (
        not isinstance(section, dict)
        or not required <= section.keys()
        or section.keys() - (required | {"important_weight"})
    ):
        raise ConfigError("Invalid diagnostic_delivery fields.")
    return DiagnosticDeliveryConfig(
        journal_retry=_retry_config(section["journal_retry"]),
        destination_retry=_retry_config(section["destination_retry"]),
        dispatch_interval=section["dispatch_interval"],
        attempt_timeout=section["attempt_timeout"],
        important_weight=section.get("important_weight", 4),
    )
