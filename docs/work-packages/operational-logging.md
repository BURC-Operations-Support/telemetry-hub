# Operational logging contract

The contract below describes the accepted [ADR 0001 foundation](../adr/0001-operational-logging.md). [ADR 0008](../adr/0008-diagnostic-reliability-and-autonomous-recovery.md) sets the target for subsequent work. Current delivery values retain their meanings below. No value acknowledges independent journal durability or confirmed downstream persistence.

The lead architect requires independent operational diagnostics for application and infrastructure consumers. Consumers import `OperationalLogger`, `Severity` and optionally `Delivery` from `telemetryhub.operational_logging`. Inject the contract through constructors. The composition root selects the backend and its resources. Consumers provide stable event classifications and subsystem names, and supply a correlation identifier when they already have one.

## Record and delivery

The required fields are an ISO 8601 timezone-aware UTC timestamp, severity name (DEBUG, INFO, WARNING, ERROR, CRITICAL), event, component and human-readable message. Optional fields are correlation_id, context, service_instance, execution_node, software_revision and exception. Instance, node and revision are explicitly configured on the concrete logger. Missing optional fields are omitted. Context supports JSON null, booleans, integers, finite floats, strings, lists and string-keyed dictionaries. The caller must keep context stable during emission. The logger takes an independent snapshot.

Exception records contain the exception type and traceback frame function names and line numbers, when available. Optional exception_details is a caller-authored safe diagnostic summary. Raw exception text, arguments, chained messages, source lines, filesystem paths and local variables are omitted by default because arbitrary driver messages can contain credentials or payloads.

The caller must use safe static classifications, identity values, messages and context keys, and supply only reviewed diagnostic values. Never pass credentials, raw connection strings, request/response bodies, authentication headers or entire configuration objects. Defensive sanitization redacts credential-shaped context keys recursively, and recognizable credential syntax in text, including URI userinfo, key material and authentication assignments. It cannot detect arbitrary secrets in otherwise innocuous text. Use a safe summary of a failure such as "database connection rejected" and attach the exception for type and location.

Emission is synchronous and best-effort. DELIVERED means the configured sink returned successfully (for a stream, write and flush completed). It confers no durability or transactional guarantee. FILTERED means below the inclusive configured threshold. FAILED means record preparation or delivery raised an ordinary exception or a short write occurred. It may have partially delivered the record. One independent fallback attempt emits a fixed diagnostic indicating an uncertain/failed delivery. It includes no original event, context or exception payload. If fallback raises an ordinary exception, return FAILED anyway. The implementation makes no retries and its fallback does not call the logger again. A sink or stream callback can still re-enter the logger. Process-control exceptions propagate. Stream I/O can block according to the caller's stream behavior.

The stream sink writes one JSON object followed by a newline and flushes per record, serializing writes and flushes with a per-sink lock. Share a single sink when multiple loggers use the same stream. Independent sinks targeting the same stream require external synchronization. Concurrent processes sharing a destination need external framing guarantees. The recording sink retains snapshots for tests. The sink contract is synchronous and implementations must support concurrent calls if shared. Sinks and fallback streams are borrowed, never closed by the logger. The composition root must keep them available until producers have stopped, then release resources it acquired. No global configuration, workers or external connections are required.

## Composition example

```python
import sys

from telemetryhub.infrastructure.operational_logging import StreamSink, StructuredLogger
from telemetryhub.operational_logging import OperationalLogger, Severity


def report_ready(logger: OperationalLogger) -> None:
    logger.emit(
        Severity.INFO,
        event="worker.ready",
        component="worker",
        message="Worker ready.",
        correlation_id="synthetic-operation",
        context={"attempt": 1},
    )


logger = StructuredLogger(sink=StreamSink(sys.stdout), fallback=sys.stderr)
report_ready(logger)
```

The example uses process-owned streams. A composition root that opens a file or creates a future persistent sink owns its cleanup. Configure the primary and fallback destinations independently. If multiple loggers share a fallback stream, the caller must ensure that individual writes are serialized. For deterministic tests, inject a callable returning an aware datetime. Naive clock values, unsupported context values and non-finite numeric values fail record preparation and use the same fallback semantics. A stream can contain a partial record after an I/O failure, so downstream collection must tolerate damaged lines in that case.

The foundation also exposes `RecordingSink.records` as a copy of its recorded snapshots. Consumer-only tests may instead inject a recorder implementing the application-facing Protocol, with no backend import. Production composition will inject the configured logger when the real service graph is available.

## Future contract hardening

Follow the [reliability invariants](../reliability-invariants.md), especially REL-01–REL-05. The [reliability work packages](reliability-infrastructure.md) separate producer contract hardening from journal and delivery implementation. The Lead Software Architect must approve [RD-01](../reliability-decisions.md), including classification, acknowledgement, admission and compatibility. Preserve the current foundation and accepted blob/security contracts pending that revision. Future alternatives need evidence for producer isolation, accurate outcomes, safe diagnostics and resource limits.
