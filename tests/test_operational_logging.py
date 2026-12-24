"""Architect acceptance cases L01–L18 for operational logging."""

import io
import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest
from test_support.logging_scope import run_logging_case
from test_support.scope import run_scenario, set_stage

from telemetryhub.infrastructure.operational_logging import (
    RecordingSink,
    StreamSink,
    StructuredLogger,
)
from telemetryhub.operational_logging import Delivery, JSONValue, LogRecord, Severity

NOW = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone(timedelta(hours=-7)))


def logger(sink: RecordingSink | StreamSink) -> StructuredLogger:
    return StructuredLogger(sink=sink, fallback=io.StringIO(), clock=lambda: NOW)


def emit(log: StructuredLogger, severity: Severity = Severity.INFO) -> Delivery:
    return log.emit(severity, event="connection.checked", component="postgres", message="Checked")


def test_l01_event_emission() -> None:
    sink = RecordingSink()
    assert emit(logger(sink)) is Delivery.DELIVERED
    assert len(sink.records) == 1
    assert sink.records[0]["event"] == "connection.checked"
    assert sink.records[0]["message"] == "Checked"


def test_l02_severity_preservation() -> None:
    sink = RecordingSink()
    log = logger(sink)
    for level in Severity:
        emit(log, level)
    assert [r["severity"] for r in sink.records] == [
        "DEBUG",
        "INFO",
        "WARNING",
        "ERROR",
        "CRITICAL",
    ]


def test_l03_structured_context() -> None:
    sink = RecordingSink()
    context: dict[str, JSONValue] = {
        "attempt": 2,
        "healthy": False,
        "latency": 1.25,
        "measurements": [None, 3, {"status": "ready"}],
    }
    logger(sink).emit(
        Severity.INFO, event="health", component="worker", message="Ready", context=context
    )
    assert sink.records[0].get("context") == context


def test_l04_utc_timestamp() -> None:
    sink = RecordingSink()
    emit(logger(sink))
    stamp = datetime.fromisoformat(sink.records[0]["timestamp"])
    assert stamp.utcoffset() == timedelta(0)
    assert stamp == datetime(2026, 1, 2, 10, 4, 5, tzinfo=UTC)


def test_l05_component_and_optional_identity() -> None:
    sink = RecordingSink()
    log = StructuredLogger(
        sink=sink,
        fallback=io.StringIO(),
        service_instance="instance-1",
        execution_node="node-2",
        software_revision="rev-3",
    )
    emit(log)
    log.emit(Severity.INFO, event="blob.checked", component="blob", message="Checked")
    assert [r["component"] for r in sink.records] == ["postgres", "blob"]
    for record in sink.records:
        assert (
            record.get("service_instance"),
            record.get("execution_node"),
            record.get("software_revision"),
        ) == ("instance-1", "node-2", "rev-3")
        assert (
            "correlation_id" not in record and "context" not in record and "exception" not in record
        )
    other = RecordingSink()
    emit(logger(other))
    assert not {"service_instance", "execution_node", "software_revision"} & other.records[0].keys()


def test_l06_correlation() -> None:
    sink = RecordingSink()
    log = logger(sink)
    for event, operation in [("start", "op-a"), ("end", "op-a"), ("start", "op-b")]:
        log.emit(
            Severity.INFO, event=event, component="worker", message="Work", correlation_id=operation
        )
    assert [r.get("correlation_id") for r in sink.records] == ["op-a", "op-a", "op-b"]


def test_l07_exception_reporting() -> None:
    sink = RecordingSink()
    try:
        raise ValueError("arbitrary-sensitive-exception-canary")
    except ValueError as exc:
        logger(sink).emit(
            Severity.ERROR,
            event="work.failed",
            component="worker",
            message="Failed",
            exception=exc,
            exception_details="Invalid synthetic measurement",
        )
    info = sink.records[0].get("exception")
    assert info is not None
    assert info["type"] == "ValueError"
    assert info.get("details") == "Invalid synthetic measurement"
    assert any(
        f["function"] == "test_l07_exception_reporting" and f["line"] > 0 for f in info["stack"]
    )
    assert "arbitrary-sensitive-exception-canary" not in json.dumps(sink.records)


class FailingSink:
    def __init__(self, failure: BaseException | None = None) -> None:
        self.calls = 0
        self.failure = failure or OSError("sink-secret-canary")

    def write(self, record: LogRecord) -> None:
        self.calls += 1
        raise self.failure


