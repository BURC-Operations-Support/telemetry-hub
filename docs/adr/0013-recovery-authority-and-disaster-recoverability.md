# ADR 0013 — Recovery authority and disaster recoverability

Status — D-R1–D-R13 are approved architectural requirements for subsequent work. Group R-0 records the baseline and dependency order. Implementation and unresolved choices remain subject to separate approval. This ADR refines the recovery direction in [ADR 0008](0008-diagnostic-reliability-and-autonomous-recovery.md) and preserves the independent watchdog in [ADR 0012](0012-watchdog-capability-assessment.md).

## Context

Maintenance is infrequent, workloads are intermittent, and resources are finite. An unavailable dependency should impair only the capabilities that need it. Safe work should continue and recoverable work should be retained within configured limits. Recovery requires evidence about what is safe to change, what has already been attempted, and what work can survive or be reconciled.

## Supervisory recovery

### D-R1 — Centralized recovery authority and strict separation of concerns

There is one logical centralized recovery authority per application instance. Subsystem owners retain their resources, correctness rules and ordinary local recovery, such as retry, reopening and reconciliation. The centralized policy decides whether intervention beyond local recovery is justified. It neither duplicates local algorithms nor takes ownership of their resources. Local recovery conveys no authority to intervene across the application or infrastructure.

The watchdog independently interprets factual observations. Policy uses those assessments and the relevant local recovery, transaction and intervention evidence. An authorized executor performs only the requested action within its granted scope and reports the outcome, including incomplete or uncertain execution. The resource owner and executor coordinate access and hand back factual progress and results. Fresh watchdog assessment and resource-specific verification establish the effect. Consequential integrity restoration and authoritative promotion require human authorization. External supervision covers failures that disable the application or watchdog and operates within its separately granted authority.

Keep feedback independent of the failed pathway. Ordinary local retry and observation must not require a successful central recovery decision or an audit write to a failed resource. Central policy must not require the failed resource to authorize intervention against itself. Missing safety evidence may restrict supervisory action while the subsystem continues safe local work.

### D-R2 — Progress-aware intervention hierarchy

Conceptual intervention categories, in increasing scope, are observation and waiting, ordinary local recovery, targeted resource remediation, component or subsystem restart, application restart through external supervision, host or infrastructure restart where separately authorized, and human escalation. The categories define neither a runtime enum nor a mandatory escalation sequence. Select the least disruptive authorized intervention reasonably supported by the evidence.

Consider local recovery activity, expected retry backoff and progress deadlines, meaningful progress, outstanding interventions, resource ownership, integrity risk and effects on independently safe capabilities. Meaningful local progress generally justifies waiting. An active flag alone cannot suppress intervention indefinitely. Supervisory patience must be bounded by later-approved thresholds based on actual resource behavior and operational requirements. Security breaches, repeated hardware degradation and consequential integrity incidents may justify immediate human escalation. Escalation conveys no destructive authority.

### D-R3 — Explicit recovery authorization and integrity precedence

Use explicitly authorized, allowlisted action contracts. Unknown or unregistered actions have no automatic authority. Restrict authorization in proportion to the risk of corruption, information loss or destruction of recoverable work or evidence. Resource-specific permitted actions, preconditions and safeguards require architectural approval.

Automatic recovery excludes arbitrary shell execution, unauthorized deletion of persistent records, replacement of a corrupted authoritative resource with an empty one, unauthorized rewriting of conflicting authoritative data, disabling authentication, authorization or integrity checks, destructive backup restoration, and unauthorized promotion of restored state.

### D-R4 — Local and centralized recovery coordination

Identify ownership and coordinate intervention within each affected resource or recovery domain. The initial policy must prevent conflicting centrally authorized interventions against the same resource. Coordinate with in-progress local recovery and consider the effect of shared dependencies on other resources and independently safe capabilities.

Candidate factual observations include activity and resource identity, whether recovery is in progress, start time, next expected progress or retry epoch, last meaningful progress, latest outcome and safety restrictions. Add observations only for a decision that needs them. Preserve ownership, synchronization and boundedness. This decision selects no generic dependency scheduler or new monitoring framework.

Illustrative scenarios include:

