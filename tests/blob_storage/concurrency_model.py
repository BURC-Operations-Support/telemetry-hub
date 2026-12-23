"""Independent operation-history model for the accepted sequential blob contract."""

import hashlib
import time
from dataclasses import dataclass
from enum import StrEnum
from typing import Literal
from uuid import UUID

from telemetryhub.blob_storage import BlobMetadata


@dataclass(frozen=True)
class Operation:
    identity: str
    caller: str
    namespace: str
    kind: Literal["store", "retrieve", "inspect"]
    key: str | None = None
    data: bytes | None = None
    blob_id: UUID | None = None
    probe: bool = False


@dataclass(frozen=True)
class Outcome:
    receipt: BlobMetadata | None = None
    data: bytes | None = None
    error: Literal["conflict", "missing"] | None = None


@dataclass(frozen=True)
class Observation:
    operation: Operation
    outcome: Outcome
    invoked: int
    completed: int
    clock_domain: str
    dispatched: int
    received: int


@dataclass(frozen=True)
class Object:
    namespace: str
    key: str
    data: bytes
    receipt: BlobMetadata


class Verdict(StrEnum):
    VALID = "valid"
    INVALID = "invalid"
    INCONCLUSIVE = "inconclusive"


@dataclass(frozen=True)
class CheckResult:
    verdict: Verdict
    ordering: tuple[str, ...] = ()
    explored: int = 0


def metadata(blob_id: UUID, data: bytes) -> BlobMetadata:
    return BlobMetadata(blob_id, len(data), hashlib.sha256(data).hexdigest())


def step(state: tuple[Object, ...], op: Operation, outcome: Outcome) -> tuple[Object, ...] | None:
    """Advance the model iff the observed operation is legal at this point."""
    if outcome.receipt is not None and type(outcome.receipt.size_bytes) is not int:
        return None
    if op.kind == "store":
        assert op.key is not None and op.data is not None
        existing = next(
            (item for item in state if (item.namespace, item.key) == (op.namespace, op.key)), None
        )
        if existing is not None:
            expected = (
                Outcome(receipt=existing.receipt)
                if existing.data == op.data
                else Outcome(error="conflict")
            )
            return state if outcome == expected else None
        receipt = outcome.receipt
        if receipt is None or not isinstance(receipt.blob_id, UUID):
            return None
        if type(receipt.size_bytes) is not int or outcome != Outcome(
            receipt=metadata(receipt.blob_id, op.data)
        ):
            return None
        # Group A/B require distinct logical identities, including independent namespaces.
        if any(item.receipt.blob_id == receipt.blob_id for item in state):
            return None
        return (*state, Object(op.namespace, op.key, op.data, receipt))
    assert op.blob_id is not None
    existing = next(
        (
            item
            for item in state
            if item.namespace == op.namespace and item.receipt.blob_id == op.blob_id
        ),
        None,
    )
    if existing is None:
        expected = Outcome(error="missing")
    elif op.kind == "retrieve":
        expected = Outcome(data=existing.data)
    else:
        expected = Outcome(receipt=existing.receipt)
    if outcome.receipt is not None and type(outcome.receipt.size_bytes) is not int:
        return None
    return state if outcome == expected else None


def precedes(first: Observation, second: Observation) -> bool:
    # Controller observations establish causal real-time constraints even when
    # remote monotonic clocks are unrelated. Compare worker times only in a
    # common clock domain.
    return first.received < second.dispatched or (
        first.clock_domain == second.clock_domain and first.completed < second.invoked
    )


def check_history(
    history: list[Observation], *, max_states: int = 50_000, timeout: float = 2.0
) -> CheckResult:
    """Search legal sequential orders respecting observed real-time precedence.

    No successful verdict is produced on budget exhaustion.
    """
    if len(history) > 18:
        return CheckResult(Verdict.INCONCLUSIVE)
    assert len({item.operation.identity for item in history}) == len(history)
    assert all(
        item.invoked <= item.completed and item.dispatched < item.received for item in history
    )
    predecessors = [
        sum(1 << j for j, other in enumerate(history) if i != j and precedes(other, item))
        for i, item in enumerate(history)
    ]
    full = (1 << len(history)) - 1
    dead: set[tuple[int, tuple[Object, ...]]] = set()
    deadline = time.monotonic() + timeout
    explored = 0
    exhausted = False

    def visit(
        mask: int, state: tuple[Object, ...], order: tuple[str, ...]
    ) -> tuple[str, ...] | None:
        nonlocal explored, exhausted
        if explored >= max_states or time.monotonic() >= deadline:
            exhausted = True
            return None
        explored += 1
        if mask == full:
            return order
        # Canonical state order avoids revisiting equivalent independent writes.
        canonical = tuple(sorted(state, key=lambda item: (item.namespace, item.key)))
        marker = (mask, canonical)
        if marker in dead:
            return None
        for index, observation in enumerate(history):
            bit = 1 << index
            if mask & bit or predecessors[index] & ~mask:
                continue
            revised = step(state, observation.operation, observation.outcome)
            if revised is not None:
                result = visit(mask | bit, revised, (*order, observation.operation.identity))
                if result is not None or exhausted:
                    return result
        dead.add(marker)
        return None

    ordering = visit(0, (), ())
    if ordering is not None:
        return CheckResult(Verdict.VALID, ordering, explored)
    return CheckResult(Verdict.INCONCLUSIVE if exhausted else Verdict.INVALID, explored=explored)


def committed_objects(history: list[Observation]) -> list[Object]:
    """Independent oracle from original inputs and each observed successful receipt.

    Reject conflicting success, duplicate IDs and inconsistent metadata even
    for larger batches that do not use the bounded search.
    """
    state: tuple[Object, ...] = ()
    for item in history:
        if item.operation.kind == "store" and item.outcome.error is None:
            revised = step(state, item.operation, item.outcome)
            assert revised is not None, f"Illegal acknowledged association: {item}"
            state = revised
    return list(state)
