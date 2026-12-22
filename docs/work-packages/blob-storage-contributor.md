# Blob storage Group A contributor guide

Start with the [Group A contract](blob-storage.md#group-a-contract) for required behavior and [ADR 0002](../adr/0002-blob-storage-group-a.md#rationale-and-trade-offs) for the reasoning behind it. The [work-package ownership table](blob-storage.md#ownership) distinguishes accepted constraints, architect-owned semantics, implementation choices and later decisions. Implement the [`BlobStorageService` Protocol](../../src/telemetryhub/blob_storage.py) in the [contributor workspace](../../src/telemetryhub/infrastructure/blob_storage/). The protocol is structural, so an implementation can implement the three methods without inheriting it.

## Backend fixture and lifecycle

The shared acceptance bodies in [tests/blob_storage/](../../tests/blob_storage/) are architect-owned because they define behavior expected of every backend, independently of implementation. Keeping construction in the contributor-owned [backend composition point](../../tests/blob_storage/backend.py) allows a different implementation to exercise the same assertions without coupling those assertions to storage internals.

Replace the collection-only `create_backend` context manager body with construction of the concrete implementation and its dependencies. Import concrete backend modules at module scope in this file so ARCH03 covers their import behavior. Keep construction and resource acquisition inside the context manager. The factory receives a unique empty temporary directory and an explicitly supplied `OperationalLogger`. A concrete implementation must borrow the logger and call its application-facing interface. If resources are acquired, register cleanup immediately (for example, with an ExitStack). Yield a usable `BlobStorageService` only after setup succeeds. Stop work and release owned resources during teardown, including when an assertion fails or setup partially succeeds.

[`conftest.py`](../../tests/blob_storage/conftest.py) creates a unique directory beneath pytest's temporary path for every factory invocation. The directory can directly hold test storage or supply a unique namespace seed for an isolated external endpoint. External storage must be disposable, explicitly configured and isolated from production, developer and parallel-test data. Derive unique names for external resources from the supplied unique directory or equivalent isolation. Ensure cleanup removes only resources owned by the fixture. Independent factory calls in ARCH04 and ARCH05 must support simultaneous isolated namespaces. Choose the storage technology, internal data structures, layout and transfer strategy within the approved contract. If external infrastructure is necessary, document explicit test setup, readiness and cleanup commands. Keep import and fixture collection independent of external acquisition.

The fixture injects a [harness recorder](../../tests/blob_storage/harness.py) that captures severity, event, component, message and an independent context snapshot. A22 verifies the empty-object warning and A23 supplies a recorder returning FAILED. ARCH05 supplies two separate recorders and checks their diagnostic isolation. The recorder implements the accepted application-facing logging Protocol and keeps the acceptance oracle independent of the concrete logger.

## Execution and status

From the repository root, with Python 3.14 and uv:

```bash
uv sync --locked
uv run --locked pytest -rxX tests/blob_storage
uv run --locked pytest --runxfail -vv tests/blob_storage
uv run --locked pytest -rxX
make check
```

The collection-only implementation raises `PendingBlobStorage` at each unimplemented storage operation so the reviewed suite can collect while accurately exposing absent functionality. Today the ordinary run reports 49 strict expected failures and three passing architecture checks. The `--runxfail` run reveals all 49 specific pending failures. The marker permits only that particular unfinished-capability exception, so unrelated setup, assertion and implementation exceptions remain failures. Strict unexpected passes identify completed behavior that requires architect review and marker removal.

Once the concrete backend is supplied, run the suite with `--runxfail` and demonstrate that every Group A case passes against that implementation. A mock or in-memory test substitute can exercise consumers or harness logic, but it cannot establish the actual backend's behavior. The contributor modifies the backend composition file and concrete implementation while keeping the acceptance test bodies intact. Confirm the unmarked ordinary suite after the architect reviews the qualification evidence and removes the pending allowances.

## Acceptance design and additional verification

- A01 checks the stream's current position and preservation of surrounding bytes. A18 and A19 check non-seekable input and short reads. A24 uses a write-only destination that accepts at most one byte per call, verifying complete ordered delivery without imposing an internal chunk size or write-loop strategy.
- A03 creates valid PNG and BMP image files and compares original bytes. A04 sizes are representative test cases without establishing production limits.
- A17 keeps a separate model of expected original content by logical ID and the association between distinct request keys and IDs. Receipts supply identities but the test calculates expected length and checksum from synthetic inputs. Each seeded sequence exercises creation, retrieval, inspection, identical replay, conflicting replay and unknown IDs, then rechecks retained contents and request mappings. This exposes history-dependent errors that isolated examples could miss. Failure notes include the seed and operation trace for reproducibility.
- ARCH01–ARCH03 qualify the available contract and fixture import boundaries today. ARCH04 and ARCH05 also require the actual backend to establish namespace isolation and diagnostic injection.

Add implementation-specific tests independently for chosen backend configuration and lifecycle, resource ownership and cleanup, internal data layout or catalog invariants, error translation, integrity checking and backend-specific transfer behavior. These complement the common suite and can inform later requirements without changing its acceptance semantics. Future durability, concurrent behavior, fault handling, authentication and performance guarantees must be qualified under their [respective Groups B–F](blob-storage.md#independent-future-qualification-groups).

Report actual commands, results, infrastructure conditions and limitations to the architect before integration. The Group A acceptance suite establishes sequential functional behavior only after the actual configured backend passes.
