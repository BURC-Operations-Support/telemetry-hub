# Reliability invariants

[ADR 0008](adr/0008-diagnostic-reliability-and-autonomous-recovery.md) approves the target requirements below. [ADR 0013](adr/0013-recovery-authority-and-disaster-recoverability.md) adds the approved recovery and disaster recoverability requirements. These requirements govern future design and acceptance. The [foundation contract](work-packages/operational-logging.md) describes current behavior. The [decision register](reliability-decisions.md) owns unresolved policy and implementation choices.

## REL-01 — Dependency direction and ownership

Application subsystems consume injected abstract dependencies. Implementations must avoid internals of unrelated subsystems. The composition root constructs dependencies, acquires and owns resources, and manages lifecycle and ordered release. Configuration and credentials remain explicit and appropriately separated. PostgreSQL is a future persistence mechanism. Logical meanings of operational diagnostics, health observations, audit and transaction provenance belong to their application-facing contracts.

The composition graph must explicitly prevent circular **operational** dependencies. A logging persistence path must never recursively invoke the same operational logger or the same failing PostgreSQL client that generated the original diagnostic event, including indirectly through callbacks, error reporting or fallback. Interface substitution alone cannot guarantee this. Loss of PostgreSQL must leave an independent path to retain designated diagnostics within the approved fault model.

## REL-02 — Producer isolation

Operational logging failure must preserve the authoritative result of otherwise functioning application operations. An ordinary diagnostic failure must never replace an original application exception, security denial or transaction failure. Downstream persistence must not subject a producer to unrestricted waiting. Preserve process-control and shutdown semantics. This requirement neither establishes hard real-time guarantees nor promises progress under arbitrary process-wide failures. Admission and shutdown bounds are subject to approval.

## REL-03 — Reliability classes and acknowledgements

Routine operational observations may use best-effort delivery. Important operational observations require stronger durability and recovery guarantees. Authoritative audit and transaction provenance records have separate architect-owned semantics. Severity expresses diagnostic significance and does not determine required reliability.

Distinguish volatile acceptance, independent durable journal retention, confirmed downstream persistence, rejection or failure, and uncertain outcomes. These are logical states or outcomes. [Group L-A](work-packages/operational-logging-group-la.md) defines the producer and volatile handoff interfaces. [Group L-B](work-packages/diagnostic-journal-group-lb.md) and [L-C](work-packages/diagnostic-delivery-group-lc.md) define retention and verified downstream delivery. Deployment guarantees remain separate. Loss or uncertainty concerning important diagnostics must not be treated as successful durable persistence.

## REL-04 — Independent durable journal

Records requiring durable retention must be retained in an independent nonvolatile journal before downstream delivery. The journal must operate independently of PostgreSQL availability and bound its volatile and persistent resource usage. Under the approved hardware and storage fault model, acknowledged durable records must be recoverable after process termination, reboot and sudden power loss. Qualification for one interruption class is insufficient evidence for the others.

Verify journal integrity and detect and handle incomplete or corrupt records under the approved policy. Preserve the distinction between volatile acceptance and durable acknowledgement during recovery. Destruction of persistent media or simultaneous loss of all persistence domains is outside any unconditional guarantee. The [accepted journal](work-packages/diagnostic-journal-group-lb.md) defines serialization and transaction behavior. Physical placement and deployment qualification remain open.

## REL-05 — Record meaning, identity and confidentiality

Give reliable diagnostics stable system-generated identity distinct from the event classification and correlation information. Keep prepared content immutable for persistence and preserve its identity and meaning across delivery, retry, restart and reconciliation. Retain appropriate foundational information, including machine-interpretable event classification, subsystem and execution instance identity, execution node where appropriate, software revision, correlation, occurrence timestamp and required reliability classification. These are conceptual information requirements. Exact schemas and time or ordering semantics remain open. Wall-clock time alone cannot establish causality across hosts.

