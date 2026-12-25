# Group L-C — Diagnostic delivery and reconciliation

[ADR 0011](../adr/0011-diagnostic-delivery.md) is authoritative for D-LC1–D-LC10. The sequential work packages isolate synchronous correctness, concurrency, scheduling and integrated behavior.

| Package | Scope and status |
| --- | --- |
| L-C1 | Implement explicitly invoked retention, request preparation, destination-only execution, outcome application and retirement reconciliation. Verify logical correctness and preserved L-A/L-B guarantees. |
| L-C2 | Implemented. Dedicated journal and destination workers compose the synchronous operations through single-slot immutable mailboxes. Explicit start, stop request and bounded termination waiting report incomplete termination. L-C2.0 closes the routine discard acknowledgement gap. |
| L-C3 | Implemented. Event-driven epochs schedule existing delivery operations with bounded weighted dispatch, independent retry, pacing and capacity recovery. See [L-C3 scheduling](#l-c3-scheduling). |
| L-C4 | Complete at component scope. Correct journal allocation and invalidation recovery and verify interruption, idempotent restart, retirement, combined faults and bounded lifecycle with independent persistent test resources. Production integration and physical durability remain separate. |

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
- `prepare_important` and `prepare_routine` are explicit class choices. Routine entries bypass the journal. They retain their publisher references only for the attempt. Confirmed routine persistence publishes PERSISTED without journal facts. Uncertain routine outcomes publish UNCERTAIN and release ownership. Definite failure with no remaining routine ownership publishes LOST before publisher release. The executor can establish definite expiry only before destination invocation. An authoritative conflict rules out persistence of the submitted exact content under that identity and releases ownership with LOST. Omitted, malformed and unknown-commit results remain UNCERTAIN. Repeated responses cannot update unrelated receipts or repeat discard accounting. Routine observations never carry journal commitment or retirement.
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


## L-C2 execution and lifecycle

`DeliveryWorkers` takes existing L-A admission, explicit staging and delivery bounds, an owner-local journal context-manager factory, and an owner-local destination context-manager factory. The caller supplies the journal factory with the established resource path and expected identity. Each invocation reopens the intended L-B resource. Construction is inert. The coordinator owns every journal call and the SQLite resource from open through close. The destination worker borrows only its injected destination and executor clock. The producer submits through the existing logger and admission. Successful admission signals an independent wake event after releasing its queue lock.

```mermaid
flowchart LR
    Producer -->|volatile submit| Admission["L-A admission"]
    Admission -->|accepted work wake| A["Coordinator worker"]
    A -->|exclusive open, retain, reconcile, retire, close| J["L-B SQLite"]
    A -->|immutable request| R["Request mailbox · 1"]
    R --> B["Destination worker"]
    B -->|exclusive persist| D["Injected destination"]
    B -->|immutable outcome| O["Outcome mailbox · 1"]
    O --> A
```

- `start()` makes one start decision per instance, even across competing callers. It does not certify resource readiness. `offer_delivery(reliability, deadline=..., after=0)` authorizes one explicit selection. Only important selection accepts a nonzero journal cursor. Each request uses the same absolute monotonic deadline as its executor. Another offer requires the previous attempt and its retirement responsibility to close. An empty selection invokes no destination.
- One worker pass applies an available outcome, provides one bounded staging-retention opportunity and handles at most one explicit offer or unpublished request. Successful important retention wakes another pass when important backlog exists. A failed staged or retirement operation awaits `retry_journal()`. Its optional `reopen=True` first closes the old handle and reopens the same verified resource in the same owning thread. Only the caller authorizes a new downstream attempt. No timers, fairness policy or automatic destination replay run.
- A full request mailbox keeps the prepared request within the coordinator's single attempt. A full outcome mailbox keeps the immutable unsent outcome inside the destination worker. Consumption wakes the sender to retry. Neither sender waits for queue space. Unexpected full conditions have safe counters and blocked flags. A returned adapter outcome carrying the wrong attempt ID is a malformed completion for the known executing request. Stale mailbox outcomes still go through coordinator validation and cannot resolve the current attempt.
- `request_stop()` is idempotent. Owners observe it independently of destination success. The coordinator applies one available outcome in its awakened pass, then stops authorization and exits without waiting for the destination. A destination already executing can return after the coordinator exits. Its outcome remains bounded and observable as unresolved work. A queued, unacquired request may remain unresolved. Stop preserves staged ownership and leaves durable journal records recoverable. There is no implicit drain or fabricated LOST result at shutdown.
- `wait_terminated(timeout)` applies one finite overall budget to actual thread joins and reports termination separately from start, execution or cleanup failures. A blocked dependency can keep its owner active past the budget. The lifecycle caller must coordinate producer quiescence separately. Resource cleanup remains in each owning thread, and neither worker is replaced. Constructing another instance requires resolving the old instance's lifecycle and ownership first.
- `state()` returns a bounded immutable publication of coordinator counts and ownership with worker, mailbox, and admission observations. The samples can describe different instants. Admission/staging or a routine attempt indicates unresolved volatile work. The outstanding attempt and mailbox occupancy separately expose unsettled handoffs. Neither a zero volatile count nor thread termination certifies full journal drainage. Errors use fixed labels and preserve the nonrecursive requirement.

### Synchronization and qualification

The coordinator and executor each clear their dedicated wake event before inspecting work. A signal before the clear is covered by the upcoming pass. A signal after the clear remains set for the current or next pass. A successful bounded important retention rearms the event if more important admission work remains. The destination wakes on request publication, outcome space or stop. The coordinator wakes on admission, mailbox events or explicit control requests. Events coalesce notifications and carry no business state.

Only the short control lock serializes start, stop, offer reservation and immutable observation publication. Queue operations performed under it are nonblocking. Queue and admission locks never call into the control lock. No worker holds a shared lock during journal or destination I/O, and neither joins the other. A destination blocked past its deadline keeps the one attempt outstanding. The coordinator can continue retaining important records up to journal capacity. Process-level containment and deployment supervision remain future qualification.

`tests/test_diagnostic_workers.py` exercises actual L-A admission and L-B SQLite, instrumented owned contexts, committed synthetic destination state and controlled notification/failure interleavings under the approved process supervisor. L-C2 qualifies selected in-process interleavings. See the L-C3 section for the scheduling policy and its synthetic qualification. L-C4 covers selected combined failures, interruption and restart, persistent destination replay and the minimal component lifecycle. Application orchestration, watchdog and authorized recovery remain separate.


## L-C3 scheduling

Pass `AppConfig.diagnostic_delivery` explicitly as `DeliveryWorkers(schedule=...)` to enable autonomy. Omitting that argument preserves the accepted L-C2 manual operations. The autonomous coordinator owns selection and retry, so manual offers and journal retries cannot bypass the policy. Composition still supplies explicit resources and the existing staging and delivery bounds. Bootstrap remains unavailable.

### Service and timing

- Observe stop, consume at most one outcome, reconcile eligible retirement, service at most one staging batch, select and publish at most one delivery batch, then discard at most one routine batch during transient destination backoff. A blocked destination never delays journal retention on the coordinator. Retained backlog and routine discard work can re-arm another bounded epoch. Idle waits use L-C2's clear-before-inspection event discipline plus the earliest eligible retry or pacing deadline. Capacity-blocked staging has no timed append loop.
- Important records require genuine independent retention. Routine work bypasses the journal. Dispatch is opportunistic with existing batch bounds and one reliability class per attempt. No batch fill interval applies. When both classes are eligible, offer up to K consecutive important dispatches, then one routine batch. The counter advances only after successful request publication, saturates at K, and resets on a routine dispatch. Either class can immediately use unused opportunities. Batch-dispatch fairness does not imply equal resource use or equal wait.
- Pacing starts at successful mailbox publication using monotonic time. An attempt also requires cooldown eligibility and an empty outstanding attempt slot, including retirement responsibility. The pacing interval remains separate from the operation timeout the injected destination must honor.
- Journal and destination retry states grow independently by doubling the base delay and adding uniform nonnegative jitter, capped at the configured maximum after jitter. Injected randomness supplies a sample in `[0, 1]`. Confirmed clean downstream persistence resets destination delay. Partial recoverable failures keep a single batch-level backoff. Journal success resets its recovered operation's responsibility and resets the shared journal delay when no journal retry remains. A fresh operation can proceed while an unrelated failed journal operation waits where the resource remains safe. Repeated failure in one retry epoch shares its deadline. During a journal commitment ambiguity the coordinator may close and reopen the same verified resource on a retry deadline, then reconcile original identities before release or replay. Failed retirement keeps exact downstream evidence and retries local reconciliation without another destination write.
- A capacity refusal retains the bounded staging batch and waits for confirmed retirement or applicable journal state change. The scheduler continues useful downstream delivery. If a rejected staging batch cannot fit even with zero retained occupancy, it exposes `staging_exceeds_empty_capacity`. A batch incompatible with the journal operation bound is also reported. These conditions preserve volatile staging and require architect-directed disposition. No splitting, eviction or limit expansion occurs.
- Unattempted routine records discarded in transient destination cooldown publish LOST before releasing their receipt references. An ambiguous attempted result remains UNCERTAIN. Healthy outstanding attempts and pacing preserve queued routine work. A persistent destination identity conflict suspends autonomous delivery while safe important retention continues. Structural journal failure suppresses unsafe journal operations. Record-local integrity failure or staging conflict conservatively blocks the affected operation and preserves evidence and ownership. Safe independent operations may still proceed. Permanent degradation is sticky and has no implicit repair.
- Worker snapshots add safe bounded retry deadlines, pacing eligibility and capacity/permanent degradation observations. Existing L-C1 counts account for discard, confirmed persistence and retirement. There is no fairness counter publication or historical retry registry.

### Configuration

| Non-secret `diagnostic_delivery` field | Contract |
| --- | --- |
| `important_weight` | Positive integer K. The provisional default is `4`. |
| `journal_retry`, `destination_retry` | Each requires finite positive `initial` and `maximum` in seconds with `initial <= maximum`, and finite nonnegative `jitter` in seconds. |
| `dispatch_interval` | Explicit finite nonnegative seconds between successful dispatches. Zero allows immediate successive eligible attempts. |
| `attempt_timeout` | Explicit finite positive seconds from attempt preparation to the injected destination deadline. A defective destination can outlive this deadline. |

The root [configuration file](../../config.yaml) supplies provisional development examples. These settings neither activate production services nor establish production capacity. Workload and hardware qualification remain outstanding. The isolation tests use controlled synthetic time and real SQLite. They qualify selected scheduling and overload scenarios. Full sustained-outage, process interruption, persistent destination and application lifecycle qualification remain in L-C4 or subsequent deployment work.


## L-C4 component qualification

The journal corrects two accepted L-C3 recovery gaps. Physical SQLite allocation refusal uses journal backoff even when the journal is empty. Only configured capacity refusal can establish an oversized staging batch. Failed rollback invalidates the handle and reports uncertainty. The coordinator reopens the same verified resource before exact-record reconciliation or retry. See [journal failure classification](diagnostic-journal-group-lb.md#failure-classification-and-connection-recovery).

The existing supervisor verifies owned-process interruption at five explicit commit boundaries and during partial outcomes. Parent-side inspection opens the intended journal and an independent disposable SQLite destination before and after a fresh worker instance. Important journal backlog is automatically discovered without producer input. If the destination committed but the response never reached the coordinator, replay under the original identity confirms exact existing content, leaves one logical destination record, and authorizes retirement. Interrupted journal or retirement transactions recover according to the genuine commit boundary. A committed retirement does not create a historical receipt or another replay on restart. An uncommitted staged record may disappear after termination, and the tests require that it had received no durability claim. A short repeated interruption sequence verifies the same protections across successive fresh owners.

Combined scopes exercise sustained synthetic outage and recovery, both recovery orders for overlapping journal and destination failures, physical storage refusal during retirement and new staging, bounded burst traffic during recovery, and permanent destination and record-integrity failures. Minimal lifecycle tests observe bounded incomplete termination, owner-local cleanup, recovery by explicit new construction, and preservation of downstream evidence while retirement remains outstanding.

Process interruption tests establish neither physical power-loss durability nor production destination semantics. Native and container verification use disposable fixtures. The component is ready for independent review with no production composition or PostgreSQL diagnostic adapter authorized. Full application quiescence and shutdown, hardware qualification, production tuning, watchdog and recovery remain separate.
