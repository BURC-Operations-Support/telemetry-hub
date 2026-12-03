"""Exercise the disposable server and Psycopg independently of the adapter."""

import psycopg
import pytest

pytestmark = pytest.mark.postgres_integration


def test_disposable_postgres_identity(postgres_connection: psycopg.Connection) -> None:
    with postgres_connection.cursor() as cursor:
        cursor.execute("SELECT current_user, current_database(), %s::text", ("disposable-probe",))
        assert cursor.fetchone() == ("telemetry_test", "telemetry_test", "disposable-probe")
