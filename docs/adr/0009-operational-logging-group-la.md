# ADR 0009 — Group L-A operational logging contract hardening

Status — D-LA1–D-LA6 approved by the Lead Software Architect. This record applies to the producer-facing pathway defined by [ADR 0008](0008-diagnostic-reliability-and-autonomous-recovery.md).

| Decision | Approved commitment |
| --- | --- |
| D-LA1 | Exhaustive standard five-level severity and independent, explicit ROUTINE or IMPORTANT classification. Producers classify according to approved event semantics. The logger cannot infer reliability or silently downgrade it. |
| D-LA2 | Distinguish submission outcomes and persistence evidence. Return an immutable, identity-bearing receipt only on genuine acceptance. Retain PENDING, DURABLE, PERSISTED, UNCERTAIN and LOST as distinct meanings. |
| D-LA3 | Use bounded asynchronous admission with no downstream persistence on the normal producer stack. Separate optional budgeted confirmation from submission. Diagnostic failures must preserve application outcomes, cleanup and process control. |
| D-LA4 | Generate UUIDv4 identity once at preparation. Preserve identity and occurrence information across handoffs and retries of the prepared record. Keep prepared content deeply immutable. |
| D-LA5 | Bound volatile admission by record count with configurable protected capacity for important records. Rejection is explicit and observable. Production sizing, byte/depth/stack budgets and performance requirements remain deferred. |
| D-LA6 | Migrate affected producers deliberately. Keep applicable legacy and Groups A–E invariants and distinguish the synchronous sink's established result from hardened admission. Record red/green evidence and test evolution. |

## Rationale and boundaries

A separate producer method and admission collaborator prevent a legacy synchronous sink from silently satisfying the hardened contract. Admission transfers record ownership promptly and releases the producer from downstream latency. Reusing the established sanitization and structured field processing preserves diagnostic value and confidentiality across both paths.

An explicit routine threshold uses the established severity selection without applying it to important observations. A finite reserve limits routine occupancy without segregating important records from available shared capacity. Volatile admission is meaningful but insufficient during process loss. A per-record, opt-in passive evidence channel allows a destination collaborator to report an outcome independently. A waiting producer never invokes that collaborator or starts a timeout worker. The channel is not a durable receipt registry.

[ADR 0001](0001-operational-logging.md) continues to describe the legacy sink path. Its DELIVERED result still means a sink call returned successfully. Unavailable production bootstrap and accepted blob and security outcomes are preserved. The [Group L-A work package](../work-packages/operational-logging-group-la.md) provides the contract, supported migration and verification boundaries. Event promotion beyond existing best-effort behavior, the journal, delivery, health and policy integration remain subject to the [decision register](../reliability-decisions.md).
