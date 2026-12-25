"""Independent disposable destination for L-C4 process/restart qualification."""

import json
import sqlite3
from collections.abc import Callable
from contextlib import closing
from dataclasses import replace
from pathlib import Path

from telemetryhub.diagnostic_delivery import (
    DeliveryOutcome,
    DeliveryRequest,
    DeliveryStatus,
    RecordOutcome,
)
from telemetryhub.infrastructure.diagnostic_format import encode
from telemetryhub.operational_logging import PreparedDiagnostic, Reliability


def wire(record: PreparedDiagnostic) -> bytes:
    """Use the complete canonical fields and preserve the actual reliability."""
    if record.reliability is Reliability.IMPORTANT:
        return encode(record)
    data = json.loads(encode(replace(record, reliability=Reliability.IMPORTANT)))
    data["reliability"] = record.reliability.value
    return json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def provision_destination(path: Path) -> None:
    assert not path.exists()
    with closing(sqlite3.connect(path)) as db:
        db.executescript(
            """
            CREATE TABLE diagnostics (id TEXT PRIMARY KEY, content BLOB NOT NULL);
            CREATE TABLE observations (
                sequence INTEGER PRIMARY KEY, attempt TEXT, id TEXT, result TEXT
            );
            """
        )


def inspect_destination(path: Path) -> tuple[dict[str, bytes], list[tuple[str, str, str]]]:
    """Inspect durable state from an independent connection after an interruption."""
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        records = dict(db.execute("SELECT id, content FROM diagnostics"))
        attempts = list(
            db.execute("SELECT attempt, id, result FROM observations ORDER BY sequence")
        )
        return records, attempts


class PersistentDestination:
    """Owner-local real transactions with optional test hooks around commitment."""

    def __init__(
        self,
        db: sqlite3.Connection,
        *,
        policy: Callable[[DeliveryRequest], tuple[DeliveryStatus, ...]],
        before: Callable[[], None],
        after: Callable[[], None],
    ) -> None:
        self._db = db
        self._policy = policy
        self._before = before
        self._after = after

    def persist(self, request: DeliveryRequest) -> DeliveryOutcome:
        self._before()
        reports = []
        statuses = self._policy(request)
        with self._db:
            # BEGIN before reading as well as writing. These observations belong
            # to the same independent committed fixture transaction.
            self._db.execute("BEGIN IMMEDIATE")
            for record, status in zip(request.records, statuses, strict=True):
                identity, content = str(record.record_id), wire(record)
                existing = self._db.execute(
                    "SELECT content FROM diagnostics WHERE id=?", (identity,)
                ).fetchone()
                if existing is not None and existing != (content,):
                    status = DeliveryStatus.CONFLICT
                proof = None
                description = status.value
                if status in (DeliveryStatus.CONFIRMED, DeliveryStatus.UNCERTAIN):
                    if existing is None:
                        self._db.execute(
                            "INSERT INTO diagnostics VALUES (?, ?)", (identity, content)
                        )
                    description += "_existing" if existing else "_new"
                    if status is DeliveryStatus.CONFIRMED:
                        proof = record
                self._db.execute(
                    "INSERT INTO observations(attempt,id,result) VALUES (?,?,?)",
                    (str(request.attempt_id), identity, description),
                )
                reports.append(RecordOutcome(record.record_id, status, proof))
        self._after()
        return DeliveryOutcome(request.attempt_id, tuple(reports))
