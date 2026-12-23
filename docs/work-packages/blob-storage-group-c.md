# Blob storage Group C — Concurrency and transactional atomicity

The accepted [Group A functional contract](blob-storage.md#group-a-contract) and [Group B persistence specification](blob-storage-group-b.md) remain authoritative. [ADR 0004](../adr/0004-blob-storage-group-c.md) records the architect-approved concurrency decisions and rationale. These are individual BlobStorageService operations, without cross-service or multi-object transactions.

## Approved requirements

| Decision | Required behavior |
| --- | --- |
| D-C1 | Correct concurrent access by multiple threads sharing one service instance, independent instances of the same namespace, independent processes and independent physical hosts. All four are mandatory. Local process and networked-client evidence are distinct from actual independent-host deployment evidence. |
| D-C2 | Every completed concurrent public-operation history admits a legal sequential order respecting real-time precedence, Group A semantics and Group B durable acknowledgement. Subsequent callers can retrieve and inspect an acknowledged object immediately. Overlapping operations may take either valid order; no arbitrary arrival-order rule or eventually visible publication is permitted. |
| D-C3 | All valid independent fault-free requests succeed; distinct keys retain distinct logical identities even for identical bytes. Original content, length, SHA-256 and request associations remain intact. Optional physical deduplication preserves logical identities. |
| D-C4 | Concurrent identical key/content requests all return the same successful authoritative receipt. No spurious conflict or normal request-in-progress error. The association survives recovery. |
| D-C5 | For overlapping conflicting requests under a new key, exactly one content value commits under fault-free conditions. Its requests get the same receipt, competitors get BlobConflictError. A previously acknowledged association always has priority over later conflicting calls; overlapping requests have no invocation-order priority rule. |
| D-C6 | Publish complete content, UUID, original length/digest, request association and all necessary facts atomically. Successful acknowledgement follows both logical publication and durable commitment. No partial object or inconsistency may be presented as committed. |
| D-C7 | Concurrent namespaces remain isolated before and after reopening. Same request keys across namespaces are independent. No cross-namespace retrieval, modification or conflict. Global serialization is allowed; performance isolation remains separate. |
| D-C8 | Finite fault-free operations complete with their prescribed outcomes. Qualification has bounded synchronization, execution and cleanup deadlines with diagnostics. No permanent deadlock/starvation or indefinite blocking. The deadlines do not establish production performance guarantees. |

## Acceptance cases and traceability

Routine behavioral tests are in [test_group_c.py](../../tests/blob_storage/test_group_c.py). Checker and orchestration self-tests are in [test_concurrency_harness.py](../../tests/blob_storage/test_concurrency_harness.py). D-C1 also requires [networked and independent-host qualification](blob-storage-group-c-qualification.md). The contributor's concrete backend is required for behavior tests; synthetic checker histories and disposable non-storage subprocesses verify only the verification machinery.

| Case | Executable case / qualification | Decisions | Observable evidence |
| --- | --- | --- | --- |
| C01 | test_c01_shared_instance | D-C1, D-C3, D-C8 | Four threads, one service instance, independent keys/streams, exact receipts, retrieval, inspection and replay |
| C02 | test_c02_independent_instances | D-C1, D-C3, D-C8 | Four independently opened instances of the same configured namespace, all objects verified through each |
| C03 | test_c03_independent_processes | D-C1, D-C2, D-C3, D-C4, D-C5, D-C8 | Four actual interpreters, independent, identical and conflicting concurrent batches, linearizability and recovered oracle |
| C04 | test_c04_same_content_distinct_keys | D-C3, D-C8 | Same bytes under distinct keys, distinct IDs and recovered associations |
| C05 | test_c05_simultaneous_identical | D-C4, D-C8 | Four simultaneous successful identical receipts and recovered object |
| C06 | test_c06_high_contention[12]; test_c06_extended_contention[32,64] | D-C4, D-C8 | Finite higher-contention identical retries, all successful, exact recovered receipt and bytes |
| C07 | test_c07_conflicting_unused_key | D-C2, D-C5, D-C8 | Either winner permitted, competing value conflicts, state preserves winner after reopen |
| C08 | test_c08_mixed_identical_conflicting | D-C2, D-C4, D-C5, D-C8 | Several content values with repeated copies; all winning copies agree, competing values conflict |
| C09 | test_c09_precommitted_priority | D-C2, D-C5 | Ack precedes competing batch, original always wins |
| C10 | test_c10_concurrent_retrieve_inspect | D-C2, D-C6, D-C8 | Each caller concurrently reads and inspects exact content and metadata with its own stream |
| C11 | test_c11_immediate_visibility[instances,process] | D-C1, D-C2, D-C6 | Already-open independent caller retrieves and inspects after ack, no sleeps/polling/retries |
| C12 | test_c12_atomic_publication | D-C2, D-C4, D-C6, D-C8 | Prepared concurrent identical inputs, immediate original byte/metadata probes following each successful store, valid history |
| C13 | test_c13_reads_during_writes | D-C2, D-C3, D-C6, D-C8 | Concurrent unrelated writes/read/inspection preserve prior objects; no requirement of physical parallelism |
| C14 | test_c14_concurrent_namespace_isolation | D-C1, D-C2, D-C7, D-C8 | Same keys across independent namespaces, retries, conflicts, foreign reads/inspection and concurrent writes/reads, reopen/isolation |
| C15 | test_c15_recovery_after_concurrency | D-C2, D-C3, D-C4, D-C5, D-C6, D-C8 | Multi-process independent/mixed acknowledged writes, graceful stop and complete independent verification after reopen |
| C16 | test_c16_seeded_linearizability[602,20261223]; test_c16_extended_histories[7,31,629,9001]; test_checker_* | D-C2, D-C3, D-C4, D-C5, D-C6, D-C7, D-C8 | Seeded nine- and seventeen-operation histories, real-time precedence, bounded search, valid/invalid/inconclusive self-tests |
| C17 | test_c17_finite_workload_progress; test_worker_timeout_kills_disposable_child; test_worker_prepare_shutdown_protocol; test_barrier_timeout_is_bounded | D-C8 | Finite repeated batches, complete state, bounded blocked-worker termination and diagnostics |
| C18 | [Networked integration and independent-host qualification](blob-storage-group-c-qualification.md) | D-C1, D-C2, D-C3, D-C4, D-C5, D-C6, D-C7, D-C8 | Network-launched independent clients, same intended namespace, original oracle/history, causal post-ack probes and reopening; independent physical-host evidence mandatory |

### Reverse decision coverage

| Decision | Cases |
| --- | --- |
| D-C1 | C01, C02, C03, C11, C14, C18 |
| D-C2 | C03, C07, C08, C09, C10, C11, C12, C13, C14, C15, C16, C18 |
| D-C3 | C01, C02, C03, C04, C13, C15, C16, C18 |
| D-C4 | C03, C05, C06, C08, C12, C15, C16, C18 |
| D-C5 | C03, C07, C08, C09, C15, C16, C18 |
| D-C6 | C10, C11, C12, C13, C15, C16, C18 |
| D-C7 | C14, C16, C18 |
| D-C8 | C01, C02, C03, C04, C05, C06, C07, C08, C10, C12, C13, C14, C15, C16, C17, C18 |

## Verification tiers

Run from the repository root using the locked Python environment.

| Tier | Command / scope | Provisional target |
| --- | --- | --- |
| 1 — routine | `uv run --locked pytest -rxX tests/blob_storage/test_group_c.py tests/blob_storage/test_concurrency_harness.py`; normal `make check` includes routine cases | Less than 30 seconds additional actual backend test time, excluding infrastructure acquisition and unrelated checks |
| 2 — extended local | `uv run --locked pytest -o addopts='' -m blob_concurrency_extended -rxX tests/blob_storage/test_group_c.py` | Approximately 1–3 minutes for extended local and networked scenarios, subject to backend characteristics |
| 2 — networked | Documented controller command with `--mode networked` and explicitly configured networked workers in [qualification procedure](blob-storage-group-c-qualification.md) | Extended target; actual deployment startup excluded |
| 3 — independent physical hosts | Documented controller command with `--mode physical` and independent host evidence in [qualification procedure](blob-storage-group-c-qualification.md) | Mandatory distributed deployment qualification; no ordinary developer-machine duration claim |

For repeated histories after backend implementation, run the same extended seed several times to sample different schedules without changing the generated inputs:
```bash
for repetition in 1 2 3; do
  uv run --locked pytest -o addopts='' -m blob_concurrency_extended --runxfail 'tests/blob_storage/test_group_c.py::test_c16_extended_histories[7]' || exit $?
done
```

The normal pytest marker expression excludes extended cases and the separately run PostgreSQL integration probe. Once the concrete backend is supplied, repeat the routine/extended commands with `--runxfail`. Current routine behavior cases use only the narrow PendingPersistence expected failure; extended cases do likewise when explicitly selected. Genuine failures and strict unexpected passes fail the suite. No network or physical qualification is marked as a passing test without infrastructure.

### Watchdogs

The [test process supervision guide](../verification-infrastructure.md#maintainer-runbook) records all centralized watchdogs, configuration and outcome categories. [ADR 0005](../adr/0005-test-process-supervision.md) adds independent complete-lifecycle deadlines of 120 seconds routine and 180 seconds extended. Operation-level deadlines remain in place. The entire scenario, including acquisition, provisioning, verification, shutdown and disposal, executes inside an owned POSIX process group. Workers inherit that group; the outer supervisor terminates and verifies it before releasing ownership. Inner controllers retain their batch coordination, diagnostics and direct-worker cleanup. A timeout or unverified scope cleanup fails and stops the affected tier. Remote workers have their own host-local supervision and finite overall budget. See the [qualification procedure](blob-storage-group-c-qualification.md).

## Linearizability verification and limitations

The [independent model](../../tests/blob_storage/concurrency_model.py) represents original bytes keyed by namespace and request, with the observed service-assigned UUID validated as a unique logical identity. Content size and digest are computed from original input. The controller records operation identity, caller, namespace, input, observed result/error, worker invocation/completion, clock domain and controller dispatch/response observations. History JSON preserves these facts, and failure notes retain seeds.

The checker explores valid sequential operations consistent with precedence edges. Compare worker monotonic times only within a common clock domain; use controller acknowledgement-before-dispatch observations across independent clocks. Intervals that cannot be distinguished by available cross-host observations are conservatively treated as overlapping. This can leave unobserved precedence unconstrained; it is sampled evidence, not a formal proof. Search is bounded to 18 operations, 50,000 explored states and two seconds. Invalid histories fail. Exhausted budgets report an inconclusive verdict and fail acceptance. Checker self-tests include legal overlapping reorderings, duplicate identity, conflicting successes, invalid real-time visibility, incorrect metadata/content/identity and namespace violations, plus exhaustion. Routine seeds are 602 and 20261223 (nine operations); extended seeds 7, 31, 629 and 9001 (seventeen operations). Reproduce using the pytest parameter node ID and original plan/history, e.g. `uv run --locked pytest --runxfail 'tests/blob_storage/test_group_c.py::test_c16_seeded_linearizability[602]'`. Scheduler order can differ; the same operation inputs and recorded history permit independent checker replay.

C12 uses controlled prepare/go and caller barriers outside storage. After each store receipt the same caller immediately retrieves/inspects, while competing calls may still be active. C11 already-open independent instances observe the ack without delay or polling. The public API cannot enumerate arbitrary staging or discover unknown precommit IDs. Successful tests exercise observable publication and exclude observed partial receipt states; they cannot establish every invisible internal interleaving. Backend-specific scheduling hooks may augment this coverage behind contributor adapters, without acquiring barriers under storage locks, replacing actual persistence or requiring a production introspection API.

Group B's acknowledged-write interruption qualifications remain unchanged and pending. Carry forward the [per-representative-object immediate-acknowledgement crash finding](../adr/0004-blob-storage-group-c.md#consequences-and-follow-on-work) into Group D rather than expanding B03 in this work package.
