"""Private format v1: canonical UTF-8 JSON for the complete L-A prepared record.

Canonical bytes use sorted keys, compact separators, ASCII escapes and finite
JSON numbers. Optional fields use null when absent. The database owns the
format version and SHA-256 digest of exactly these bytes.
"""

import json
from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from telemetryhub.operational_logging import (
    FrozenJSONValue,
    PreparedDiagnostic,
    PreparedException,
    Reliability,
    Severity,
)

FORMAT_VERSION = 1


def _text(value: str) -> str:
    if type(value) is not str:
        raise ValueError("Invalid diagnostic text.")
    return value


def _optional(value: str | None) -> str | None:
    return None if value is None else _text(value)


def _json_value(value: FrozenJSONValue) -> Any:
    if isinstance(value, Mapping):
        return {_text(key): _json_value(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return [_json_value(item) for item in value]
    if value is None or type(value) in (str, int, bool, float):
        return value
    raise ValueError("Invalid prepared JSON value.")


def encode(record: PreparedDiagnostic) -> bytes:
    """Validate a prepared record and serialize without modifying any L-A field."""
    if (
        type(record) is not PreparedDiagnostic
        or type(record.record_id) is not UUID
        or record.record_id.version != 4
        or type(record.severity) is not Severity
        or record.reliability is not Reliability.IMPORTANT
    ):
        raise ValueError("Invalid prepared diagnostic identity or classification.")
    for label in (record.event, record.component):
        if not _text(label).strip() or "\x00" in label:
            raise ValueError("Invalid diagnostic label.")
    if datetime.fromisoformat(_text(record.timestamp)).utcoffset() != timedelta(0):
        raise ValueError("Prepared occurrence time must be UTC.")
    if record.context is not None and not isinstance(record.context, Mapping):
        raise ValueError("Expected a structured context object.")
    error = None
    if record.exception is not None:
        if type(record.exception) is not PreparedException:
            raise ValueError("Invalid prepared exception.")
        stack = []
        for function, line in record.exception.stack:
            if type(line) is not int or line < 1:
                raise ValueError("Invalid traceback location.")
            stack.append([_text(function), line])
        error = {
            "type": _text(record.exception.type),
            "details": _optional(record.exception.details),
            "stack": stack,
        }
    return json.dumps(
        {
            "record_id": str(record.record_id),
            "severity": record.severity.name,
            "reliability": record.reliability.value,
            "event": record.event,
            "component": record.component,
            "timestamp": record.timestamp,
            "message": _text(record.message),
            "correlation_id": _optional(record.correlation_id),
            "context": _json_value(record.context),
            "service_instance": _optional(record.service_instance),
            "execution_node": _optional(record.execution_node),
            "software_revision": _optional(record.software_revision),
            "exception": error,
        },
        ensure_ascii=True,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def decode(payload: bytes) -> PreparedDiagnostic:
    """Recover immutable content and reject noncanonical or malformed v1 bytes."""
    try:
        fields = json.loads(payload.decode("utf-8"))
        if not isinstance(fields, dict):
            raise ValueError("Expected diagnostic object.")
        error = fields.pop("exception")
        diagnostic = PreparedDiagnostic(
            **{
                **fields,
                "record_id": UUID(fields["record_id"]),
                "severity": Severity[fields["severity"]],
                "reliability": Reliability(fields["reliability"]),
                "exception": PreparedException(**error) if error is not None else None,
            }
        )
        if encode(diagnostic) != payload:
            raise ValueError("Noncanonical diagnostic.")
    except ValueError, KeyError, TypeError, AttributeError, OverflowError, RecursionError:
        raise ValueError("Invalid diagnostic format v1 payload.") from None
    return diagnostic
