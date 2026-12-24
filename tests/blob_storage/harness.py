"""Independent application-contract diagnostic recorder for acceptance tests."""

from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
from copy import deepcopy
from dataclasses import dataclass
from typing import override
from uuid import uuid4

from telemetryhub.blob_storage import BlobStorageService
from telemetryhub.operational_logging import (
    JSONValue,
    OperationalLogger,
    Reliability,
    Severity,
    SubmissionOutcome,
    SubmissionReceipt,
)

type BackendFactory = Callable[[OperationalLogger], AbstractContextManager[BlobStorageService]]


@dataclass(frozen=True)
class RecordedEvent:
    severity: Severity
    reliability: Reliability
    event: str
    component: str
    message: str
    context: Mapping[str, JSONValue] | None


class RecordingLogger(OperationalLogger):
    """Record independently of concrete sinks, including failed submission outcomes."""

    def __init__(self, outcome: SubmissionOutcome = SubmissionOutcome.ACCEPTED) -> None:
        self.outcome = outcome
        self.events: list[RecordedEvent] = []

    @override
    def submit(
        self,
        severity: Severity,
        *,
        reliability: Reliability,
        event: str,
        component: str,
        message: str,
        correlation_id: str | None = None,
        context: Mapping[str, JSONValue] | None = None,
        exception: Exception | None = None,
        exception_details: str | None = None,
        request_confirmation: bool = False,
    ) -> SubmissionReceipt:
        snapshot = deepcopy(dict(context)) if context is not None else None
        self.events.append(
            RecordedEvent(severity, reliability, event, component, message, snapshot)
        )
        return SubmissionReceipt(
            self.outcome, uuid4() if self.outcome is SubmissionOutcome.ACCEPTED else None
        )
