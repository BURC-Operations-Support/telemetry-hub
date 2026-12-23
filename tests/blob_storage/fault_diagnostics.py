"""Independent recorder also captures caller-supplied safe exception details."""

from collections.abc import Mapping
from typing import override

from telemetryhub.operational_logging import Delivery, JSONValue, Severity

from .harness import RecordingLogger


class DiagnosticLogger(RecordingLogger):
    def __init__(self, delivery: Delivery = Delivery.DELIVERED) -> None:
        super().__init__(delivery)
        self.details: list[str | None] = []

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
        self.details.append(exception_details)
        return super().emit(
            severity,
            event=event,
            component=component,
            message=message,
            correlation_id=correlation_id,
            context=context,
            exception=exception,
            exception_details=exception_details,
        )
