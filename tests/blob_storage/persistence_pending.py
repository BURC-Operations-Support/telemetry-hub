"""Narrow expected-failure allowance for unfinished Group B fixture operations."""

import pytest


class PendingPersistence(NotImplementedError):
    """Only the unfinished test composition raises this exception."""


pending_persistence = pytest.mark.xfail(
    strict=True,
    raises=PendingPersistence,
    reason="Blob storage Group B: persistent backend is awaiting contributor implementation",
)
