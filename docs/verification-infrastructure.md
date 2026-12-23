# Test process supervision

[ADR 0005](adr/0005-test-process-supervision.md) is authoritative for D-S1–D-S7. The reusable implementation lives in [tests/test_support](../tests/test_support). Group C uses it to supervise complete test invocations on macOS and Linux. Existing Group A, B and PostgreSQL suites have their own lifecycle arrangements and have not been migrated.

## Operating system concepts

A process has its own address space and operating-system process identifier (PID). Threads in a process share memory and resources. Threads can coordinate concurrent operations, but Python cannot safely force an arbitrary blocked thread to return. A separate process allows an independent supervisor to enforce a deadline even when backend code blocks.

A process that starts another process is its parent. A child may continue running when its parent exits, becoming an orphan adopted by the operating system or another designated process. Parent termination is therefore insufficient to clean up descendants.

POSIX sessions contain process groups. A group has a process group identifier (PGID), initially the PID of its leader. A new session starts with its leader in a new group. Children inherit session and group membership unless they deliberately detach. A signal addressed to an owned group targets its members, including orphaned descendants. The supervisor creates the session and group itself; it never accepts an arbitrary PGID to terminate.

Termination stops execution. Collection of exit status (reaping) releases a terminated child and permits eventual reuse of its PID. A terminated unreaped child is a zombie and cannot execute. Reaping a leader before signalling its old PGID risks targeting a reused identifier. The ownership anchor is kept unreaped until group-wide termination and verification of no live members. If verification fails, the anchor is retained and the tier stops. Linux uses procfs and macOS uses a bounded group-scoped ps query to distinguish live members from zombies. These observations verify an already-owned scope; they do not select signal targets.

Graceful shutdown lets backend code flush and dispose of resources. Forced termination can stop arbitrary local code without cooperation but cannot perform application cleanup reliably. A process group contains ordinary inherited processes, not detached sessions, remote processes or containers managed by an external daemon. It is a lifecycle mechanism, not a security sandbox. A client connection conveys no ownership of the service.

Subprocess pipes can block when buffers fill or when an orphan holds the write end open. The supervisor captures local output in files and uses independent daemon relay threads for remote protocol bytes, so neither a pipe read nor a relay join controls the watchdog.

## Implemented execution lifecycle

```mermaid
flowchart TD
    P[Pytest or qualification launcher] --> S[Independent supervisor]
    S --> A[Session and group ownership anchor]
    subgraph G[Owned execution scope]
      A --> C[Scenario controller]
      C --> R[Acquire and provision resources]
      R --> W[Contained workers and descendants]
      W --> V[Verify and close resources]
      V --> F[Write explicit outcome]
    end
    S --> K[Terminate and verify owned group]
    F --> S
    K --> U[Reap anchor and report]
```

1. The outer launcher selects the explicit scenario and validated parameters, creates an invocation-specific artifact directory and starts an anchor using a new session. It verifies actual PID, PGID and session identity and records ownership before releasing the start gate.
2. The anchor starts the scenario controller inside the group. The controller reads the explicit case plan; Group C dispatch uses a fixed case registry and validated parameters.
3. The scenario acquires resources and provisions through the existing persistence adapter with the injected logger. Stage observations are written before potentially blocking phases.
4. The existing operation controller starts contained workers, coordinates prepare/armed/go and enforces batch deadlines. Each worker uses caller-owned streams and the actual backend. Inner cleanup may terminate its directly owned child; the outer supervisor alone signals the whole group.
5. The controller verifies the oracle, closes the services and disposes of resources. It records original failure information before entering cleanup. It writes an explicit scenario result after the lifecycle returns. The anchor records controller exit separately and remains alive.
6. The outer supervisor reads the scenario result and exit observation under a monotonic overall deadline. It terminates the owned group regardless of controller or worker exit, verifies that no live members remain, then reaps the anchor and records cleanup status. Success requires both scenario success and verified scope cleanup.
7. The pytest integration maps explicit pending, assertion and unexpected failure outcomes. Timeout or unverifiable cleanup fails and stops the current tier. A pending result is recognized only by the blob-specific layer using its declared pending exception; the generic supervisor imports no blob exception classes.

### Failure paths

