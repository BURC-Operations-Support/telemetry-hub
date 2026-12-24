# ADR 0001 — Foundational operational diagnostics

Status: architect requirements and foundational implementation accepted following independent acceptance review.

[ADR 0008](0008-diagnostic-reliability-and-autonomous-recovery.md) establishes stronger requirements for future diagnostic infrastructure and supersedes universal best effort as a sufficient target. This record remains authoritative for the accepted foundation and its existing synchronous sink-call and fallback semantics. The original decision and then-deferred scope are retained below.

## Context

Telemetry Hub needs reusable diagnostics across application and infrastructure components, including during infrastructure failures. The historical phase roadmap is deprecated. The previously proposed Phase 4A data architecture is not adopted.

## Decision

Use an explicit application-facing Protocol with standard severity values and structured records. The consumer selects event classification and safe diagnostic content. The composition root injects the logger and owns acquired resources. A synchronous concrete logger accepts an explicit sink and a separate fallback text stream. JSON lines support ordinary container collection. A recording sink supports independent service-free tests. The logger returns a delivery outcome and makes one fixed-message fallback attempt on ordinary failure. Caller-owned resources stay open. Exception records include type, stack function and line, and optional caller-reviewed details. Raw exception strings and source/local values are excluded.

The architect has required reliable operational, internal audit, logical transaction and provenance diagnostics, explicit subsystem ownership and independent fallback, watchdog and health monitoring, and future relational log persistence. Operational logging is distinct from the other record classes. Logical schemas and persistence guarantees require separate architect approval.

## Alternatives considered

Process-global standard logging configuration couples independent instances and their lifecycle. The implementation uses standard-library severity constants, JSON encoding and locks with explicit sink dependencies. A database-first sink couples diagnostic visibility to a dependency that itself requires diagnosis. Queues, durable spooling and background workers would add lifecycle and delivery guarantees beyond this foundation.

## Consequences

Synchronous writes may block. Delivery status describes the sink call and cannot guarantee durable persistence. A failed or partial write can lose a record. The fallback may also fail, in which case the caller still receives FAILED. Text sanitization uses defensive recognition of common credential shapes and requires safe caller-provided values. Existing callers can construct Application without a logger until the composition root has an approved real service graph. Future sinks can implement the sink contract without changing producers.

## Approval and deferred work

The supplied architect instruction authorizes this independent foundational work package and requirements record. The lead architect confirmed independent acceptance of the foundational implementation. PostgreSQL-backed logging, database schema, audit and provenance persistence, watchdogs, API, blob storage and distributed infrastructure remain deferred. No phase-based implementation dependency is imposed.
