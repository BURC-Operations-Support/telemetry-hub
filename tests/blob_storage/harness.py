"""Independent application-contract diagnostic recorder for acceptance tests."""

from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
from copy import deepcopy
from dataclasses import dataclass
from typing import override

from telemetryhub.blob_storage import BlobStorageService
from telemetryhub.operational_logging import Delivery, JSONValue, OperationalLogger, Severity

type BackendFactory = Callable[[OperationalLogger], AbstractContextManager[BlobStorageService]]


@dataclass(frozen=True)
class RecordedEvent:
    severity: Severity
    event: str
    component: str
    message: str
    context: Mapping[str, JSONValue] | None


class RecordingLogger(OperationalLogger):
    """Record independently of concrete sinks, including failed delivery outcomes."""

    def __init__(self, delivery: Delivery = Delivery.DELIVERED) -> None:
        self.delivery = delivery
        self.events: list[RecordedEvent] = []

    @override
    def emit(
        self,
        severity: Severity,
        *,
        event: str,
        component: str,
        message: str,
        correlation_id: str | None = None,
        context: Mapping[str, JSONValue] | None = None,
        exception: Exception | None = None,
        exception_details: str | None = None,
    ) -> Delivery:
        snapshot = deepcopy(dict(context)) if context is not None else None
        self.events.append(RecordedEvent(severity, event, component, message, snapshot))
        return self.delivery
