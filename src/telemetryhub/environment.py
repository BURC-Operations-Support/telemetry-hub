"""Resolve deployment identity independently of how an image was built."""

import os
from collections.abc import Mapping
from enum import StrEnum


class Environment(StrEnum):
    LOCAL = "local"
    TEST = "test"
    PRODUCTION = "production"


class DeploymentEnvironmentError(ValueError):
    """The deployment environment is missing or unsupported."""


def resolve_environment(*, environ: Mapping[str, str] | None = None) -> Environment:
    """Read an explicit deployment identity when the process needs one."""
    env = os.environ if environ is None else environ
    value = env.get("TELEMETRY_ENV")
    if value is None:
        raise DeploymentEnvironmentError(
            "Missing TELEMETRY_ENV. Set it to local, test, or production."
        )
    try:
        return Environment(value)
    except ValueError:
        raise DeploymentEnvironmentError(
            "TELEMETRY_ENV must be local, test, or production."
        ) from None
