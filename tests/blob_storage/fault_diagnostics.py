"""Independent recorder also captures caller-supplied safe exception details."""

from collections.abc import Mapping
from typing import override

from telemetryhub.operational_logging import (
    JSONValue,
    Reliability,
    Severity,
    SubmissionOutcome,
    SubmissionReceipt,
)

from .harness import RecordingLogger


class DiagnosticLogger(RecordingLogger):
    def __init__(self, outcome: SubmissionOutcome = SubmissionOutcome.ACCEPTED) -> None:
        super().__init__(outcome)
        self.details: list[str | None] = []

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
        self.details.append(exception_details)
        return super().submit(
            severity,
            reliability=reliability,
            event=event,
            component=component,
            message=message,
            correlation_id=correlation_id,
            context=context,
            exception=exception,
            exception_details=exception_details,
            request_confirmation=request_confirmation,
        )
