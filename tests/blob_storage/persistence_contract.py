"""Test-only lifecycle adapter boundary for Group B qualification.

No deployment configuration or storage engine fields enter the consumer contract.
"""

from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Protocol

from telemetryhub.blob_storage import BlobStorageService
from telemetryhub.operational_logging import OperationalLogger


@dataclass(frozen=True)
class StorageTarget:
    """Explicit test resource locator and logical namespace, not a public storage API."""

    resource: str
    namespace: str


@dataclass(frozen=True)
class StorageBinding:
    """Expected identity and namespace retained independently of the selected resource."""

    target: StorageTarget
    expected_identity: str
    expected_namespace: str


@dataclass(frozen=True)
class ProvisionedStorage:
    service: BlobStorageService
    identity: str


class StartupRejected(Exception):
    """Adapter normalization of an explicit, genuine startup/provisioning rejection."""


class CrashKind(StrEnum):
    WORKER_PROCESS = "worker_process"
    EXTERNAL_STORAGE_SERVICE = "external_storage_service"


@dataclass(frozen=True)
class CrashBoundary:
    kind: CrashKind
    description: str


class PersistenceAdapter(Protocol):
    """Contributor-owned composition of genuine backend startup and test resources."""

    def resource(self, work_dir: Path) -> AbstractContextManager[str]:
        """Supply an isolated resource locator. Cleanup belongs to this context."""
        ...

    def provision(
        self, target: StorageTarget, logger: OperationalLogger
    ) -> AbstractContextManager[ProvisionedStorage]:
        """Intentionally provision; expose the independently retained identity."""
        ...

    def reopen(
        self, binding: StorageBinding, logger: OperationalLogger
    ) -> AbstractContextManager[BlobStorageService]:
        """Ordinary startup using the expected identity and namespace, without provisioning."""
        ...

    def graceful_stop(self, binding: StorageBinding) -> None:
        """Complete normal shutdown of the persistence boundary, retaining storage.

        For an in-process backend already shut down by context exit, no action
        remains. External storage must actually stop gracefully, not just disconnect.
        """
        ...

    def is_provisioned(self, target: StorageTarget) -> bool:
        """Observe namespace existence without opening or modifying it."""
        ...

    def unavailable(self, target: StorageTarget) -> AbstractContextManager[None]:
        """Make the intended resource genuinely unavailable, then restore access."""
        ...

    def crash_boundary(self, binding: StorageBinding) -> CrashBoundary:
        """Describe the actual persistence process to terminate before writing begins."""
        ...

    def crash_external_storage(self, binding: StorageBinding) -> None:
        """Abruptly terminate the relevant external persistence service, without cleanup."""
        ...


type ResourceFactory = Callable[[], AbstractContextManager[str]]
