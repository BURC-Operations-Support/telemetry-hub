"""Independent finite recovery oracle for sequentially resolved uncertain requests.

A key may admit several possible original input values until an observed
receipt/conflict resolves it. Known incomplete inputs are never candidates.
The existing Group C sequential step validates actual receipt associations.
"""

from dataclasses import dataclass, field

from telemetryhub.blob_storage import BlobMetadata

from .concurrency_model import Object, Operation, Outcome, step


@dataclass
class RecoveryModel:
    namespace: str
    committed: tuple[Object, ...] = ()
    uncertain: dict[str, set[bytes]] = field(default_factory=dict)
    incomplete: dict[str, bytes] = field(default_factory=dict)

    def interrupted(self, key: str, original: bytes, *, incomplete: bool = False) -> None:
        if incomplete:
            self.incomplete[key] = original
        else:
            self.uncertain.setdefault(key, set()).add(original)

    def acknowledge(self, key: str, original: bytes, receipt: BlobMetadata) -> None:
        assert key not in self.incomplete or self.incomplete[key] == original, (
            "Known incomplete request cannot resolve to a partial value"
        )
        operation = Operation("resolve", "oracle", self.namespace, "store", key=key, data=original)
        updated = step(self.committed, operation, Outcome(receipt=receipt))
        assert updated is not None, "Illegal identity, metadata or commitment"
        self.committed = updated
        self.uncertain.pop(key, None)
        self.incomplete.pop(key, None)

    def resolve_conflict(
        self, key: str, rejected: bytes, original: bytes, receipt: BlobMetadata
    ) -> None:
        # A conflict to a new candidate requires evidence of an earlier
        # possible complete commitment, not an invented winner.
        prior = next((item for item in self.committed if item.key == key), None)
        assert original != rejected
        assert (prior is not None and prior.data == original) or original in self.uncertain.get(
            key, set()
        ), "Conflict has no possible earlier commitment"
        self.acknowledge(key, original, receipt)

    def observe(self, item: Object, data: bytes, metadata: BlobMetadata) -> None:
        assert item in self.committed
        assert data == item.data and metadata == item.receipt, "Recovered committed state changed"

    def require_complete(self, observations: list[Object]) -> None:
        assert len(observations) == len(self.committed)
        assert set(observations) == set(self.committed), "Missing or duplicate acknowledged object"
        assert not self.uncertain, "Unresolved requests: verification inconclusive"