def test_l08_secret_protection() -> None:
    stream, fallback = io.StringIO(), io.StringIO()
    context: dict[str, JSONValue] = {
        "password": "password-canary",
        "nested": [
            {
                "Authorization": "auth-canary",
                "privateKey": "key-canary",
                "POSTGRES_USER": "user-canary",
                "access_token": "token-canary",
                "dsn": "dsn-canary",
                "payload": "payload-canary",
                "host": "db.example",
            }
        ],
        "diagnostic": "postgresql://synthetic:uri-canary@db.example/db",
    }
    try:
        raise RuntimeError("raw-error-canary")
    except RuntimeError as exc:
        for sink in (StreamSink(stream), FailingSink()):
            StructuredLogger(sink=sink, fallback=fallback).emit(
                Severity.ERROR,
                event="connect.failed",
                component="postgres",
                message="Connection failed",
                context=context,
                exception=exc,
                exception_details="password=detail-canary",
            )
    combined = stream.getvalue() + fallback.getvalue()
    for canary in (
        "password",
        "auth",
        "key",
        "user",
        "token",
        "dsn",
        "payload",
        "uri",
        "raw-error",
        "detail",
        "sink-secret",
    ):
        assert f"{canary}-canary" not in combined
    assert "db.example" in stream.getvalue()
    assert json.loads(stream.getvalue())["exception"]["type"] == "RuntimeError"
    assert fallback.getvalue()


def test_l09_concurrent_logging(tmp_path: Path) -> None:
    run_logging_case(tmp_path, "test_operational_logging", "legacy-concurrent")


def _concurrent_logging_case() -> None:
    stream = io.StringIO()
    log = logger(StreamSink(stream))

    def produce(i: int) -> Delivery:
        return log.emit(
            Severity.INFO,
            event="work",
            component=f"worker-{i % 4}",
            message="Done",
            correlation_id=f"op-{i}",
            context={"index": i},
        )

    with ThreadPoolExecutor(max_workers=12) as pool:
        assert list(pool.map(produce, range(400))) == [Delivery.DELIVERED] * 400
    records = [json.loads(line) for line in stream.getvalue().splitlines()]
    assert len(records) == 400
    assert {(r["context"]["index"], r["component"], r.get("correlation_id")) for r in records} == {
        (i, f"worker-{i % 4}", f"op-{i}") for i in range(400)
    }


def _sink_failure_case() -> None:
    sink = FailingSink()
    log = StructuredLogger(sink=sink, fallback=io.StringIO())
    assert emit(log) is Delivery.FAILED
    assert sink.calls == 1


def _process_control_case(failure: BaseException) -> None:
    fallback = io.StringIO()
    with pytest.raises(type(failure)):
        emit(StructuredLogger(sink=FailingSink(failure), fallback=fallback))
    assert fallback.getvalue() == ""


class BrokenStream(io.StringIO):
    def __init__(self) -> None:
        super().__init__()
        self.calls = 0

    def write(self, s: str) -> int:
        self.calls += 1
        raise OSError("fallback-secret-canary")


def _independent_fallback_case() -> None:
    sink, fallback = FailingSink(), io.StringIO()
    assert emit(StructuredLogger(sink=sink, fallback=fallback)) is Delivery.FAILED
    lines = fallback.getvalue().splitlines()
    assert len(lines) == 1
    assert "failed" in lines[0].lower()
    assert "sink-secret-canary" not in lines[0]
    broken = BrokenStream()
    assert emit(StructuredLogger(sink=sink, fallback=broken)) is Delivery.FAILED
    assert broken.calls == 1 and sink.calls == 2


def test_l12_dependency_injection() -> None:
    subprocess.run(
        [
            sys.executable,
            "-c",
            """
import sys
from telemetryhub.application import Application
from telemetryhub.operational_logging import Reliability, Severity, SubmissionOutcome, SubmissionReceipt
from uuid import uuid4
class Recorder:
    def __init__(self):
        self.events = []
    def submit(self, severity, **fields):
        self.events.append((severity, fields))
        return SubmissionReceipt(SubmissionOutcome.ACCEPTED, uuid4())
class Boundary:
    def run(self):
        assert recorder.events == [(Severity.INFO, {
            "reliability": Reliability.ROUTINE,
            "event": "application.run.started",
            "component": "application",
            "message": "Service boundary starting.",
        })]
        self.ran = True
recorder = Recorder()
boundary = Boundary()
Application(boundary=boundary, logger=recorder).run()
assert boundary.ran
assert "telemetryhub.infrastructure.operational_logging" not in sys.modules
""",
        ],
        check=True,
        timeout=10,
    )


def test_l13_import_safety() -> None:
    subprocess.run(
        [
            sys.executable,
            "-c",
            """
import builtins, io, logging, os, pathlib, socket
root = logging.getLogger()
before = (list(root.handlers), root.level, dict(logging.Logger.manager.loggerDict))
def forbidden(*args, **kwargs):
    raise AssertionError("Unexpected import side effect")
builtins.open = io.open = os.open = pathlib.Path.open = forbidden
socket.socket = socket.create_connection = forbidden
type(os.environ).__getitem__ = forbidden
logging.basicConfig = forbidden
import telemetryhub.operational_logging
import telemetryhub.infrastructure.operational_logging
assert before == (list(root.handlers), root.level, dict(logging.Logger.manager.loggerDict))
""",
        ],
        check=True,
        timeout=10,
    )