- A PostgreSQL client is making progress through expected retries or reconnecting during an outage. Central policy can observe while permitted work continues through independently safe paths. An application restart neither reconnects the failed server by itself nor justifies interrupting progress.
- A journal owner reopens an invalidated connection and reconciles uncertain writes. Supervisory policy coordinates with that owner before intervening against the resource. Reopening alone proves neither commitment nor integrity. Lack of advancement beyond an approved progress bound can justify a fresh intervention decision.
- An identity conflict or security incident calls for containment, evidence preservation and potentially direct human escalation. Restoring service or restarting an owner cannot remove the integrity finding without applicable evidence.

### D-R5 — Scope-aware intervention accounting

Ordinary recoverable dependency retry may continue indefinitely with bounded backoff. Disruptive supervisory actions require attempt budgets, cooldowns and escalation conditions. Account for the affected scope, which can be an individual operation, component instance, persistent logical resource, or host or physical infrastructure. Use stable resource identities where the history must survive application instances. A process restart cannot reset a budget for a failure scope that persists.

Consequential accounting must be independently available when needed to authorize action against a failed resource. PostgreSQL cannot be the sole runtime source of the budget required to recover PostgreSQL. External supervisor accounting and independently durable accounting are candidates. No storage technology is selected. Missing history must not relax intervention restrictions. Budget exhaustion may lead to escalation while safe degraded operation and retention of recoverable work continue. Numerical budgets, cooldowns and accounting retention remain open.

### D-R6 — Operational restoration versus integrity restoration

Distinguish corrective action execution, operational recovery and data integrity restoration. Successful action execution or restarting a process does not establish recovery. Operational recovery requires fresh, correctly scoped watchdog evidence supporting the capability. Elapsed time, vanished errors, unrelated success and stale observations are insufficient.

Consequential integrity restoration requires resource-specific verification, reconciliation evidence and authorized promotion where applicable. The watchdog may incorporate verified evidence in subsequent assessments. It has no authority to authorize destructive restoration or authoritative promotion.

### D-R7 — Recovery accountability and provenance

Authoritative audit and operational provenance must ultimately capture consequential decisions and interventions. Records must support recovery accounting, incident reconstruction and reconciliation. Preserve stable intervention identity, incident or correlation identity when applicable, affected resource and scope, triggering assessment and relevant evidence, authorization decision, policy rationale, requested intervention, attempt timing, execution outcome, subsequent recovery or integrity evidence and escalation outcome when applicable. These are conceptual information requirements. Ordinary diagnostic messages cannot supply authoritative intervention accounting by themselves.

### D-R8 — Deferred implementation boundary

Implement recovery policy only after audit and transaction provenance, the PostgreSQL client and relational data architecture establish the relevant prerequisites. Policy needs watchdog evidence, historical intervention evidence, transaction provenance, stable identities, actual local recovery mechanisms, integrity and persistence semantics, and facts about recoverable work. This is a design dependency, independent of PostgreSQL availability at runtime.

The future workstream must address typed actions and outcomes, explicit authorization, deterministic policy evaluation, local coordination, progress-aware waiting and escalation, scope-aware accounting, injected execution contracts and confirmation of operational or integrity recovery. Production executors, persistent accounting, autonomous recovery workers, external supervision integration and backup execution remain deferred. The [work-package roadmap](../work-packages/reliability-infrastructure.md) owns the sequence. This record adds no runtime interfaces.

## Backup and disaster recovery

### D-R9 — Deployment-independent backup strategy

For self-managed PostgreSQL, prefer native consistent backups, periodic base backups and archived write-ahead log (WAL) information for point-in-time recovery. Managed backups and recovery may satisfy equivalent requirements. Account for PostgreSQL, blob storage and other relevant persistence resources. A consistent online database backup does not establish cross-store consistency.

Support independently provisioned destinations, including separate physical HDDs, separate hosts, remote storage, cloud storage and managed database backups. Tools, scheduling, storage backends, vendors and topology remain open. Ordinary online database backups need not force API journaling. Maintenance, contention, consistency constraints or actual persistence unavailability may justify authorized degraded operation.

### D-R10 — Human-authorized integrity restoration

Consequential backup restoration, authoritative rollback and promotion require explicit human authorization. The conceptual sequence is:

1. Contain unsafe operations.
2. Preserve affected resources and relevant evidence.
3. Select a justified recovery point.
4. Restore in isolation where practicable.
5. Verify restored resource integrity.
6. Reconcile legitimate subsequent work.
7. Obtain explicit authorization for authoritative promotion.
8. Reestablish capability availability with applicable evidence.
9. Resume appropriate normal operation and replay retained work.

