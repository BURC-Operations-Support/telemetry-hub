"""Contributor composition point for the real Group D fault adapter."""

from contextlib import AbstractContextManager
from uuid import UUID

from .fault_contract import (
    ConnectionInterruption,
    Corruption,
    FaultAdapter,
    FaultEvidence,
    PendingFaultInjection,
)
from .persistence_contract import StorageBinding


class _UnimplementedFaults:
    def corrupt(
        self, binding: StorageBinding, blob_id: UUID, fault: Corruption
    ) -> AbstractContextManager[FaultEvidence]:
        raise PendingFaultInjection(f"Group D: genuine {fault.value} injection is unimplemented")

    def disconnect(self, binding: StorageBinding) -> AbstractContextManager[ConnectionInterruption]:
        raise PendingFaultInjection("Group D: genuine connection interruption is unimplemented")


def create_fault_adapter() -> FaultAdapter:
    return _UnimplementedFaults()
