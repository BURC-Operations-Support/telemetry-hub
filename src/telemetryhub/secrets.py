import os
from collections.abc import Mapping
from dataclasses import dataclass, field


class SecretsError(ValueError):
    """Required runtime credentials are missing or invalid."""


@dataclass(frozen=True)
class PostgresCredentials:
    username: str = field(repr=False)
    password: str = field(repr=False)


@dataclass(frozen=True)
class AppSecrets:
    postgres: PostgresCredentials


def _require_credential(value: object, variable: str) -> str:
    if value is None:
        raise SecretsError(f"Missing required credential {variable}.")
    if not isinstance(value, str) or not value.strip() or "\x00" in value:
        raise SecretsError(f"{variable} must be a non-empty string without NUL characters.")
    return value


def load_secrets(*, environ: Mapping[str, str] | None = None) -> AppSecrets:
    """Read PostgreSQL credentials from the supplied runtime environment."""
    env = os.environ if environ is None else environ
    return AppSecrets(
        postgres=PostgresCredentials(
            username=_require_credential(env.get("POSTGRES_USER"), "POSTGRES_USER"),
            password=_require_credential(env.get("POSTGRES_PASSWORD"), "POSTGRES_PASSWORD"),
        )
    )


def validate_secrets(secrets: AppSecrets) -> None:
    """Validate directly constructed credentials without displaying their values."""
    _require_credential(secrets.postgres.username, "POSTGRES_USER")
    _require_credential(secrets.postgres.password, "POSTGRES_PASSWORD")