Preserve damaged authoritative resources and surviving post-backup data against automatic overwrite or deletion. A database rollback alone cannot establish whole-system consistency. Security incidents may require additional containment and verification before resumption.

### D-R11 — Integrity precedence

**Restoration of operational availability must never take precedence over preservation of authoritative data, recoverable work or evidence necessary to establish integrity.**

Preserve independently safe functionality. When authoritative persistence cannot be trusted, the API should retain eligible work through its separate, bounded durable ingress spool where authorized and safe. Preserve the distinction between uncertain commitment, data loss, durable acceptance and authoritative persistence. Ordinary operational recovery is separate from disaster recovery and consequential integrity restoration.

### D-R12 — Failure-domain independence

A backup must not be represented as protection against a failure domain it shares with the primary. Two paths on one drive share drive failure. Separate drives in one host can still share host, controller, power, administrative and security failures. Qualify actual physical and operational independence through provisioning and evidence. Explicitly configure backup destinations and affected resource identities.

Keep physical layout, vendor, transport and hardware access outside core application semantics. Existing BURC hardware with separate HDDs and professionally managed or sponsored cloud infrastructure are possible deployments. The application shall not require direct drive diagnostics, hardware telemetry, or a host environment beyond declared runtime requirements. Future factual hardware observations, such as storage degradation, I/O failure, capacity or environmental conditions, must be optional, injected and tied to decisions. Their absence must not prevent normal operation where equivalent responsibilities are managed externally. Repeated hardware degradation can justify direct human escalation.

### D-R13 — Cross-store recoverability

Establish logical consistency across the affected authoritative relational state, immutable blobs, relational blob metadata, manifests and provenance, ingress retention, diagnostic journal, recovery accounting, health history, and backup generation and verification evidence. A PostgreSQL restore alone is insufficient when other affected resources need reconciliation.

Surviving resources may have different recovery horizons. Preserve legitimate later data and reconcile against the selected authoritative recovery point. Avoid indiscriminate physical rollback to a common timestamp. Use stable identities, immutable content, hashes, idempotency and authoritative transaction evidence. Blob existence cannot establish associated commitment. Missing relational metadata after restore cannot establish that a surviving blob is invalid or can be deleted. Preserve unresolved conflicts and uncertain outcomes for reconciliation. Claim only the atomicity actually supported by the stores and their approved coordination.

### Backup generations

Record stable generation identity, source resource identity, recovery position or consistency boundary, manifest and verification evidence, compatibility information, independent destination identity, and completion and publication semantics. Establish retention and reclamation rules. Physical copying is separate from atomic publication of a completed generation. Interrupted or unverified copies cannot displace the last known usable generation. Only appropriately verified generations are eligible restoration candidates. Verification of copying or checksums does not qualify operational restoration. Preserve required coverage when reclaiming older generations.

### Operational durability and disaster recoverability

Operational durability covers accepted work across declared ordinary interruptions and dependency failures. Disaster recoverability covers primary resource loss or corruption under independently established recovery guarantees. The diagnostic journal and ingress spool provide operational retention within their own fault models. Neither is inherently a disaster recovery backup. Verified downstream persistence still permits journal retirement under the accepted operational contract.

Restoring authoritative state to a point before a previously committed and retired record can expose a recovery gap. Complete applicable WAL archives and a justified recovery point can cover some relational state, with separate protection required for blobs and independent journal state. The persistence design must address independent blob protection, previously retired records, archived transaction evidence, surviving journal entries, idempotent replay, uncertain outcomes and legitimate post-backup operations. This ADR adds no acknowledgement state or synchronous per-request backup requirement. Catastrophic data-loss guarantees depend on qualified independent protection.

## Alternatives and consequences

Duplicating local repair in a central controller would compete for resource ownership. Restart-first intervention risks discarding progress and disrupting unrelated capabilities. Using only the failed database for intervention accounting makes safe decisions unavailable when needed. Restoring the database alone or rolling every store back together can discard valid surviving work and obscure uncertain commitments.

D-R1–D-R13 constrain [intervening work packages](../work-packages/reliability-infrastructure.md#intervening-workstream-handoffs) now. The [decision register](../reliability-decisions.md#open-recovery-backup-and-deployment-decisions) records unresolved parameters and mechanisms. Existing logger, blob, watchdog and ingress contracts retain their approved meanings.
