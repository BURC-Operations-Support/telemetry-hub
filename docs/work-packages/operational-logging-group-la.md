# Group L-A — Operational logging contract hardening

[ADR 0009](../adr/0009-operational-logging-group-la.md) records D-LA1–D-LA6. This group implements a service-free producer and volatile handoff. The approved [reliability invariants](../reliability-invariants.md) govern subsequent integration. Production composition remains unavailable.

## Producer contract

`telemetryhub.operational_logging.OperationalLogger.submit(severity, *, reliability, event, component, message, correlation_id=None, context=None, exception=None, exception_details=None, request_confirmation=False) -> SubmissionReceipt` is the application-facing Protocol. Consumers inject this Protocol. The composing owner injects a `DiagnosticAdmission` and any clock, routine severity threshold and execution metadata into `OperationalDiagnosticLogger`. The concrete logger starts no worker and owns no external resource.

| Severity | Meaning |
| --- | --- |
| DEBUG (10) | Detailed development and troubleshooting information |
| INFO (20) | Ordinary operation and expected transitions |
| WARNING (30) | Abnormal condition without failure of the reported operation |
| ERROR (40) | Failure of an operation or subsystem capability |
| CRITICAL (50) | Severe threat to continued operation or integrity |

Select ROUTINE for best-effort observations or IMPORTANT for the journal-first pathway. Classification is independent of severity. Only routine events below the configured threshold are filtered. Default routine threshold is DEBUG. Use stable descriptive event classifications and component labels, with caller-supplied safe correlation where available. There is no runtime event registry. If event policy is unknown or promotion would alter operational guarantees, obtain approval before changing producer classification.

