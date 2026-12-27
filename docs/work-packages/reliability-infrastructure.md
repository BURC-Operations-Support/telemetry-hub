# Observability, reliability and recovery work packages

[ADR 0008](../adr/0008-diagnostic-reliability-and-autonomous-recovery.md) defines the reliability direction. [ADR 0013](../adr/0013-recovery-authority-and-disaster-recoverability.md) records approved recovery and backup requirements. The [invariants](../reliability-invariants.md) constrain acceptance, and the [decision register](../reliability-decisions.md) tracks unresolved choices.

## Implementation sequence

The first three workstreams are accepted within their stated scope. Component acceptance is separate from production activation, concrete backend qualification where outstanding, and system-wide deployment guarantees. R-0 records dependencies for stages 4–11. Later integration and deployment sequencing may be refined by the architect as prerequisites become clearer.

| Order and workstream | Status and dependency or handoff |
| --- | --- |
| 1. [Blob-storage infrastructure](blob-storage.md) | Groups A–E accepted within their component and contract scope. Concrete backend and deployment qualification remain subject to their own work packages. |
| 2. [Operational diagnostic logger](operational-logging.md) | L-A through L-C4 accepted. [Independent journal](diagnostic-journal-group-lb.md) and [delivery and reconciliation](diagnostic-delivery-group-lc.md) retain their operational contracts. Real destination and production composition remain separate. |
| 3. [Centralized watchdog](watchdog.md) | W-A through W-C accepted at component level. Includes [logger integration and safe consumer interpretation](watchdog-logger-integration.md). Production activation and future backend observations remain open. |
| 4. [Audit and transaction provenance](#audit-and-transaction-provenance) | Define authoritative semantics and independent availability needs before physical persistence. Apply REL-10, RD-08 and D-R7. |
| 5. [PostgreSQL client](postgresql.md) | Qualify owner-local lifecycle, transactions, reconciliation and passive evidence on disposable resources. Use applicable audit semantics and preserve failure independence under REL-01 and REL-02 and RD-09. |
| 6. [Relational data architecture](#relational-data-architecture) | Architect-led logical relationships and authoritative boundaries informed by audit, provenance and client contracts. Physical schema and persistence choices require separate approval. |
| 7. [Recovery policy and authority](../adr/0013-recovery-authority-and-disaster-recoverability.md#d-r8--deferred-implementation-boundary) | Proceed after stages 4–6, using watchdog evidence, owner-local mechanisms and resource identities. Qualify authorized decisions with substituted execution. Address RD-07. |
| 8. Cross-store persistence integration | Integrate approved relational, blob, delivery, audit and provenance contracts. Verify confirmed and uncertain outcomes, idempotence and reconciliation across stores under D-R13. |
| 9. [External API and durable ingress spool](../architecture.md#external-telemetry-ingress-and-client-sdk) | Integrate authoritative operation and bounded fallback with explicit acceptance and commitment semantics. Spool technology and detailed policies require approval. |
| 10. [Backup and disaster recovery implementation and qualification](../adr/0013-recovery-authority-and-disaster-recoverability.md#backup-and-disaster-recovery) | Qualify generation publication, independent failure domains, isolated restoration and cross-store reconciliation under D-R9–D-R13 and RD-10. |
| 11. [Production composition and deployment](distributed-infrastructure.md) | Qualify actual topology, lifecycle, shutdown, supervision, failure independence, operational escalation and recovery claims. |

Recovery policy follows audit, the PostgreSQL client and relational architecture because it needs their evidence and correctness semantics. PostgreSQL availability is not a runtime prerequisite for safe recovery decisions. Backup, integrity and recovery constraints shape earlier work even though implementation follows later. See [D-R5](../adr/0013-recovery-authority-and-disaster-recoverability.md#d-r5--scope-aware-intervention-accounting) and [D-R8](../adr/0013-recovery-authority-and-disaster-recoverability.md#d-r8--deferred-implementation-boundary).

Verification must use approved contracts and synthetic or disposable resources. Characterize representative workloads and deployment conditions before setting operational bounds or claiming physical failure guarantees.

## Intervening workstream handoffs

### Audit and transaction provenance

Define stable transaction and intervention identities, actor and authorization evidence, consequential outcomes, cross-store publication and commitment, and uncertainty reconciliation. Support historical intervention accounting, integrity restoration and promotion evidence, and backup recovery-point correlation. Keep authoritative records distinct from operational diagnostics. Identify evidence that must remain independently available to safely authorize action during resource failure. Audit persistence architecture and guarantees remain open under RD-08. See [internal auditability](../architecture.md#internal-auditability) and [D-R7](../adr/0013-recovery-authority-and-disaster-recoverability.md#d-r7--recovery-accountability-and-provenance).

### PostgreSQL client

Design strict resource ownership, owner-local recovery and observable progress, explicit commitment outcomes, uncertain commitment reconciliation, idempotent semantics and decision-relevant watchdog evidence. Preserve the authority boundary with future centralized intervention. Maintain compatibility with native or managed backup and recovery. The [PostgreSQL work package](postgresql.md) owns the client handoff.

### Relational data architecture

Define logical authority and relationships for telemetry, blob metadata, transaction manifests, audit and provenance, internal health and intervention history, resource and application instance identities, cross-store reconciliation and backup recovery-point correlation. Distinguish source evidence from projections and commitment from receipt. The lead architect retains physical schema design.

## Optional future extension

A lightweight Telemetry Hub Model Context Protocol (MCP) server is a nonbinding learning and portfolio proposal outside the core deployment critical path. A possible initial scope is a read-only adapter over existing authenticated and bounded query contracts for robot telemetry, live and historical health, diagnostics, recovery history, transaction provenance and correlated incident timelines. It grants no agent-initiated recovery, arbitrary SQL or shell execution, or unrestricted data access. SDK, transport, tool inventory and deployment topology remain open.
