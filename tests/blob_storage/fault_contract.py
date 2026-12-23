"""Contributor-owned fault mechanisms for disposable Group D storage only.

No public service method is added. Faults must alter the real persistence or
connectivity mechanism, and must never manufacture a public operation outcome.
"""

from contextlib import AbstractContextManager
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol
from uuid import UUID

from .persistence_contract import StorageBinding


class Corruption(StrEnum):
    TRUNCATE = "truncate"
    MODIFY = "modify"
    MISSING_PAYLOAD = "missing_payload"
    LENGTH = "length"
    DIGEST = "digest"
    IDENTITY = "identity"
    ASSOCIATION = "association"


class PendingFaultInjection(NotImplementedError):
    """A named fixture capability is awaiting contributor implementation."""


@dataclass(frozen=True)
class FaultEvidence:
    """Independent backend-side observation of the real injected change.

    Use non-secret descriptions or fingerprints; never include payloads or
    credential-bearing configuration. The controller retains these facts.
    """

    namespace: str
    blob_id: UUID | None
    boundary: str
    before: str
    after: str


class ConnectionInterruption(Protocol):
    evidence: FaultEvidence

    def wait_until_affected(self) -> None:
        """Boundedly observe that the active operation encountered the fault.

        Use actual transport/storage observations, not a required completion
        from the blocked caller. A durable local completion is also evidence
        if the affected boundary is documented. Return before restoration.
        """
        ...


class FaultAdapter(Protocol):
    def corrupt(
        self, binding: StorageBinding, blob_id: UUID, fault: Corruption
    ) -> AbstractContextManager[FaultEvidence]:
        """Introduce genuine targeted corruption before yielding.

        Leave the authoritative facts unchanged for payload faults. For
        metadata faults mutate the specified fact only. Namespace ownership
        and original evidence remain independent. Keep the corruption active
        during public observations; cleanup must be bounded and disposable.
        Yield independently observed before/after evidence of genuine mutation.
        """
        ...

    def disconnect(self, binding: StorageBinding) -> AbstractContextManager[ConnectionInterruption]:
        """Interrupt genuine client access during an active operation.

        Restore the same configured resource on exit. This does not authorize
        terminating shared infrastructure or returning synthetic API errors.
        """
        ...
