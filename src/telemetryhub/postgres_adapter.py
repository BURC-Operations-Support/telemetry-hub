"""Implementation site for the future PostgreSQL persistence adapter."""

from telemetryhub.config import PostgresConfig
from telemetryhub.secrets import PostgresCredentials


class PostgresAdapter:
    def __init__(self, *, config: PostgresConfig, credentials: PostgresCredentials) -> None:
        # TODO(PostgreSQL persistence): Implement the architect-approved contract
        # and resource ownership rules in docs/architecture.md.
        raise NotImplementedError("PostgreSQL persistence is not implemented.")
