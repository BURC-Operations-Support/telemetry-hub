"""Group C uses the same specific unfinished persistence fixture as Group B."""

import pytest

from .persistence_pending import PendingPersistence

pending_concurrency = pytest.mark.xfail(
    strict=True,
    raises=PendingPersistence,
    reason="Blob storage Group C: persistent backend is awaiting contributor implementation",
)
