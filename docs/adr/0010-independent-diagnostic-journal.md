# ADR 0010 — Group L-B independent diagnostic journal

Status — D-LB1–D-LB10 approved by the Lead Software Architect. The [Group L-B work package](../work-packages/diagnostic-journal-group-lb.md) defines the interface and qualification.

| Decision | Approved commitment |
| --- | --- |
| D-LB1 | Use embedded SQLite through the standard library. Verify WAL and FULL for durable transactions. |
| D-LB2 | One composition-owned journal and designated writer. Explicit location, provisioning, resource identity, reopening and cleanup. Physical deployment remains open. |
| D-LB3 | Persist IMPORTANT operational diagnostics exclusively. ROUTINE observations, audit and transaction provenance have separate pathways. |
| D-LB4 | Preserve the immutable L-A record in deterministic versioned UTF-8 JSON. Verify SHA-256 payload integrity, identity and representation before presenting records. Idempotent exact repeats preserve identity and local sequence. |
| D-LB5 | Retain individual records and bounded batches atomically. Only confirmed commit qualifies for durable evidence. Reconcile uncertain attempts by exact record inspection at the intended resource. |
| D-LB6 | Retain the L-A statuses while independently carrying historical journal commitment and retirement evidence. Keep the passive, bounded confirmation channel. |
| D-LB7 | Verify pending entries and enumerate bounded pages without removal. Retire only with matched downstream confirmation. Reclaim logical capacity without permanent tombstones. |
| D-LB8 | Explicitly configure logical record and byte limits and transaction batch size. Maintain transactional accounting and validate it on reopening. No silent eviction or physical quota claim. |
| D-LB9 | Distinguish content corruption, structural failure and unavailability. Preserve resources and refuse unsafe actions. Report safe failures without recursive logging. |
| D-LB10 | Keep external telemetry ingress, bulk payload retention and the future client SDK separate. See [external telemetry ingress](../architecture.md#external-telemetry-ingress-and-client-sdk). |

SQLite supplies transactions, atomic row and capacity updates and crash recovery without adding another service. Its schema is internal journal infrastructure. The authoritative PostgreSQL data architecture still owns its separately approved semantics. Polars/Parquet can serve analytical workloads but do not provide this queue's required atomic per-identity admission, batch rollback and confirmation-based retirement without a separate transactional mechanism.

The current journal qualifies host-local software process interruption on disposable resources. WAL relies on local shared-memory and filesystem locking semantics. Acknowledged durability requires the storage stack to honor synchronization. Reboot, sudden power loss, deployment media and resource policies remain subject to [independent qualification](../reliability-decisions.md). No downstream worker, real deployment wiring, schema for authoritative records or physical topology is approved here.


L-C4 closes two journal recovery defects. Logical `CAPACITY` identifies the exceeded configured record-count and/or payload-byte dimensions. SQLite `SQLITE_FULL` reports physical `STORAGE_FULL`, which is eligible for journal-side backoff. A SQLite representation limit reports `RECORD_TOO_LARGE` and requires explicit review. Failed rollback invalidates the open handle and reports uncertain transaction state. The owner reopens the same independently identified resource and reconciles matching content before replay. Successful rollback after an ordinary storage refusal permits retry on the existing usable handle. See the [journal failure boundary](../work-packages/diagnostic-journal-group-lb.md#failure-classification-and-connection-recovery).