@pytest.mark.parametrize("threshold", list(Severity))
def test_l14_threshold(threshold: Severity) -> None:
    sink = RecordingSink()
    log = StructuredLogger(sink=sink, fallback=io.StringIO(), threshold=threshold)
    for level in Severity:
        assert emit(log, level) is (Delivery.DELIVERED if level >= threshold else Delivery.FILTERED)
    assert [r["severity"] for r in sink.records] == [
        level.name for level in Severity if level >= threshold
    ]


def test_l15_instance_isolation() -> None:
    first, second = io.StringIO(), io.StringIO()
    a, b = logger(StreamSink(first)), logger(StreamSink(second))
    a.emit(Severity.INFO, event="a", component="one", message="First")
    b.emit(Severity.ERROR, event="b", component="two", message="Second")
    assert json.loads(first.getvalue())["event"] == "a"
    assert json.loads(second.getvalue())["event"] == "b"


def test_l16_json_output_integrity() -> None:
    stream = io.StringIO()
    log = logger(StreamSink(stream))
    message = 'line one\nline "two" \\ café\t'
    for i in range(2):
        log.emit(Severity.INFO, event=f"event-{i}", component="worker", message=message)
    assert stream.getvalue().endswith("\n")
    lines = stream.getvalue().splitlines()
    assert len(lines) == 2
    assert [json.loads(line)["message"] for line in lines] == [message, message]


def test_l17_borrowed_resources() -> None:
    stream, fallback = io.StringIO(), io.StringIO()
    sink = StreamSink(stream)
    log = StructuredLogger(sink=sink, fallback=fallback)
    assert emit(log) is Delivery.DELIVERED
    del log
    assert not stream.closed and not fallback.closed
    assert emit(StructuredLogger(sink=sink, fallback=fallback)) is Delivery.DELIVERED
    assert len(stream.getvalue().splitlines()) == 2


def test_l18_context_isolation() -> None:
    sink = RecordingSink()
    log = logger(sink)
    nested: dict[str, JSONValue] = {"count": 1, "password": "synthetic"}
    context: dict[str, JSONValue] = {"nested": nested}
    log.emit(Severity.INFO, event="first", component="worker", message="First", context=context)
    assert nested == {"count": 1, "password": "synthetic"}
    nested["count"] = 2
    log.emit(Severity.INFO, event="second", component="worker", message="Second", context=context)
    assert sink.records[0].get("context") == {"nested": {"count": 1, "password": "[REDACTED]"}}
    assert sink.records[1].get("context") == {"nested": {"count": 2, "password": "[REDACTED]"}}


def test_l10_l11_and_legacy_stream_failures_are_contained(tmp_path: Path) -> None:
    run_logging_case(tmp_path, "test_operational_logging", "legacy-failures")


def _legacy_failures_case() -> None:
    set_stage("legacy-sink-failure")
    _sink_failure_case()
    for failure in (KeyboardInterrupt(), SystemExit(3)):
        set_stage("legacy-process-control", exception=type(failure).__name__)
        _process_control_case(failure)
    set_stage("legacy-independent-fallback")
    _independent_fallback_case()
    for fault in ("short_write", "flush", "preparation"):
        set_stage("legacy-stream-failure", fault=fault)
        _uncertain_delivery_case(fault)


def _uncertain_delivery_case(fault: str) -> None:
    class ObservedStream(io.StringIO):
        flushed = 0

        def write(self, line: str) -> int:
            return super().write(line[:7] if fault == "short_write" else line)

        def flush(self) -> None:
            self.flushed += 1
            if fault == "flush":
                raise OSError("opaque-flush-canary")

    main, fallback = ObservedStream(), io.StringIO()
    clock = (lambda: NOW.replace(tzinfo=None)) if fault == "preparation" else (lambda: NOW)
    legacy = StructuredLogger(sink=StreamSink(main), fallback=fallback, clock=clock)
    assert emit(legacy) is Delivery.FAILED
    assert fallback.getvalue() == (
        '{"severity":"ERROR","event":"logging.delivery_failed",'
        '"message":"Operational log delivery failed or is uncertain."}\n'
    )
    if fault == "short_write":
        assert len(main.getvalue()) == 7 and main.flushed == 0
    elif fault == "flush":
        assert json.loads(main.getvalue())["event"] == "connection.checked"
        assert main.flushed == 1
    else:
        assert main.getvalue() == "" and main.flushed == 0


if __name__ == "__main__":
    cases = {
        "legacy-concurrent": _concurrent_logging_case,
        "legacy-failures": _legacy_failures_case,
    }
    run_scenario(cases[sys.argv[1]])