| Stage or event | Owner and response |
| --- | --- |
| Startup failure | Supervisor retains the created anchor; controller records partially started workers and original exception; final group cleanup covers descendants. |
| Provisioning hang | Outer deadline expires independently of the adapter; stage and output remain, group is forcibly terminated. |
| Operation timeout | Inner batch watchdog reports outstanding callers and history; outer deadline remains active even during subsequent cleanup. |
| Unexpected worker or controller exit | Controller reports worker error if possible; anchor records controller status, supervisor reports abnormal termination and terminates remaining members. |
| Cleanup hang | Stage identifies shutdown or disposal; earlier assertion evidence is retained. Successful principal operations cannot yield success until cleanup returns. |
| Controller disconnection | Host-local relay observes EOF and terminates its owned group; independent overall watchdog also bounds a connection that stalls without EOF. Anchor detects loss of its supervisor control pipe. |
| Descendant survives parent exit | Outer group termination remains unconditional, with ownership retained through verification. |
| External cleanup failure | Adapter records ownership and failure details; local group termination cannot clean remote resources. Operator uses the specific resource identity and remediation procedure. |

## Ownership and reuse

| Resource | Owner |
| --- | --- |
| Local controller, workers and contained descendants | Generic test supervisor |
| Disposable backend resources and externally managed test services | Contributor adapter |
| Shared persistent infrastructure | Infrastructure owner |

Adapters must use unique disposable resources and bounded backend cleanup. For instance, before allocating a synthetic external container named for this test, call `record_external_resource(kind="container", identity="synthetic-test-unique", remediation="dispose this exact test-owned container")` from the supervised scope. Record only non-sensitive identity and procedure information. Never terminate shared storage in response to a client failure. If disposal hangs or fails, inspect the evidence and coordinate targeted cleanup with the resource owner. Do not use executable-name searches or arbitrary PIDs as an ownership mechanism.

For a new suite, define an explicit standalone scenario entry point with validated inputs and use `run_scenario` to report its outcome after all resource contexts exit. Use `set_stage` before acquisition, operations and cleanup, and `remember_failure` before potentially blocking cleanup. Launch that fixed entry point through `TestProcessSupervisor.run` from the outer test with a unique artifact directory and finite budget. Map only the suite's specific declared pending outcome; assertion and unexpected failures remain failures. Do not recursively launch supervised pytest. Avoid unmanaged detached sessions (including start_new_session=True in ordinary inner workers). Use an explicit separate ownership arrangement for remote services and external daemons.

Host-local launchers use the same supervisor with transparent byte relay and explicit overall budget. The existing worker JSON framing is preserved; diagnostic output is separate. The central controller owns only its local client processes. Actual transport disconnect behavior and external resource cleanup must be verified on the deployed infrastructure, including mandatory independent physical hosts. See the [Group C qualification procedure](work-packages/blob-storage-group-c-qualification.md).

## Maintainer runbook

From the repository root:

```bash
uv run --locked pytest -vv -s tests/test_support/test_supervisor.py
uv run --locked pytest -rxX tests/blob_storage/test_group_c.py tests/blob_storage/test_concurrency_harness.py
uv run --locked pytest -o addopts='' -m blob_concurrency_extended -rxX tests/blob_storage/test_group_c.py
uv run --locked pytest --runxfail -vv tests/blob_storage/test_group_c.py
uv run --locked pytest -o addopts='' -m blob_concurrency_extended --runxfail -vv tests/blob_storage/test_group_c.py
make check
```

The normal run includes routine tests and excludes extended cases. The concrete backend is still pending. Strict expected failures are intentional until reviewed implementation is supplied; unexpected passes, other exceptions and failed assertions fail normally. Timeout or failed local scope verification stops the affected tier. The red run exposes the explicit unfinished provisioning exception. The CI verify job has a 30-minute outer limit.

Central [Watchdogs](../tests/test_support/watchdogs.py) defaults, in seconds:

| Field | Default |
| --- | ---: |
| barrier | 5 |
| local | 10 |
| multiprocess | 20 |
| network | 30 |
| startup | 60 |
| cleanup | 5 |
| distributed | 60 |
| routine | 120 |
| extended | 180 |

Override explicitly with `TELEMETRY_TEST_<FIELD>_TIMEOUT` (uppercase field, e.g. `TELEMETRY_TEST_ROUTINE_TIMEOUT=150`). Values must be positive and at most 120 seconds for phase watchdogs or 900 for routine/extended. Qualification launchers require explicit finite overall budgets up to 3600 seconds. These are provisional testing bounds. The routine target remains under 30 seconds of additional backend verification and extended approximately one to three minutes, subject to actual backend characteristics. No production timeout or performance guarantee follows from these values.