Watchdog and recovery diagnostics should support reconstruction of relevant observations, health transitions, diagnoses, corrective actions, attempts and outcomes. Keep credentials, secrets, raw payloads and unsafe exception details out of diagnostic records, including journal and failure output. Preserve caller-reviewed safe information and established Group E field restrictions. See the [current confidentiality contract](work-packages/operational-logging.md#record-and-delivery).

## REL-06 — Delivery and reconciliation

Use at-least-once transport with idempotent downstream persistence. Preserve identity across retries and restarts. Retain pending records with an uncertain downstream commit outcome. Retire pending journal records only after confirmed downstream persistence. Reconcile automatically after downstream availability returns. Give the delivery service and its resources an explicit owner and define bounded shutdown. Recovery traffic must not indefinitely starve live telemetry ingestion or newly arriving important diagnostics. [ADR 0011](adr/0011-diagnostic-delivery.md) defines accepted delivery scheduling. Production service budgets remain open.

A subsystem retaining, transporting or persisting operational diagnostics must be able to communicate its own failures independently of the success of that same diagnostic pathway. Journal, delivery coordinator, destination executor and persistence adapters use bounded, confidentiality-safe observations without recursive diagnostic submission. See [D-LC10](adr/0011-diagnostic-delivery.md).

The journal owner must invalidate a connection whose rollback or commit outcome cannot be established, reopen the same verified resource, and reconcile exact retained content before retrying affected identities. Confirmation must remain distinguishable from retirement throughout recovery.

## REL-07 — Capacity and controlled degradation

Finite storage cannot retain an unbounded stream throughout an arbitrarily long destination outage without eventually rejecting records, blocking producers or terminating operations. Bound volatile and persistent capacity, differentiate routine and important observations, and reserve or otherwise protect capacity for designated important observations. Make admission failures explicit and observable. Make suppression, rejection and loss observable where resources permit. Degrade in a controlled manner and recover when conditions permit. Numeric limits, deadlines and service budgets require representative workloads and hardware characterization. This constraint does not authorize unrestricted producer waiting.

Logical record-count and payload-byte limits are distinct from a physical allocation refusal. Only configured logical refusal can establish that a staged batch exceeds configured empty-journal capacity. Retry recoverable storage exhaustion without evicting records or changing limits.

## REL-08 — Independent health and diagnostic uncertainty

One logical watchdog per application instance pulls facts from subsystem owners and independently assesses declared capabilities. Assessment must remain accessible during diagnostic failure. Distinguish observed facts, inferred conditions and confirmed diagnoses from unknown or insufficiently observable conditions. Treat missing, invalid, stale or contradictory evidence according to the decisions it can support. Use monotonic time and distinguish acquisition time from source evidence time. The [watchdog work package](work-packages/watchdog.md) defines the capability states and assessment contracts under [ADR 0012](adr/0012-watchdog-capability-assessment.md).

Preserve independently safe capabilities during dependency failure and retain recoverable work within configured resources. Require positive, capability-specific evidence for restoration. A current evidence gap must leave previously established consequential failure evidence unresolved until explicitly resolved in its scope. Keep historical evidence and watchdog lifecycle separate from current capability assessment. Consumers can use the [normal-use evidence check](work-packages/watchdog-logger-integration.md#safe-consumer-contract) to account for freshness, restrictions and unresolved evidence without transferring their operation authority. The watchdog has no corrective authority. [Future relational health history](architecture.md#internal-health-history) is independent of live publication.

## REL-09 — Authorized recovery and external supervision

Recovery policy selects corrective actions from observations, diagnosed conditions and approved operating policy. Recovery execution acts only through explicitly defined, authorized interfaces. Corrective actions must preserve security, data integrity, resource ownership and transaction invariants. Prevent uncontrolled restart loops and support human escalation. External supervision must cover conditions that disable the application process or its internal watchdog. Restarting Telemetry Hub may do nothing to recover an unavailable external dependency and can create additional disruption. Recovery decisions must account for that boundary. One logical recovery authority per instance coordinates with the resource owners. Use the least disruptive authorized intervention and maintain accounting independently of the failed resource when safety depends on it. Missing accounting cannot relax restrictions. Human authorization is required for consequential integrity restoration and authoritative promotion. [D-R1–D-R8](adr/0013-recovery-authority-and-disaster-recoverability.md#supervisory-recovery)

## REL-10 — Separate authoritative records

Attributable audit records describe actions, authority and outcomes under separately approved completeness, integrity and retention guarantees. Transaction provenance establishes the dependable history of authoritative data and transactions under separately approved transactional and durability semantics. Operational delivery provides neither guarantee. Approve logical semantics, persistence failure behavior and authoritative sources before integration. Consequential interventions require authoritative accounting and provenance distinct from diagnostic reporting. See [D-R7](adr/0013-recovery-authority-and-disaster-recoverability.md#d-r7--recovery-accountability-and-provenance).

## REL-11 — Integrity precedence and independent disaster recovery

Operational availability never takes precedence over authoritative data, recoverable work or evidence needed to establish integrity. A backup protects a failure domain only when the required independence is provisioned and qualified. Interrupted or unverified copying cannot displace a usable generation. Restore and reconcile affected stores against a justified authoritative recovery point while preserving legitimate surviving work and unresolved outcomes. [D-R9–D-R13](adr/0013-recovery-authority-and-disaster-recoverability.md#backup-and-disaster-recovery)
