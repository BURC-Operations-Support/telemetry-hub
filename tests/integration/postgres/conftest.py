"""Fixtures for the disposable Compose PostgreSQL project."""

import os
from collections.abc import Iterator

import psycopg
import pytest

from telemetryhub.config import PostgresConfig
from telemetryhub.secrets import PostgresCredentials


@pytest.fixture
def postgres_connection() -> Iterator[psycopg.Connection[tuple[object, ...]]]:
    """Connect directly to the test server using only the synthetic test settings."""
    if os.environ.get("TELEMETRY_POSTGRES_TEST") != "1":
        pytest.fail("Use make test-postgres to supply the disposable PostgreSQL project.")

    config = PostgresConfig(host="postgres", database="telemetry_test")
    credentials = PostgresCredentials(username="telemetry_test", password="disposable_test_only")
    with psycopg.connect(
        host=config.host,
        port=config.port,
        dbname=config.database,
        connect_timeout=config.connect_timeout,
        user=credentials.username,
        password=credentials.password,
    ) as connection:
        yield connection
