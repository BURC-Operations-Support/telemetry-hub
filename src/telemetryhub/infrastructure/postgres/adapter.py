"""PostgreSQL client setup and lifecycle implementation workspace."""

from telemetryhub.config import PostgresConfig
from telemetryhub.secrets import PostgresCredentials


class PostgresAdapter:
    """Hold the explicit inputs for an unstarted PostgreSQL client."""

    def __init__(self, *, config: PostgresConfig, credentials: PostgresCredentials) -> None:
        self._config = config
        self._credentials = credentials

    # TODO(PostgreSQL M2): Acquire connections explicitly, verify identity,
    # and release on success and failed startup. Propose the ownership API.
    # Bootstrap will own acquired resources. See docs/work-packages/postgresql.md.
    #
    # TODO(PostgreSQL M3): Propose execution, pooling and transaction mechanics.
    # Support bounded acquisition and atomic semantic units of work. Keep
    # Psycopg and parameterized SQL internal to persistence implementations.
    #
    # TODO(PostgreSQL M4): Exercise rejection, failure, recovery and concurrent
    # acquisition on disposable PostgreSQL. Define secret-safe errors and
    # coordinate future audit and fallback requirements with the architect.
