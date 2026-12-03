import subprocess
import sys

import pytest

from telemetryhub.environment import DeploymentEnvironmentError, Environment, resolve_environment


def test_python_code_executes():
    assert True


def test_environment_is_independent_of_image_profile(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TELEMETRY_ENV", "production")
    assert (
        resolve_environment(
            environ={"TELEMETRY_ENV": "test", "TELEMETRY_BUILD_PROFILE": "production"}
        )
        is Environment.TEST
    )
    assert resolve_environment(environ={"TELEMETRY_ENV": "local"}) is Environment.LOCAL
    assert resolve_environment() is Environment.PRODUCTION


@pytest.mark.parametrize("env", [{}, {"TELEMETRY_ENV": "development"}])
def test_environment_requires_an_explicit_supported_value(env: dict[str, str]) -> None:
    with pytest.raises(DeploymentEnvironmentError, match="TELEMETRY_ENV"):
        resolve_environment(environ=env)


def test_runtime_modules_import_without_application_io() -> None:
    subprocess.run(
        [
            sys.executable,
            "-c",
            """
import argparse
import builtins
import io
import os
import pathlib
import socket
import yaml

def forbidden(*args, **kwargs):
    raise AssertionError("Unexpected I/O or environment access during import")

builtins.open = io.open = os.open = pathlib.Path.open = forbidden
socket.socket = socket.create_connection = forbidden
type(os.environ).__getitem__ = forbidden

import telemetryhub.__main__
import telemetryhub.config
import telemetryhub.environment
import telemetryhub.infrastructure.blob_storage
import telemetryhub.postgres_adapter
import telemetryhub.secrets
import telemetryhub.telemetry_api
""",
        ],
        check=True,
    )
