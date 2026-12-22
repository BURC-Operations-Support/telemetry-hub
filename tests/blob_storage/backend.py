"""Contributor-owned test composition point for Group A.

Keep the backend selection here so the architect-owned acceptance bodies can
qualify each concrete implementation through the same public contract.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from uuid import UUID

from telemetryhub.blob_storage import BinaryInput, BinaryOutput, BlobMetadata, BlobStorageService
from telemetryhub.operational_logging import OperationalLogger

from .pending import PendingBlobStorage


class _UnimplementedStorage:
    """Collection-only fixture that exposes absent functionality at invocation.

    Its specific exception enables strict expected failures without hiding
    unrelated test, setup or implementation errors.
    """

    def store(self, source: BinaryInput, *, idempotency_key: str) -> BlobMetadata:
        raise PendingBlobStorage("Group A: store is awaiting concrete implementation")

    def retrieve(self, blob_id: UUID, destination: BinaryOutput) -> None:
        raise PendingBlobStorage("Group A: retrieve is awaiting concrete implementation")

    def inspect(self, blob_id: UUID) -> BlobMetadata:
        raise PendingBlobStorage("Group A: inspect is awaiting concrete implementation")


@contextmanager
def create_backend(work_dir: Path, logger: OperationalLogger) -> Iterator[BlobStorageService]:
    """Compose an isolated real backend when one is available.

    The unique work directory is an isolation input. Borrow the injected
    logger, acquire resources inside this context, and release owned resources
    on teardown. See docs/work-packages/blob-storage-contributor.md.
    """
    yield _UnimplementedStorage()