Structured fields and confidentiality follow the [foundation conventions](operational-logging.md#record-and-delivery). Event and component must be nonblank strings without NUL. Context must be a mapping with string keys and recursively JSON-compatible values. Non-finite numbers, cycles, unsupported values and key collisions after sanitization fail preparation. Credential-shaped keys and common secret patterns are defensively redacted. That does not detect arbitrary secrets. Review inputs before submission. Do not pass credentials, raw telemetry payloads, images, ROS bags, request bodies, complete configuration objects or unsafe exception details. Supply only ordinary exceptions and optional reviewed details. Details alone are omitted.

The injected aware clock is normalized to UTC ISO 8601. Execution instance, node and revision are explicit optional values. Prepared exception data contains only the safe type, optional reviewed details, and a tuple of function/line pairs. Successful preparation generates UUIDv4. Distinct observations of the same event or correlation have distinct UUIDs. The frozen record exposes read-only context mappings and tuples for arrays, with no reference to caller-owned mutable containers. Keep caller inputs stable during preparation. Transfer or retry the prepared record itself to preserve identity and occurrence. Identity and wall time do not provide causal ordering.

## Submission and evidence

| Submission outcome | Meaning and identity |
| --- | --- |
| ACCEPTED | An admission collaborator has taken ownership of the exact prepared entry. The receipt exposes its UUIDv4. The built-in admission is volatile. |
| FILTERED | Routine event fell below the threshold. Preparation and identity generation were skipped. |
| REJECTED | The collaborator refused a prepared entry, including capacity refusal. Preparation generated an ID, which is not returned. |
| FAILED | Validation, preparation or handoff failed. Failure before ID generation creates none. Failure after preparation can leave an internal ID, which is not returned. The admission contract requires refusal and ordinary exceptions to occur before transfer. |

Optional `request_confirmation=True` attaches a passive per-record evidence channel. A separately composed consumer can use the entry's `AcknowledgementPublisher.publish(PersistenceAcknowledgement(record_id, status))` to publish matching evidence. Its acknowledgement must have provenance from the responsible persistence component. Publication in L-A tests simulates that evidence. It cannot demonstrate disk durability or destination commit.

`receipt.confirm(timeout=seconds)` validates a finite nonnegative budget up to the runtime's waiting maximum. Zero polls. With an observer, it returns OBSERVED when nonpending evidence is available or TIMED_OUT with PENDING when the budget expires without that evidence. UNAVAILABLE means there is no observer. INVALID_BUDGET and FAILED carry no persistence state. The result preserves the receipt ID and wrong-record publications are refused. Waiting does not cancel or discard the record. The channel observes the latest matching evidence. [Group L-B](diagnostic-journal-group-lb.md#evidence-and-controlled-handoff) adds independent historical journal commitment and retirement evidence. A later uncertainty preserves these facts. The channel does not decide which downstream stages may supersede each other.

| Persistence status | Evidence meaning |
| --- | --- |
| PENDING | Accepted without confirmed independent retention or downstream persistence |
| DURABLE | Independent nonvolatile journal retention confirmed |
| PERSISTED | Downstream persistence confirmed |
| UNCERTAIN | A persistence attempt took place and its outcome cannot be established |
| LOST | The record is known to be unrecoverable |

## Capacity, ownership and producer isolation

`VolatileAdmission(capacity=..., important_reserve=...)` requires positive integer limits with reserve no greater than capacity. An entirely reserved queue is valid. The admission lock guards an in-process FIFO and counts. A routine entry requires total space and routine occupancy below capacity minus reserve. Important entries can use any available slot. Full admission is refused without evicting any record or waiting for a free slot. `snapshot()` reports coherent pending, routine pending and cumulative capacity rejection counts. `take()` transfers the oldest entry or returns None. A take frees a queue slot and conveys no persistence evidence.

The composing owner constructs the queue and any consumers. Handoff consumers own entries after take and must bound their own in-flight work. No threads, task queues, connections, streams or workers start on submit or confirm. Trusted arbitrary substitutes must obey their handoff/observation contracts. Time spent in synchronous preparation, process scheduling and short locks is not a hard real-time bound. Record-count capacity does not bound memory in bytes. Producers, active preparation and held receipt counts are outside the queue limit. No production caps, quotas, physical journals, retry scheduler or recovery logic are introduced.

```mermaid
flowchart LR
    Root["Composition root"] -->|"constructs and injects"| Producer["Application or Group E"]
    Root -->|"owns and injects"| Pool["VolatileAdmission"]
    Producer -->|"submit via OperationalLogger"| Logger["OperationalDiagnosticLogger"]
    Logger -->|"one prepared entry via DiagnosticAdmission"| Pool
    Pool -->|"take transfers ownership"| Consumer["Independent substitute consumer"]
    Consumer -->|"publish matching evidence"| Channel["Optional per-record confirmation channel"]
    Producer -->|"bounded confirm via receipt"| Channel
```

Example using only volatile admission:

```python
from telemetryhub.infrastructure.diagnostic_admission import VolatileAdmission
from telemetryhub.infrastructure.operational_logging import OperationalDiagnosticLogger
from telemetryhub.operational_logging import Reliability, Severity, SubmissionOutcome

pool = VolatileAdmission(capacity=3, important_reserve=1)  # illustrative capacity
logger = OperationalDiagnosticLogger(admission=pool)
receipt = logger.submit(
    Severity.WARNING,
    reliability=Reliability.IMPORTANT,
    event="synthetic.observation",
    component="example",
    message="Illustrative observation requiring later journal retention.",
    request_confirmation=True,
)
if receipt.outcome is SubmissionOutcome.ACCEPTED:
    pending = receipt.confirm(timeout=0)  # without a publishing consumer this is PENDING
    entry = pool.take()  # volatile handoff only
```

## Migration and outstanding policy

| Existing observations | Classification or disposition |
| --- | --- |
| `application.run.started` | ROUTINE. Retains best-effort intended startup semantics. |
| `security.authentication_failed`, `security.authorization_denied`, `security.dependency_failed` | ROUTINE for the current best-effort Group E diagnostics. Future promotion or attributable auditing requires approval. Exact Group E safe field rules and denial remain authoritative. |
| `blob_storage.empty_object` | ROUTINE proposed for the future raw backend, consistent with the accepted best-effort warning. No backend or emission is introduced. |
| `blob_storage.integrity_failure`, `blob_storage.backend_unavailable`, `blob_storage.input_stream_failure`, `blob_storage.output_stream_failure`, `blob_storage.recovery_failure` | Pending raw backend. Preserve existing diagnostic and outcome rules. Consider IMPORTANT for demonstrated integrity or recovery evidence needs. Specific policies require review and are not assigned here. |
| `logging.delivery_failed` | Fixed legacy fallback text outside the producer admission path. No new identity, reliability or persistence meaning. |

Application and AuthorizedBlobStorage contain ordinary exceptions from the injected port. A failed or rejected diagnostic does not prevent necessary service work or turn a denial into access. Process-control exceptions still propagate. Blob fixtures observe submission rather than synchronous sink success and retain existing storage assertions and expected failures.

## Verification responsibility

`tests/test_logger_group_la.py` qualifies classification, malformed data, prepared record identity and immutability, receipt-to-queue correspondence, independent acknowledgements, bounded waits and stalled consumers, capacity, concurrent handoff and application outcome preservation. Existing legacy and Group E tests qualify retained invariants. Group A–D backend qualification remains pending. Keep test fixtures service-free and supervise intentionally stalled scenarios with the approved test infrastructure. Independent acknowledgement tests qualify interpretation only. Hardware fault and durability evidence belongs to the journal, downstream reconciliation to delivery, and capacity/metadata policy and remaining integration to the [decision register](../reliability-decisions.md).

### Test containment and confirmation timing

The existing test process supervisor owns scenarios that exercise progress under a stalled consumer, full admission queue or concurrent handoff. A bounded future reports how long the caller waits for a result. It cannot stop a worker blocked inside the implementation. Exiting a `ThreadPoolExecutor` context can then join that worker indefinitely. Keep the executor and its cleanup inside the supervised child so the outer deadline covers both. The same boundary contains a defective synchronous admission call on the child’s main thread.

The saturation scenario groups LA04, LA08 and all three LA09 configurations under one deadline, with named stages for failure evidence. LA10 has a separate scope for concurrent admission and executor cleanup. LA07 retains supervision for the stalled sink. The Group E full-queue denial check runs in its own child. Legacy L09 stream concurrency and the grouped L10/L11 and short-write, flush and preparation failure checks also run in owned children. These child scopes reuse the existing local watchdog budget. Other service-free validation and substitute tests remain ordinary checks, and import subprocesses use explicit timeouts.

The supervised LA05/LA06 case measures a 150 ms no-evidence wait using a monotonic clock, with 10 ms early slack and 350 ms late scheduling slack. Those margins accommodate test runner scheduling and are not production latency requirements. It checks that the result is still PENDING, the entry remains admitted, and later matching evidence is observable. A test-only observation of the real condition wait gates publication so a polling implementation cannot pass by seeing evidence published before the wait. The case forbids new Python thread starts during confirmation and compares the active thread set with the deliberately started test worker accounted for. The test proves neither a general execution-time guarantee nor physical persistence. Rules connecting durable journal evidence to downstream uncertainty remain for Groups L-B and L-C.

Standalone synthetic hang probes use the same test wrapper to demonstrate timeout and verified cleanup for an executor joining a non-returning worker and for a synchronous admission operation that deliberately blocks on capacity refusal. Those hang fixtures are verification artifacts outside production source and ordinary collection.

### Requirements traceability

Use the pytest node names below. Unless qualified by filename, they belong to `tests/test_logger_group_la.py`. Parameterized variants use the same oracle with independent inputs.

| Family | Approved decision | Executable coverage and scope |
| --- | --- | --- |
| LA01 Classification | D-LA1 | `test_la01_exact_classifications_and_independence`, `test_la01_invalid_classifications_are_not_admitted` |
| LA02 Structured preparation | D-LA1, D-LA4 | `test_la02_prepares_utc_identity_context_and_exception`, `test_la02_la11_malformed_or_unsupported_inputs_fail_without_admission` |
| LA03 Identity and immutability | D-LA4 | `test_la03_identity_snapshot_and_replay_use_the_real_handoff` |
| LA04 Submission acknowledgement | D-LA1, D-LA2, D-LA5 | `test_la04_la08_la09_saturation_and_protected_capacity`, submission outcome stage |
| LA05 Persistence evidence | D-LA2, D-LA3 | `test_la06_timeout_is_bounded_and_does_not_cancel_later_confirmation`, matching and wrong-record synthetic evidence stage |
| LA06 Bounded confirmation | D-LA2, D-LA3 | `test_la06_timeout_is_bounded_and_does_not_cancel_later_confirmation`, deadline, unavailable/failure and delayed-publication stages |
| LA07 Producer isolation | D-LA3, D-LA5 | `test_la07_stalled_consumer_is_supervised`, `test_la04_la08_la09_saturation_and_protected_capacity` |
| LA08 Capacity exhaustion | D-LA5 | `test_la04_la08_la09_saturation_and_protected_capacity`, inactive consumer stage |
| LA09 Protected capacity | D-LA1, D-LA5 | `test_la04_la08_la09_saturation_and_protected_capacity`, three reserve configurations, and `test_la09_rejects_invalid_structural_capacity` |
| LA10 Concurrent admission | D-LA4, D-LA5 | `test_la10_concurrent_admission_and_consumption_reconcile_receipts` |
| LA11 Validation and resource bounds | D-LA3, D-LA5 | `test_la02_la11_malformed_or_unsupported_inputs_fail_without_admission`, `test_la11_bad_clock_and_cycle_fail_without_capacity_loss`, LA07/LA08 |
| LA12 Confidentiality | D-LA4, D-LA6 | `test_la12_sanitizes_before_real_admission_without_dropping_safe_fields`, legacy L07/L08 and Group E E12 safe diagnostics |
| LA13 Outcome containment | D-LA3, D-LA6 | `test_la13_application_preserves_service_outcomes_and_process_control`, Group E E12 raising and `test_e12_group_la_admission_and_full_queue_preserve_denial`, Group A A23 and Group D outcome scenarios pending real backend |
| LA14 Dependency inversion | D-LA3, D-LA6 | `test_la14_admission_substitution_and_process_control`, `test_la14_hardened_import_does_not_discover_infrastructure`, legacy L12/L13, Group E E13 and existing bootstrap regressions |
| LA15 Regression | D-LA6 | `tests/test_operational_logging.py` L01–L18, including `test_l09_concurrent_logging` and `test_l10_l11_and_legacy_stream_failures_are_contained`, Group A–E suites under existing ordinary selection, including pending backend results |
