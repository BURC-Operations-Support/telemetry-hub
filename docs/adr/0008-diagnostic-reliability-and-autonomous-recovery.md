# ADR 0008 — Diagnostic reliability and autonomous recovery

Status — architectural direction and target requirements approved by the Lead Software Architect following the operational logger audit. Implementation, shared contract revisions and the [outstanding decisions](../reliability-decisions.md) require separate approval.

## Context

The [accepted logging foundation](0001-operational-logging.md) supplies structured diagnostics, explicit sink injection and an independent fallback attempt. The audit showed that synchronous stream or fallback calls can stall a producer, re-entry can deadlock, and a short write can damage subsequent JSON-lines framing. A successful sink call establishes neither durable retention nor downstream commit. A database-first path can lose visibility or recurse during the failure it needs to explain.

Telemetry Hub shall maximize reliability, diagnostic observability, historical reconstructability, fault isolation, graceful degradation and autonomous detection, diagnosis and controlled recovery within explicit resource limits and fault models. Implementations and operating guidance shall enable inexperienced contributors to maintain and recover the system without relying on undocumented knowledge held by individual maintainers. These are target objectives. At this decision, autonomous supervision and recovery were future objectives. [ADR 0012](0012-watchdog-capability-assessment.md) defines the accepted watchdog boundary, and [ADR 0013](0013-recovery-authority-and-disaster-recoverability.md) records the recovery implementation deferral and disaster recovery requirements.

## Decision

Adopt the [logical responsibilities and boundaries](../architecture.md#operational-logging-and-health) and the [reliability invariants](../reliability-invariants.md) as the canonical target architecture. Keep the current logger as the accepted foundational implementation. Harden its producer contract before depending on stronger guarantees. Separate operational observations, health assessment, recovery policy, authorized execution, external supervision, attributable audit and authoritative transaction provenance.

Use differentiated reliability. For important diagnostics that require durable retention, adopt an independent nonvolatile journal and a distinct delivery and reconciliation responsibility. Persistent delivery uses at-least-once transport with idempotent downstream persistence. Telemetry Hub must retain its independent diagnostic path when PostgreSQL is unavailable. Compose the lifecycle and dependency graph explicitly and exclude recursive persistence paths.

Autonomous recovery is a long-term direction. The independent watchdog assesses health, recovery policy selects authorized actions, and a recovery executor performs them. External supervision covers failures outside the internal watchdog's reach. The [work-package sequence](../work-packages/reliability-infrastructure.md) describes scope, dependencies and evidence for future work. Illustrations in the architecture describe logical relationships and do not select a physical topology, supervisor or interface.

## Alternatives and trade-offs

- Universal best effort keeps the current foundation simple, but permits loss of important diagnostic evidence during outages and crashes. Volatile buffering alone cannot meet the target durable-retention requirement.
- Direct synchronous downstream persistence gives a producer immediate delivery feedback when healthy, but couples producer progress and diagnosis to the destination. Routing a failing client's diagnostics through that client creates an operational cycle even with injected interfaces.
- At-least-once delivery permits retry after an uncertain commit. Stable identity and idempotent destinations keep retries from creating a second logical record. Exactly-once physical transmission is outside the guarantee.
- An internal watchdog can assess application progress. An external supervisor can observe failure of the application or watchdog itself. Unconditional restarts can amplify outages, disrupt unrelated work or repeat unsafe actions, so corrective authority belongs to policy and execution boundaries.

## Consequences and continuity

This ADR supersedes treating synchronous, universally best-effort emission as sufficient for the **future diagnostic system** and replaces the earlier open durability direction for reliable operational diagnostics with independent nonvolatile journaling. ADR 0001 remains the accepted contract for the existing implementation, including its synchronous sink-call status and fallback semantics. No current enum, Protocol, sink, test or composition contract changes through this record.

[Blob storage Groups A–E](../architecture.md#blob-storage), including [Group A diagnostic behavior](0002-blob-storage-group-a.md#dependency-inversion-and-diagnostics), [Group D outcome preservation](0006-blob-storage-group-d.md) and [Group E security enforcement](0007-blob-storage-group-e.md), remain accepted. This ADR assigns no new reliability class to any existing blob or security event. [ADR 0005](0005-test-process-supervision.md) continues to govern test process supervision. Production supervision is separate. Relational persistence remains future work and does not own record semantics.

The journal creates a new capacity and failure boundary. Retention, admission, shutdown and automated action authority require explicit policy, qualification and operator guidance. Exact interfaces, storage and integrity mechanisms, physical placement, recovery implementation and numeric thresholds remain open. No schema, deployment choice or automatic corrective action is authorized here.
