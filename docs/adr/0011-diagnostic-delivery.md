# ADR 0011 — Diagnostic delivery and reconciliation

Status — D-LC1–D-LC10 architect-approved. Only [L-C1](../work-packages/diagnostic-delivery-group-lc.md) is authorized for implementation here. L-C2, L-C3 and L-C4 are approved design partitions with implementation deferred.

| Decision | Approved contract | Work package boundary |
| --- | --- | --- |
| D-LC1 | Inject a backend-independent destination with bounded immutable batches, operation deadlines, stable identities, idempotence, conflict detection and individually verified outcomes. | L-C1 contract and synchronous execution. |
| D-LC2 | One dedicated journal coordinator owns SQLite, admission handoff, publication and retirement. One destination executor owns downstream I/O. Immutable messages pass through one bounded request and one bounded outcome mailbox using standard thread-safe primitives. One attempt is outstanding. The coordinator never waits for destination I/O and no application lock spans I/O. Load and faults never spawn extra workers. | L-C1 separates ownership-compatible operations. L-C2 implements concurrency and mailboxes. |
| D-LC3 | IMPORTANT is journal-first and recoverable following commitment. ROUTINE bypasses the journal, is best effort, and distinguishes discard from uncertainty. | L-C1 routing and outcomes. |
| D-LC4 | At-least-once replay uses the same immutable record and new attempt ID. Identical committed content is confirmed idempotently. The journal retains responsibility until verified retirement. No distributed transactions or separate lookup requirement. | L-C1 explicit replay. L-C3 automates scheduling. |
| D-LC5 | Event-driven idle behavior, opportunistic batching, bounded coordinator epochs, retirement progress, weighted class fairness, pacing and one outstanding batch. | Documented here. L-C3 implements scheduling. |
| D-LC6 | Independent journal/destination capped exponential retry with configurable times, bounded jitter, monotonic time and injected time/randomness. Reset on proven recovery. Preserve recoverable important records without arbitrary retry ceilings. Surface permanent conflicts and corruption. Destination backoff must not delay journal retention. | L-C1 failure boundaries. L-C3 timers and automatic retry. |
| D-LC7 | One bounded important staging batch, one bounded attempt including retirement responsibility, explicit handoffs, current identity-matched evidence and bounded receipt references. | L-C1 synchronous mechanics. |
| D-LC8 | Explicit worker start, stop request, bounded waiting and accurate incomplete-termination reporting. No implicit start, worker killing or extra worker on timeout. Each owner cleans its resources. | Construction remains inert in L-C1. Worker mechanics belong to L-C2 and lifecycle qualification to L-C4. Application-wide orchestration is separate. |
| D-LC9 | Bounded read-only accounting covering required delivery transitions and failures, without a general health interface. | L-C1 accounting. Watchdog interpretation is separate. |
| D-LC10 | A component retaining, transporting or persisting diagnostics must have independently observable, bounded, confidentiality-safe failure reporting. No diagnostic recursion or automatic repair. | L-C1 local failure observations. Applies to the journal, coordinator, executor and future destination. |

## Scheduling direction and qualification

The future coordinator epoch processes available downstream outcomes and eligible retirement, retains a bounded new important batch, selects an eligible downstream batch, and services or discards routine work according to policy. It repeats only while actionable work exists and otherwise waits for an event or deadline. While healthy, service up to a configured number of consecutive important batches before offering a routine batch when routine is waiting. Unused opportunities transfer immediately. Routine traffic cannot indefinitely starve important work, and retirement keeps progressing under new arrivals.

Demand may shift between prolonged idle time, multi-robot bursts, semester deadlines and potential SocRASTIC integration. Batch sizes, timing, fairness weights and throughput require evidence and approval. L-C4 qualifies integrated lifecycle, contention, restart, and failure behavior with a persistent synthetic destination. It does not select systemd, physical deployment, watchdog, or recovery policy.
