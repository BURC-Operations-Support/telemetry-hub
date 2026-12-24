"""Prepare safe diagnostics for bounded admission or the legacy synchronous sink."""

import json
import math
import re
from collections.abc import Callable, Mapping
from copy import deepcopy
from datetime import UTC, datetime
from threading import Lock
from types import TracebackType
from typing import Protocol, TextIO, cast
from uuid import uuid4

from telemetryhub.infrastructure.diagnostic_admission import (
    AdmissionOutcome,
    DiagnosticAdmission,
    PendingDiagnostic,
    _ConfirmationChannel,
)
from telemetryhub.operational_logging import (
    Delivery,
    ExceptionInfo,
    FrozenJSONValue,
    JSONValue,
    LogRecord,
    PreparedDiagnostic,
    PreparedException,
    Reliability,
    Severity,
    StackFrame,
    SubmissionOutcome,
    SubmissionReceipt,
)

_REDACTED = "[REDACTED]"
# These are defensive heuristics for known credential shapes. Caller-approved
# messages and metadata remain the primary protection against arbitrary secrets.
_SENSITIVE_KEY = re.compile(
    r"password|passwd|passphrase|secret|token|credential|authorization|authentication|"
    r"apikey|privatekey|accesskey|sessionkey|cookie|connectionstring|conninfo|dsn|"
    r"payload|requestbody|responsebody|username|postgresuser|^(user|auth|pwd|connection|uri|url)$"
)
_SENSITIVE_TEXT = re.compile(
    r"://[^\s/]*@|-----BEGIN [^-]*PRIVATE KEY-----|\b(?:bearer|basic)\s+\S+|"
    r"\b(?:password|passwd|pwd|passphrase|secret|(?:access[_ -]?)?token|"
    r"api[_ -]?key|authorization|authentication|credential[s]?|username|user|"
    r"dsn|conninfo|connection[_ -]?string)\s*[:=]",
    re.IGNORECASE,
)
_FALLBACK_LINE = '{"severity":"ERROR","event":"logging.delivery_failed","message":"Operational log delivery failed or is uncertain."}\n'


class LogSink(Protocol):
    """Accept one sanitized record synchronously or raise on delivery failure."""

    def write(self, record: LogRecord) -> None: ...


def _write_line(stream: TextIO, line: str) -> None:
    if stream.write(line) != len(line):
        raise OSError("Incomplete diagnostic write.")
    stream.flush()


class StreamSink:
    """Write JSON lines to a borrowed stream, with serialized writes and flushes."""

    def __init__(self, stream: TextIO) -> None:
        self._stream = stream
        self._lock = Lock()

    def write(self, record: LogRecord) -> None:
        line = json.dumps(record, ensure_ascii=True, allow_nan=False) + "\n"
        with self._lock:
            _write_line(self._stream, line)


class RecordingSink:
    """Keep independent snapshots for service-free tests."""

    def __init__(self) -> None:
        self._records: list[LogRecord] = []
        self._lock = Lock()

    @property
    def records(self) -> list[LogRecord]:
        with self._lock:
            return deepcopy(self._records)

    def write(self, record: LogRecord) -> None:
        with self._lock:
            self._records.append(deepcopy(record))


def _safe_text(text: str) -> str:
    if type(text) is not str:
        raise TypeError("Diagnostic text must be a string.")
    return _REDACTED if _SENSITIVE_TEXT.search(text) else text


def _safe_context(context: Mapping[str, JSONValue]) -> dict[str, JSONValue]:
    result: dict[str, JSONValue] = {}
    for key, value in context.items():
        safe_key = _safe_text(key)
        normalized = re.sub(r"[^a-z0-9]", "", key.lower())
        safe_value = _safe_value(value)
        if safe_key in result:
            raise ValueError("Diagnostic context keys must remain distinct after sanitization.")
        result[safe_key] = _REDACTED if _SENSITIVE_KEY.search(normalized) else safe_value
    return result


def _safe_value(value: JSONValue) -> JSONValue:
    if isinstance(value, str):
        return _safe_text(value)
    if isinstance(value, dict):
        return _safe_context(value)
    if isinstance(value, list):
        return [_safe_value(item) for item in value]
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError("Non-finite diagnostic number.")
    if value is None or type(value) in (bool, int, float):
        return value
    raise TypeError("Unsupported diagnostic value.")


def _exception_info(exception: Exception, details: str | None) -> ExceptionInfo:
    if not isinstance(exception, Exception):
        raise TypeError("Expected an ordinary diagnostic exception.")
    stack: list[StackFrame] = []
    traceback: TracebackType | None = exception.__traceback__
    while traceback is not None:
        stack.append(
            {
                "function": _safe_text(traceback.tb_frame.f_code.co_name),
                "line": traceback.tb_lineno,
            }
        )
        traceback = traceback.tb_next
    result: ExceptionInfo = {"type": _safe_text(type(exception).__name__), "stack": stack}
    if details is not None:
        result["details"] = _safe_text(details)
    return result


