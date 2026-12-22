"""Application-facing operational diagnostics contract."""

from collections.abc import Mapping
from enum import IntEnum, StrEnum
from logging import CRITICAL, DEBUG, ERROR, INFO, WARNING
from typing import NotRequired, Protocol, TypedDict

type JSONValue = None | bool | int | float | str | list[JSONValue] | dict[str, JSONValue]


class Severity(IntEnum):
    DEBUG = DEBUG
    INFO = INFO
    WARNING = WARNING
    ERROR = ERROR
    CRITICAL = CRITICAL


class Delivery(StrEnum):
    DELIVERED = "delivered"
    FILTERED = "filtered"
    FAILED = "failed"


class StackFrame(TypedDict):
    function: str
    line: int


class ExceptionInfo(TypedDict):
    type: str
    details: NotRequired[str]
    stack: list[StackFrame]


class LogRecord(TypedDict):
    timestamp: str
    severity: str
    event: str
    component: str
    message: str
    correlation_id: NotRequired[str]
    context: NotRequired[dict[str, JSONValue]]
    service_instance: NotRequired[str]
    execution_node: NotRequired[str]
    software_revision: NotRequired[str]
    exception: NotRequired[ExceptionInfo]


class OperationalLogger(Protocol):
    """Submit a diagnostic event using only caller-approved safe information."""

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
    ) -> Delivery: ...
