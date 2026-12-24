# Blob storage Group A contributor guide

Start with the [Group A contract](blob-storage.md#group-a-contract) for functional behavior and the [Group B requirements](blob-storage-group-b.md) for durability and recovery and [ADR 0002](../adr/0002-blob-storage-group-a.md#rationale-and-trade-offs) for the reasoning behind it. The [work-package ownership table](blob-storage.md#ownership) distinguishes accepted constraints, architect-owned semantics, implementation choices and later decisions. Implement the [`BlobStorageService` Protocol](../../src/telemetryhub/blob_storage.py) in the [contributor workspace](../../src/telemetryhub/infrastructure/blob_storage/). The protocol is structural, so an implementation can implement the three methods without inheriting it.

## Backend fixture and lifecycle

The shared acceptance bodies in [tests/blob_storage/](../../tests/blob_storage/) are architect-owned because they define behavior expected of every backend, independently of implementation. Keeping construction in the contributor-owned [backend composition point](../../tests/blob_storage/backend.py) allows a different implementation to exercise the same assertions without coupling those assertions to storage internals.

Replace the collection-only `create_backend` context manager body with construction of the concrete implementation and its dependencies. Import concrete backend modules at module scope in this file so ARCH03 covers their import behavior. Keep construction and resource acquisition inside the context manager. The factory receives a unique empty temporary directory and an explicitly supplied `OperationalLogger`. A concrete implementation must borrow the logger and call its application-facing interface. If resources are acquired, register cleanup immediately (for example, with an ExitStack). Yield a usable `BlobStorageService` only after setup succeeds. Stop work and release owned resources during teardown, including when an assertion fails or setup partially succeeds.

[`conftest.py`](../../tests/blob_storage/conftest.py) creates a unique directory beneath pytest's temporary path for every factory invocation. The directory can directly hold test storage or supply a unique namespace seed for an isolated external endpoint. External storage must be disposable, explicitly configured and isolated from production, developer and parallel-test data. Derive unique names for external resources from the supplied unique directory or equivalent isolation. Ensure cleanup removes only resources owned by the fixture. Independent factory calls in ARCH04 and ARCH05 must support simultaneous isolated namespaces. Choose the storage technology, internal data structures, layout and transfer strategy within the approved contract. If external infrastructure is necessary, document explicit test setup, readiness and cleanup commands. Keep import and fixture collection independent of external acquisition.

The fixture injects a [harness recorder](../../tests/blob_storage/harness.py) that captures severity, event, component, message and an independent context snapshot. A22 verifies the empty-object warning and A23 supplies a recorder returning FAILED. ARCH05 supplies two separate recorders and checks their diagnostic isolation. The recorder implements the accepted application-facing logging Protocol and keeps the acceptance oracle independent of the concrete logger.

## Execution and status

From the repository root, with Python 3.14 and uv:

```bash
uv sync --locked
uv run --locked pytest -rxX tests/blob_storage/test_group_a.py tests/blob_storage/test_architecture.py
uv run --locked pytest --runxfail -vv tests/blob_storage/test_group_a.py tests/blob_storage/test_architecture.py
uv run --locked pytest -rxX tests/blob_storage/test_group_b.py tests/blob_storage/test_persistence_harness.py
uv run --locked pytest --runxfail -vv tests/blob_storage/test_group_b.py tests/blob_storage/test_persistence_harness.py
uv run --locked pytest -rxX
make check
```

The collection-only implementation raises `PendingBlobStorage` at each unimplemented storage operation so the reviewed suite can collect while accurately exposing absent functionality. Today the Group A ordinary run reports 49 strict expected failures and three passing architecture checks. The Group B ordinary run reports 18 strict expected failures and five passing verification-harness checks. The respective `--runxfail` runs reveal their specific pending failures. The marker permits only that particular unfinished-capability exception, so unrelated setup, assertion and implementation exceptions remain failures. Strict unexpected passes identify completed behavior that requires architect review and marker removal.

Once the concrete backend is supplied, run the suite with `--runxfail` and demonstrate that every Group A case passes against that implementation. A mock or in-memory test substitute can exercise consumers or harness logic, but it cannot establish the actual backend's behavior. The contributor modifies the backend composition file and concrete implementation while keeping the acceptance test bodies intact. Confirm the unmarked ordinary suite after the architect reviews the qualification evidence and removes the pending allowances.

## Acceptance design and additional verification

- A01 checks the stream's current position and preservation of surrounding bytes. A18 and A19 check non-seekable input and short reads. A24 uses a write-only destination that accepts at most one byte per call, verifying complete ordered delivery without imposing an internal chunk size or write-loop strategy.
- A03 creates valid PNG and BMP image files and compares original bytes. A04 sizes are representative test cases without establishing production limits.
- A17 keeps a separate model of expected original content by logical ID and the association between distinct request keys and IDs. Receipts supply identities but the test calculates expected length and checksum from synthetic inputs. Each seeded sequence exercises creation, retrieval, inspection, identical replay, conflicting replay and unknown IDs, then rechecks retained contents and request mappings. This exposes history-dependent errors that isolated examples could miss. Failure notes include the seed and operation trace for reproducibility.
- ARCH01–ARCH03 qualify the available contract and fixture import boundaries today. ARCH04 and ARCH05 also require the actual backend to establish namespace isolation and diagnostic injection.

Add implementation-specific tests independently for chosen backend configuration and lifecycle, resource ownership and cleanup, internal data layout or catalog invariants, error translation, integrity checking and backend-specific transfer behavior. These complement the common suite and can inform later requirements without changing its acceptance semantics. Durability and recovery require Group B qualification. Concurrent behavior requires Group C qualification. Fault handling, authentication and performance guarantees must be qualified under their [respective Groups D–F](blob-storage.md#independent-future-qualification-groups).

Report actual commands, results, infrastructure conditions and limitations to the architect before integration. The Group A acceptance suite establishes sequential functional behavior only after the actual configured backend passes.

## Group B persistence adapter

The [Group B requirements and traceability matrix](blob-storage-group-b.md) are architect-owned. Extend the contributor composition in the existing [backend.py](../../tests/blob_storage/backend.py) by implementing `create_persistence_adapter()` against the [test-only PersistenceAdapter Protocol](../../tests/blob_storage/persistence_contract.py). Keep the existing Group A factory interface. Both factories must use the same concrete implementation. There is no production startup API imposed by this adapter.

| Adapter operation | Contributor responsibility |
| --- | --- |
| `resource(work_dir)` | Allocate an isolated resource or explicit configuration reference and keep it available across service lifetimes/processes. Yield a serializable non-secret locator; clean up only owned resources on context exit. Do not implicitly provision a logical namespace here. Separate calls must support independent resources for B14/B15. A resource locator is an adapter configuration handle, not a mandated directory, database, schema, bucket or product. The same resource must support independent explicit logical namespaces for B10 (physical mapping is internal). |
| `provision(target, logger)` | Intentionally provision through actual backend startup/provisioning. Return usable service and authoritative storage identity established at provisioning. The test stores that identity and the requested namespace independently. Reprovision must reject or preserve existing acknowledged data. |
| `reopen(binding, logger)` | Invoke actual ordinary startup with the selected resource, logical namespace, and independently retained expected identity and expected namespace. No implicit provisioning or fallback. A mismatch must be rejected before exposing a service. Do not reread the current resource to replace the independently expected identity. |
| `graceful_stop(binding)` | Complete normal shutdown of the actual persistence boundary after its service context closes. For a process-local backend fully stopped by its context, no further action is needed. For external persistence, perform a real graceful stop, retaining the configured durable resource. Ordinary reopen reestablishes the relevant service without provisioning. A subsequent stop of an already-stopped shared service is harmless. A client disconnect alone does not qualify a persistence-service restart. |
| `is_provisioned(target)` | Independently observe whether namespace provisioning exists, without opening, initializing or altering it. Used to detect erroneous implicit creation. |
| `unavailable(target)` | Make the intended isolated resource genuinely unavailable for the startup attempt, then restore access. Do not simulate a passing rejection by throwing a test-only error in place of backend behavior. |
| `crash_boundary(binding)` | Declare the actual persistence boundary before writing: the writer process if it owns the durability boundary, or an external storage service if persistence occurs elsewhere. Supply a nonempty diagnostic description identifying the process/service and failure mechanism. |
| `crash_external_storage(binding)` | For a remote/external persistence boundary, abruptly terminate the relevant isolated storage service without graceful shutdown, cleanup or a delay before interruption. Use a bounded mechanism. Ordinary reopening may restore availability of the same resource after interruption, with independent identity verification and no provisioning. |

The adapter may normalize the actual explicit startup or reprovision rejection to the test-only `StartupRejected` exception. Only translate known genuine rejection outcomes. Never turn arbitrary exceptions or missing implementation into a rejection to pass a negative test. Test resources and production implementations must have bounded I/O, startup, shutdown and interruption mechanics. The shared process harness bounds receipt waits and subprocess lifetimes.

Group B creates distinct interpreter processes using [persistence_worker.py](../../tests/blob_storage/persistence_worker.py) and the same adapter composition imported in each process. Resource and namespace locators and independently retained expected identity travel via explicit JSON plans; no shared in-memory backend instance is used. Reserve worker stdout for acknowledgement frames and send safe diagnostics elsewhere. The worker gets the injected independent logger. The parent retains original bytes separately, reads each receipt, and on B03 initiates the declared interruption immediately following the final acknowledgement, without validating content or requesting graceful cleanup first. For an external backend the adapter must actually terminate the persistence service; killing the writer client alone is insufficient. Report the chosen process/service and interruption mechanism during qualification. The child verifier reopens in a fresh process and verifies each receipt, content, metadata, replay and conflict. B02 ends the writer normally and completes graceful persistence shutdown before a new verifier starts. B03 uses abrupt SIGKILL for the writer and the adapter's abrupt external mechanism when necessary. These tests establish software-level crash behavior only.

Group B uses `PendingPersistence` exclusively for the unfinished fixture and strict XFAIL on the relevant test bodies. Once concrete persistence is supplied, execute all Group B cases with `--runxfail`; genuine implementation failures fail the suite. The architect reviews the result before removing pending expectations. The deployed backend must additionally satisfy the [container replacement, host reboot and physical power-loss procedures](blob-storage-group-b-qualification.md). These are not pytest skips and are not considered passed by harness tests. Retain the independently stored original oracle and actual interruption evidence. Do not run hardware interruption qualification on the development host.


## Group C concurrency adapter

The [Group C requirements and traceability](blob-storage-group-c.md) preserve the existing application-facing operations and Group A/B acceptance suites. Group C uses the existing `create_persistence_adapter()` composition point in [backend.py](../../tests/blob_storage/backend.py) and the same real backend and [PersistenceAdapter](../../tests/blob_storage/persistence_contract.py) contract as Group B. The collection-only Group B fixture raises PendingPersistence during unfinished provisioning. Group C uses that narrow pending exception, so supplying the real persistence adapter also activates the concurrency assertions. No parallel production service or new public interface is required. The [test supervision infrastructure](../verification-infrastructure.md) independently bounds the entire invocation, including resource allocation, provisioning, operations, graceful shutdown and disposal. The controller retains its operation-specific watchdogs.

The controller launches the [worker](../../tests/blob_storage/concurrency_worker.py) in real separate interpreters. Depending on the test it opens a single shared instance, independently constructed instances in one process, or one instance per process. Each caller has independent input/output streams. A prepare/armed/go coordination phase and thread barrier precede public calls, without waiting at a backend lock or making progress depend on a competitor entering the backend. The worker uses the actual configured service and injected recorder. No persistence or commit mechanism is mocked. The controller preserves original operations, receipts and observed outcomes. The contributor may supply backend-specific scheduling instrumentation in the fixture if needed; keep private names and instrumentation out of the architect-owned assertions. No production inspection API is required.

Routine Group C:
```bash
uv run --locked pytest -rxX tests/blob_storage/test_group_c.py tests/blob_storage/test_concurrency_harness.py
uv run --locked pytest --runxfail -vv tests/blob_storage/test_group_c.py tests/blob_storage/test_concurrency_harness.py
make check
```

Extended local checks are excluded from routine pytest discovery by the normal marker selection:
```bash
uv run --locked pytest -o addopts='' -m blob_concurrency_extended -rxX tests/blob_storage/test_group_c.py
uv run --locked pytest -o addopts='' -m blob_concurrency_extended --runxfail -vv tests/blob_storage/test_group_c.py
```

See [watchdogs, budgets, traceability and history limits](blob-storage-group-c.md#verification-tiers). The initial measured specification status is 18 normal harness passes, 19 routine strict expected failures and 6 additional extended expected failures. These counts do not qualify a real backend. On randomized failure the seed and observed history are reported and the controller retains history JSON in the owned test directory. A search-budget limit is a failed/inconclusive verification, never a pass.

The same controller accepts explicit non-secret worker-launch commands for [extended networked and mandatory independent-host qualification](blob-storage-group-c-qualification.md). Contributor and infrastructure owners must supply the actual intended deployment, topology and bounded remote ownership/cleanup. Networked containers may exercise a useful intermediate boundary. Actual independent physical hosts are required before distributed acceptance. Do not claim their qualification from local processes or a synthetic checker. Group B specification acceptance similarly does not close concrete backend, reboot or power-loss qualification.


### Supervised lifecycle and ownership

The contributor implements the existing persistence adapter, including isolated disposable resource creation and disposal. The generic supervisor creates a dedicated POSIX group, contains ordinary local workers and descendants, preserves diagnostic artifacts and terminates the scope even after an original parent exits. Launch ordinary local subprocesses with inherited session/group membership. A separately managed container or remote disposable service remains adapter-owned; record its non-secret unique identity and targeted remediation before allocation using the helper described in the [ownership guide](../verification-infrastructure.md#ownership-and-reuse). Bound every external cleanup attempt. Shared deployed storage remains infrastructure-owner controlled, even when a test client fails.

For example, a synthetic disposable resource can be named with an invocation UUID and recorded before provisioning; its cleanup targets that exact resource. Never replace a failing real backend with a mock or disable supervision. For networked verification use the [host-local supervised launcher](blob-storage-group-c-qualification.md), preserve its artifacts, and verify actual transport disconnect and external cleanup behavior on authorized infrastructure. The [maintainer runbook](../verification-infrastructure.md#maintainer-runbook) gives commands, deadlines, evidence locations and outcome interpretation. Group A/B have not been migrated to the new supervisor.


## Group D fault-injection adapter

Implement the real [FaultAdapter](../../tests/blob_storage/fault_contract.py) in [fault_backend.py](../../tests/blob_storage/fault_backend.py), using the same real PersistenceAdapter as Groups B and C. The [Group D specification](blob-storage-group-d.md#fault-adapter-and-ownership) defines exact fault classes and evidence. The contributor selects how to mutate the genuine committed payload or metadata, interrupt the actual connection, and restore/dispose of the exact owned resource. Record non-secret before/after fault evidence, affected boundary, namespace and UUID. Preserve original authoritative metadata for payload corruption; never fake expected errors. If a particular corruption is impossible to express, raise the specific pending fault capability and bring the architecture and evidence to architect review.

For example, a synthetic isolated resource may contain an acknowledged payload with a retained digest. Mutate one byte of its genuine stored representation without changing the authoritative digest, then allow the architect-owned scenario to retrieve it. A real integrity exception or proven exact transparent recovery meets the contract. The adapter must not choose the outcome. For a network interruption, hold the connection fault until actual access is observed, then restore it so an implementation that waits for restoration can complete.

Use the [supervisor runbook](../verification-infrastructure.md#maintainer-runbook) and [Group D commands](blob-storage-group-d.md#commands-and-evidence). All new scenarios run inside supervised scopes; keep local processes contained and explicitly record uniquely owned external resources. [D21](blob-storage-group-d-qualification.md) requires actual independent physical hosts and bounded host-local supervision, while Group B hardware qualification remains separate. Never inject faults into shared or production storage. The pending adapters are collection-only, and strict expected failures are not qualification. Do not modify the architect-owned assertions to accommodate implementation behavior.


## Group E security boundary

The [Group E work package](blob-storage-group-e.md) defines the separate application enforcement service and security dependency contracts. Continue implementing the raw BlobStorageService against its existing storage contracts. The raw port stays internal, independent of application principals, evidence and policy. The future composition root must pair the actual configured raw storage with its authoritative namespace and inject genuine authentication, authorization and logging into the protected boundary. Test probes belong exclusively in verification.

An authorized store retains the same namespace-scoped key and may return the existing receipt to a write-only caller. Retrieve and inspect require an independent read grant. Application permission governs external callers, while service credentials establish the application's identity to infrastructure. Coordinate with the infrastructure owner to prevent external bypass of application authorization. Group E tests qualify enforcement with independent doubles. Actual backend, credentials, policy and deployed network boundaries require separate qualification.
