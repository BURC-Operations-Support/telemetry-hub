# Group L-C — Diagnostic delivery and reconciliation

[ADR 0011](../adr/0011-diagnostic-delivery.md) is authoritative for D-LC1–D-LC10. The sequential work packages isolate synchronous correctness, concurrency, scheduling and integrated behavior.

| Package | Scope and status |
| --- | --- |
| L-C1 | Implement explicitly invoked retention, request preparation, destination-only execution, outcome application and retirement reconciliation. Verify logical correctness and preserved L-A/L-B guarantees. |
| L-C2 | Deferred. Compose the synchronous operations into one journal coordinator and one destination executor with bounded immutable request and outcome mailboxes. Implement explicit start, stop request and bounded termination waiting without implying timed-out workers stopped. |
| L-C3 | Deferred. Implement event-driven epochs, fairness, pacing, independent retry state and overload behavior under the approved policy. |
| L-C4 | Deferred. Qualify lifecycle, restart, competing conditions and fault integration with a persistent synthetic destination. Application orchestration and physical deployment remain separate. |

## L-C1 public contracts and example

`DiagnosticDestination.persist(DeliveryRequest) -> DeliveryOutcome` has no storage driver dependency. The request carries a fresh UUIDv4 attempt identity, an immutable tuple of original L-A records without duplicate identities, and an absolute finite deadline in the executor's monotonic time domain. The composing owner injects consistent staging, journal page/batch and destination batch bounds. The coordinator and executor enforce their own configured bounds. Empty requests skip destination I/O. An expired request fails before destination invocation. A destination must enforce the deadline of I/O it starts. L-C1 performs no timeouts around running I/O and cannot cancel a hung dependency.

Return one `RecordOutcome` per reported identity. CONFIRMED carries the actual authoritative committed prepared record, including when an exact prior commit is found. TRANSIENT_FAILURE means definite failure of the attempt. UNCERTAIN means commitment cannot be established. CONFLICT means the existing identity has different content. A destination is responsible for actual durable commitment and confirming equivalent content. A record UUID or successful call alone is insufficient. The coordinator compares all evidence against the exact submitted record, including structured value types. Missing results are unconfirmed and tracked as uncertainty. Requests do not require batch atomicity at the destination.

This example uses only explicit calls. Each dependency is acquired by its owner before construction.

```python
from time import monotonic

from telemetryhub.infrastructure.diagnostic_delivery import DeliveryCoordinator, DestinationExecutor

coordinator = DeliveryCoordinator(
    admission=admission,
    journal=borrow_intended_journal,
    staging_limit=staging_limit,
    delivery_limit=delivery_limit,
)
executor = DestinationExecutor(destination, limit=delivery_limit)

coordinator.acquire_important()
coordinator.retain_staged()
request = coordinator.prepare_important(deadline=monotonic() + operation_budget)
if request is not None:
    outcome = executor.execute(request)
    coordinator.apply_outcome(outcome)
```

## Ownership, staging and replay

```mermaid
flowchart LR
    Producer -->|submit| Admission["L-A volatile admission"]
    Admission -->|important handoff| Staging["One important staging batch"]
    Staging -->|verified commit| Journal["L-B journal"]
    Admission -->|routine handoff| Attempt["One outstanding attempt"]
    Journal -->|verified page| Attempt
    Attempt -->|immutable request| Executor["Destination-only executor"]
    Executor -->|immutable report| Coordinator["Coordinator validation"]
    Coordinator -->|confirmed retirement only| Journal
```

- The L-A FIFO alone cannot hand off one class without temporarily owning records of the other class. `VolatileAdmission.take(reliability=...)` is the minimal consumer-side extension. Existing unfiltered calls and thread-safe producer admission remain intact. Class selection preserves FIFO within the class and performs no I/O while holding the admission lock.
- A single synchronous caller owns coordinator operations. Important staging acquires only when empty. Only verified journal retention releases an entry and publishes DURABLE. Ordinary failure or capacity rejection leaves staged content and identity intact. An uncertain batch is inspected by identity and exact content before retry or release, including inspection of every staged record before release of verified members. Reliably absent records may retry. A known content conflict freezes unresolved staging for later authorized intervention. No autonomous repair or new staging occurs.
- The accepted L-B interface does not own resource reopening and an uncertain commit can disable its existing handle. L-C1 borrows a `DiagnosticJournal` through a supplied callable. The owner explicitly closes and reopens the same independently verified resource, then supplies it to subsequent operations. The callable only lends the current handle and performs no acquisition. Exclusive access and stable resource identity are composition preconditions. No journal interface, SQLite connection ownership or retirement semantics are redefined.
- Important delivery selects a bounded validated page from the journal. A record whose pending row is needed to resolve staging cannot be retired first. The coordinator excludes exact staged records, and excludes staged identities while their reconciliation is uncertain. The owner may choose a later local cursor to examine unrelated entries. A previously retained record with a definite content conflict can still be delivered as its genuine original. The caller uses safe issue identities to plan later replay. No permanent conflict registry or selection policy is installed.
- `prepare_important` and `prepare_routine` are explicit class choices. Routine entries bypass the journal. They retain their publisher references only for the attempt. Confirmed routine persistence publishes PERSISTED without journal facts. Uncertain routine outcomes publish UNCERTAIN and release ownership. Definite refusal and conflict release best-effort ownership and count discard. Discard accounting supplies no claim of globally proven loss.
- Unconfirmed important outcomes retain journal ownership and can be replayed with the original record and a fresh attempt ID. Confirmed downstream proof makes only that identity eligible for retirement. Repeated delivery is idempotent at the destination. No attempt registry, journal mirror, secondary retirement queue or autonomous work exists.