class _RecordPreparer:
    def __init__(
        self,
        clock: Callable[[], datetime] | None,
        service_instance: str | None,
        execution_node: str | None,
        software_revision: str | None,
    ) -> None:
        self._clock = clock if clock is not None else lambda: datetime.now(UTC)
        self._service_instance = service_instance
        self._execution_node = execution_node
        self._software_revision = software_revision

    def prepare(
        self,
        severity: Severity,
        event: str,
        component: str,
        message: str,
        correlation_id: str | None,
        context: Mapping[str, JSONValue] | None,
        exception: Exception | None,
        exception_details: str | None,
    ) -> LogRecord:
        timestamp = self._clock()
        if timestamp.utcoffset() is None:
            raise ValueError("Operational log clock must be timezone-aware.")
        record: LogRecord = {
            "timestamp": timestamp.astimezone(UTC).isoformat(),
            "severity": severity.name,
            "event": _safe_text(event),
            "component": _safe_text(component),
            "message": _safe_text(message),
        }
        if correlation_id is not None:
            record["correlation_id"] = _safe_text(correlation_id)
        if context is not None:
            if not isinstance(context, Mapping):
                raise TypeError("Diagnostic context must be a mapping.")
            record["context"] = _safe_context(context)
        if self._service_instance is not None:
            record["service_instance"] = _safe_text(self._service_instance)
        if self._execution_node is not None:
            record["execution_node"] = _safe_text(self._execution_node)
        if self._software_revision is not None:
            record["software_revision"] = _safe_text(self._software_revision)
        safe_details = _safe_text(exception_details) if exception_details is not None else None
        if exception is not None:
            record["exception"] = _exception_info(exception, safe_details)
        return record


class StructuredLogger:
    """Legacy synchronous sink adapter with borrowed resources.

    This foundation returns Delivery, not a SubmissionReceipt. The sinks and
    fallback can block. Do not compose it as an OperationalLogger producer port.
    """

    def __init__(
        self,
        *,
        sink: LogSink,
        fallback: TextIO,
        threshold: Severity = Severity.DEBUG,
        clock: Callable[[], datetime] | None = None,
        service_instance: str | None = None,
        execution_node: str | None = None,
        software_revision: str | None = None,
    ) -> None:
        self._sink = sink
        self._fallback = fallback
        self._fallback_lock = Lock()
        self._threshold = threshold
        self._preparer = _RecordPreparer(clock, service_instance, execution_node, software_revision)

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
        try:
            if type(severity) is not Severity:
                raise TypeError("Invalid diagnostic severity.")
            if severity < self._threshold:
                return Delivery.FILTERED
            record = self._preparer.prepare(
                severity,
                event,
                component,
                message,
                correlation_id,
                context,
                exception,
                exception_details,
            )
            self._sink.write(record)
        except Exception:
            # Never send the failed record or the sink exception to the fallback.
            try:
                with self._fallback_lock:
                    _write_line(self._fallback, _FALLBACK_LINE)
            except Exception:
                pass
            return Delivery.FAILED
        return Delivery.DELIVERED


class OperationalDiagnosticLogger:
    """Prepare immutable observations and submit through a borrowed admission port.

    The composition root owns admission and the injected clock. Preparation
    is synchronous CPU work. Neither this logger nor its admission contract
    calls downstream persistence, waits for capacity, or starts workers.
    A severity threshold applies to routine observations only.
    """

    def __init__(
        self,
        *,
        admission: DiagnosticAdmission,
        routine_threshold: Severity = Severity.DEBUG,
        clock: Callable[[], datetime] | None = None,
        service_instance: str | None = None,
        execution_node: str | None = None,
        software_revision: str | None = None,
    ) -> None:
        if type(routine_threshold) is not Severity:
            raise ValueError("Invalid routine threshold.")
        self._admission = admission
        self._routine_threshold = routine_threshold
        self._preparer = _RecordPreparer(clock, service_instance, execution_node, software_revision)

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
        """Validate, prepare and hand off once. Only admitted records expose an ID."""
        try:
            if type(severity) is not Severity or type(reliability) is not Reliability:
                raise TypeError("Explicit diagnostic classifications are required.")
            if type(request_confirmation) is not bool:
                raise TypeError("Confirmation selection must be boolean.")
            if reliability is Reliability.ROUTINE and severity < self._routine_threshold:
                return SubmissionReceipt(SubmissionOutcome.FILTERED)
            for label in (event, component):
                if type(label) is not str or not label.strip() or "\x00" in label:
                    raise ValueError(
                        "Diagnostic labels must be nonblank text without NUL characters."
                    )
            safe = self._preparer.prepare(
                severity,
                event,
                component,
                message,
                correlation_id,
                context,
                exception,
                exception_details,
            )
            error = safe.get("exception")
            details = (
                PreparedException(
                    type=error["type"],
                    stack=tuple((frame["function"], frame["line"]) for frame in error["stack"]),
                    details=error.get("details"),
                )
                if error is not None
                else None
            )
            record = PreparedDiagnostic(
                record_id=uuid4(),
                severity=severity,
                reliability=reliability,
                event=safe["event"],
                component=safe["component"],
                timestamp=safe["timestamp"],
                message=safe["message"],
                correlation_id=safe.get("correlation_id"),
                # PreparedDiagnostic freezes the owned JSON snapshot before it can be exposed.
                context=cast(Mapping[str, FrozenJSONValue] | None, safe.get("context")),
                service_instance=safe.get("service_instance"),
                execution_node=safe.get("execution_node"),
                software_revision=safe.get("software_revision"),
                exception=details,
            )
            channel = _ConfirmationChannel(record.record_id) if request_confirmation else None
            receipt = SubmissionReceipt(SubmissionOutcome.ACCEPTED, record.record_id, channel)
            decision = self._admission.admit(PendingDiagnostic(record, channel))
            if decision is AdmissionOutcome.ACCEPTED:
                return receipt
            if decision is AdmissionOutcome.REJECTED:
                return SubmissionReceipt(SubmissionOutcome.REJECTED)
        except Exception:
            # Failure takes no further diagnostic path. In particular it cannot recurse.
            return SubmissionReceipt(SubmissionOutcome.FAILED)
        return SubmissionReceipt(SubmissionOutcome.FAILED)
