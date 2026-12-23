"""Contributor-owned test composition point for Group A.

Keep the backend selection here so the architect-owned acceptance bodies can
qualify each concrete implementation through the same public contract.
"""

from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager
from pathlib import Path
from uuid import UUID

from telemetryhub.blob_storage import BinaryInput, BinaryOutput, BlobMetadata, BlobStorageService
from telemetryhub.operational_logging import OperationalLogger

from .pending import PendingBlobStorage
from .persistence_contract import (
    CrashBoundary,
    PersistenceAdapter,
    ProvisionedStorage,
    StorageBinding,
    StorageTarget,
)
from .persistence_pending import PendingPersistence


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


# Group B composition uses the same concrete backend as Group A once supplied.
# The locator is test configuration, not a mandated filesystem layout.


class _UnimplementedPersistence:
    """Collection-only adapter; no persistent storage behavior is simulated."""

    @contextmanager
    def resource(self, work_dir: Path) -> Iterator[str]:
        yield str(work_dir)

    def provision(
        self, target: StorageTarget, logger: OperationalLogger
    ) -> AbstractContextManager[ProvisionedStorage]:
        raise PendingPersistence("Group B: explicit provisioning is unimplemented")

    def reopen(
        self, binding: StorageBinding, logger: OperationalLogger
    ) -> AbstractContextManager[BlobStorageService]:
        raise PendingPersistence("Group B: reopening is unimplemented")

    def graceful_stop(self, binding: StorageBinding) -> None:
        raise PendingPersistence("Group B: graceful persistence shutdown is unimplemented")

    def is_provisioned(self, target: StorageTarget) -> bool:
        raise PendingPersistence("Group B: namespace observation is unimplemented")

    def unavailable(self, target: StorageTarget) -> AbstractContextManager[None]:
        raise PendingPersistence("Group B: resource unavailability is unimplemented")

    def crash_boundary(self, binding: StorageBinding) -> CrashBoundary:
        raise PendingPersistence("Group B: persistence process selection is unimplemented")

    def crash_external_storage(self, binding: StorageBinding) -> None:
        raise PendingPersistence("Group B: external crash mechanism is unimplemented")


def create_persistence_adapter() -> PersistenceAdapter:
    """Compose the real persistent backend here when it is available."""
    return _UnimplementedPersistence()
