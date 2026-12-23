"""Specific unfinished-capability allowance for Group A.

Strict XFAIL exposes missing implementation while unexpected successes and
unrelated failures still fail verification. Use --runxfail for qualification.
"""

import pytest


class PendingBlobStorage(NotImplementedError):
    """Raised only by the intentionally unfinished test fixture."""


pending_backend = pytest.mark.xfail(
    strict=True,
    raises=PendingBlobStorage,
    reason="Blob storage Group A: concrete backend is awaiting contributor implementation",
)
