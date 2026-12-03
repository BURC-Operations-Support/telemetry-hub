import os
import socket
from pathlib import Path

import pytest

from telemetryhub.config import PostgresConfig
from telemetryhub.infrastructure.postgres import PostgresAdapter
from telemetryhub.postgres_adapter import PostgresAdapter as OriginalPostgresAdapter
from telemetryhub.secrets import PostgresCredentials


def test_unstarted_adapter_retains_only_explicit_inputs(monkeypatch: pytest.MonkeyPatch) -> None:
    config = PostgresConfig(host="database.example", database="telemetry")
    credentials = PostgresCredentials(username="synthetic-user", password="synthetic-password")

    def unexpected(*args: object, **kwargs: object) -> None:
        pytest.fail("Unstarted PostgreSQL adapter accessed the environment, filesystem, or network")

    with monkeypatch.context() as guard:
        guard.setattr(type(os.environ), "__getitem__", unexpected)
        guard.setattr(Path, "open", unexpected)
        guard.setattr(socket, "socket", unexpected)
        guard.setattr(socket, "create_connection", unexpected)
        adapter = PostgresAdapter(config=config, credentials=credentials)

    assert adapter._config is config
    assert adapter._credentials is credentials
    assert "synthetic" not in repr(adapter)


def test_original_adapter_import_preserves_class_identity() -> None:
    assert OriginalPostgresAdapter is PostgresAdapter