Use pytest `--basetemp` with a new disposable directory to retain artifacts. Failure messages identify the artifact directory, stage, elapsed time, deadline, outcome, and cleanup status. In the supervision directory, inspect `ownership.json`, `controller.json`, `controller-exit.json`, `stage.json`, `scenario-result.json`, `original-failure.json` (when present), `stdout.log`, `stderr.log`, `cleanup.json`, `supervisor-result.json` and `external-resources/` records if applicable. The scenario's directory retains batch histories. A timeout can lack a final result because the blocked controller could never write it. Preserve relevant evidence without secrets. An ordinary assertion is distinct from timeout, abnormal termination, unexpected exception, pending capability or cleanup failure. If cleanup is unverified, stop and investigate using the recorded ownership evidence; do not signal a stale PGID after ownership release. A successful local cleanup cannot establish remote resource termination.

## Requirements and self-test traceability

All S cases execute against synthetic disposable processes. Exact test names are in [test_supervisor.py](../tests/test_support/test_supervisor.py).

| Case / executable test | Decisions | Evidence |
| --- | --- | --- |
| S01 test_s01_normal_completion | D-S1, D-S2, D-S3, D-S4, D-S7 | Result, scope identity, verified cleanup |
| S02 test_s02_hung_provisioning | D-S2, D-S6, D-S7, D-C8 | Provision-stage timeout, bounded kill |
| S03 test_s03_hung_operation | D-S2, D-S6, D-S7, D-C8 | Operation-stage timeout and diagnostics |
| S04 test_s04_hung_cleanup | D-S2, D-S5, D-S6, D-S7, D-C8 | Principal success, cleanup timeout, resource record |
| S05 test_s05_descendant_survives_original_parent_exit | D-S3, D-S4, D-S7, D-C8 | Live orphan before final cleanup, no live member afterward |
| S06 test_s06_partial_worker_startup | D-S2, D-S4, D-S6, D-S7 | Original startup error, contained children removed |
| S07 test_s07_abnormal_controller_exit | D-S3, D-S4, D-S7 | Abnormal exit and group cleanup |
| S08 test_s08_unrelated_process_preservation | D-S3, D-S5, D-S7 | Unrelated explicitly owned process still running |
| S09 test_s09_outcomes; test_s09_unverified_scope_cleanup_is_separate_failure | D-S4, D-S6, D-S7 | Explicit result categories and independent cleanup failure |
| S10 test_s10_diagnostic_preservation | D-S1, D-S2, D-S6, D-S7 | Stage, exception, elapsed/deadline, ownership, outstanding operations, output |
| test_remote_controller_disconnect; test_remote_protocol_roundtrip | D-S5, D-S6, D-S7 | Host-local relay and bounded disconnect cleanup |
| test_generic_supervision_dependency_boundary | D-S1, D-S7 | Test-only independent dependency direction |

| Decision | Reverse coverage |
| --- | --- |
| D-S1 | S01, S10, dependency boundary |
| D-S2 | S01–S04, S06, S10 |
| D-S3 | S01, S05, S07, S08 |
| D-S4 | S01, S05–S07, S09 |
| D-S5 | S04, S08, remote checks; actual external ownership and physical hosts outstanding |
| D-S6 | S02–S04, S06, S09, S10, remote checks; CI bound and Group C integration |
| D-S7 | S01–S10, remote checks and dependency boundary |
| D-C8 / lifecycle defect | S02–S04, Group C routine and extended supervised scenarios |
| D-C8 / surviving-descendant defect | S05, S07, Group C contained WorkerPool |

The checks demonstrate test infrastructure behavior. Concrete backend concurrency, actual deployment transport, external cleanup, and independent-host qualification remain outstanding.


## Group D reuse

[Group D](work-packages/blob-storage-group-d.md) uses the same supervisor for every newly introduced backend lifecycle, including fault injection, recovery and disposal. D22 verifies that a recorded escaping behavioural assertion suppressed by a resource context is re-raised by the blob-specific scenario context and fails at the result boundary. The generic supervisor result protocol remains unchanged. Actual distributed fault and cleanup qualification follows the [Group D procedure](work-packages/blob-storage-group-d-qualification.md).