## Outcome and retirement boundaries

Preparation owns bounded records and never invokes the destination. The executor borrows only its destination and clock. It returns bounded messages without modifying admission, journal, staging, retirement or acknowledgements. Only coordinator-side application verifies attempt identity, record membership, duplicate reports, supported classifications and exact committed content before applying any outcome. A stale or unmatched message has no effect on the active attempt. A malformed matching message resolves the whole attempt as uncertain, with no partial application. The explicit owner can abandon an unanswered attempt as uncertain when it owns resolution of that attempt. Reapplying a resolved response cannot count, retire or publish twice.

The coordinator verifies the exact retained record before invoking authorized L-B retirement. A confirmed deletion establishes retirement evidence and frees logical capacity. Failure or an unknown return retains downstream persistence responsibility in the same outstanding batch. The coordinator continues independent staging operations where safe. `reconcile_retirement` verifies current journal state and retries retirement of an exact present record without writing to the destination again. Reliable absence reconciles retirement only when the same exclusive owner previously invoked authorized retirement for that verified identity against the same intended journal. Before that authorized attempt, absence alone proves no retirement and leaves responsibility unresolved. A resource that cannot be inspected leaves the decision unresolved.

Important receipt references are released on durable journal handoff. A historical producer receipt can remain DURABLE when the destination later confirms or retirement succeeds. Journal recovery does not depend on a producer receipt. The outstanding batch owns confirmed downstream evidence even when retirement fails. It does not claim reclaimed space until verified. No new attempt proceeds while unresolved retirement is held. Restart relies on journal retention and idempotent replay, with integrated qualification deferred to L-C4.

`state()` reports immutable bounded snapshots with staged IDs, current attempt ID/size, unresolved retirement IDs, current and latest safe failure labels, latest bounded per-record issues and fixed-cardinality counters. Journal and downstream confirmation metrics count resolved local handoff/evidence observations. They are not cumulative counts of unique authoritative inserts, because L-B and destination contracts also confirm already-present content. Retirement counts confirmed closures of armed local retirement responsibility. A repeated resolved outcome adds only an invalid/stale observation. Failure counters count failed operations or individual results as applicable. Acknowledgement publication failure is observable and cannot reverse durable ownership. These observations contain no record payloads or raw exception text and never invoke operational logging. They define no watchdog health thresholds.

## L-C1 verification mapping

All named cases run in `tests/test_diagnostic_delivery.py`. The acceptance test uses the existing owned process supervisor for real journal and potentially blocking collaborator calls. A synthetic destination has independently inspectable committed records. The destination is not a production adapter. Tests deliberately exercise logical boundaries only.

| Family | Owned case and oracle |
| --- | --- |
| LC1-01 | `test_lc1_import_safety_and_inert_construction`, `contracts` and `healthy` cover imports, inert construction, destination substitution and execution isolation. |
| LC1-02 | `contracts` and `healthy` verify immutable messages, valid deadlines, duplicate rejection, attempt IDs, bounds and one outstanding batch. |
| LC1-03–04 | `healthy` verifies ordered real handoffs, journal-first important route, complete committed content and verified retirement. `routine` verifies direct delivery. |
| LC1-05–06 | `staging-and-capacity` verifies bounded retry, no acquisition while blocked, independent retirement and reclaimed capacity. `real-staging-conflict` confirms preservation of a genuine conflict. |
| LC1-07 | `journal-uncertainty` commits using SQLite and simulates a lost return, verifies all relevant inspections, and keeps reconciliation evidence available until ownership resolves. |
| LC1-08 | `idempotent-replay` persists genuine synthetic state before timing out and then replays the same record through a new attempt. `partial` includes conflicting destination content. |
| LC1-09 | `partial` confirms only the successful row is retired and missing, failed, uncertain and conflicting records remain. |
| LC1-10 | `malformed` verifies whole-response safety across stale, duplicate, unknown, invalid classification and invalid content evidence. |
| LC1-11 | `retirement` distinguishes failed and unacknowledged real retirement, unavailable inspection and unproven absence while independent staging remains possible. No downstream replay is used for local retry. |
| LC1-12 | `routine` verifies successful, definitely failed, uncertain and conflicted terminal outcomes and unchanged journal usage. |
| LC1-13 | `bounded` verifies repeated real ownership transfers with weak references. `staging-and-capacity` and `retirement` verify held work bounds. |
| LC1-14 | `idempotent-replay`, `malformed`, `retirement` and `staging-and-capacity` exercise isolated nonrecursive reporting without exception payload leakage. |
| LC1-15 | Existing L-A, L-B, legacy logger, supervisor, storage A–E, configuration and bootstrap suites. |
