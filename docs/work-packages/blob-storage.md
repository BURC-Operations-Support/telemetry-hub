# Blob storage infrastructure work package

Telemetry Hub stores opaque binary observations and derived outputs. Application consumers use an architect-owned logical contract. Storage may run on separate hosts. Group A defines the executable functional specification for an independently implemented subsystem. [Group B](blob-storage-group-b.md) defines persistence, durability and recovery requirements under [ADR 0003](../adr/0003-blob-storage-group-b.md). [ADR 0002](../adr/0002-blob-storage-group-a.md) records the architectural rationale, alternatives and trade-offs.

## Ownership

| Authority | Responsibility |
| --- | --- |
| Accepted architectural constraints | Service-assigned logical UUIDs, idempotent logical uploads, original immutable binary content, stream-oriented transfer, explicit dependency injection and independent operational diagnostics. These invariants must be preserved. |
| Lead architect | Own the [application-facing contract](../../src/telemetryhub/blob_storage.py), shared acceptance tests, logical data architecture and cross-subsystem consistency. Changes to public signatures, metadata, failure semantics, diagnostic classifications, accepted invariants or acceptance assertions require architect approval. |
| Storage contributor | Investigate and select backend technology, internal data structures and physical layout within the approved contract. Choose transfer strategy, UUID version, implementation-specific reliability mechanisms, and optional physical deduplication. Own the [implementation workspace](../../src/telemetryhub/infrastructure/blob_storage/), concrete test composition, implementation-specific tests, reliability/performance characterization and coordination with authorized physical infrastructure investigation. |
| Composition root | Acquire and release shared resources, supply approved settings and credentials, and inject dependencies explicitly. The storage implementation owns its internal lifecycle mechanics. |

Propose changes affecting shared guarantees, significant infrastructure selections or cross-subsystem integration through the [architecture ADR process](../architecture.md#todos-and-architecture-decisions). The [independent future qualification groups](#independent-future-qualification-groups) identify requirements that still need architect-led design. Contributors have implementation flexibility within the accepted contract.

## Group A contract

The application-facing [`BlobStorageService` Protocol](../../src/telemetryhub/blob_storage.py) has synchronous operations.

| Operation | Successful result |
| --- | --- |
| `store(source: BinaryInput, *, idempotency_key: str) -> BlobMetadata` | Read original bytes through EOF and return the authoritative logical identity and content facts. |
| `retrieve(blob_id: UUID, destination: BinaryOutput) -> None` | Write every original byte to the supplied stream starting at its current position. |
| `inspect(blob_id: UUID) -> BlobMetadata` | Return the same content facts without returning binary contents. |

### Logical identity and immutability

- The storage service alone assigns a UUID to each distinct logical upload request. The UUID is the logical reference to the stored object and remains independent of its backend path, physical location or representation. UUID version is an implementation choice. See [identity rationale](../adr/0002-blob-storage-group-a.md#logical-identity-and-idempotency) for the intended use in future PostgreSQL-backed metadata.
- Distinct request keys create distinct logical UUIDs, including when original bytes are identical. Physical deduplication may be used internally if it preserves these logical identities. It is optional.
- Contents of a successfully stored object are immutable. Unknown UUIDs in retrieve and inspect raise `BlobNotFoundError`. Independently configured namespaces isolate objects and request mappings.
- Format-agnostic binary content, including empty objects, is valid. There is no image processing, encoding, transcoding or compression requirement. The tested sizes are representative cases without establishing a production limit.

### Idempotency

The caller supplies an opaque nonempty string idempotency key identifying one logical upload request within the configured storage namespace. Its interpretation is exact string equality. The caller retains the key to identify retries of the same request and uses a different key for a distinct upload. The blob UUID is assigned by the service and provided in the receipt.

Within the same namespace, identical replay of a previously successful key and content returns the original UUID and equal metadata. Conflicting replay raises `BlobConflictError` and preserves the previous object and metadata.

**Example — lost acknowledgment.** A caller begins an upload using the key `observation-upload-17` and a binary source. The service stores the bytes and assigns UUID `8f5a1d61-8cb3-4d74-9c16-50fe2048c571`, but the caller loses the acknowledgment carrying that receipt. The caller supplies a stream containing the same original bytes and retries with `observation-upload-17`. Because the first store succeeded and its request mapping remains available, the service returns that same UUID and metadata. It therefore creates no duplicate logical object. Reusing the key with changed content raises a conflict. Using a new key would identify a new upload and produce a new UUID.

Group A verifies this replay behavior within the configured operating namespace. [Group B](blob-storage-group-b.md#d-b3--persistent-idempotency) extends it across restart and recovery and excludes automatic expiry of idempotency associations. The [Group C specification](blob-storage-group-c.md) defines concurrent replay and atomic commitment. [Group D](blob-storage-group-d.md) specifies resolution of uncertain outcomes. Key validation limits remain separate.

### Storage metadata

Both receipt and inspection use the immutable `BlobMetadata` value.

| Field | Meaning |
| --- | --- |
| `blob_id: UUID` | Service-generated logical object identity, used for future retrieval and inspection. |
| `size_bytes: int` | Original nonnegative byte length, before any internal representation changes. |
| `sha256: str` | 64 lowercase hexadecimal digits of SHA-256 of the original byte sequence, independently calculable for integrity verification and content comparison. |

These facts belong to storage because it handles the original content. Original size can differ from physical storage consumption. The digest is a content fact and the UUID remains the logical identifier. Domain metadata, relationships and relational schema are architect-led separate designs. See [metadata and immutability rationale](../adr/0002-blob-storage-group-a.md#original-content-facts-immutability-and-physical-deduplication).

### Streams and outcomes

`BinaryInput` exposes blocking `read(size: int = -1) -> bytes`. Read from the current position through EOF (an empty bytes result). A positive short read is data and does not indicate EOF. No seeking, telling, known length, filesystem handle or rewinding is required. The stream position after an unsuccessful store is unspecified. On successful store, including identical replay, the remaining input has been consumed.

`BinaryOutput` exposes blocking `write(data: bytes) -> int`. The result is the number of bytes accepted from the offered prefix. Retrieve begins at the caller's current position without seeking or truncating. On success the complete original bytes have been written in order, existing destination bytes outside the overwritten region are preserved, and the position has advanced by the original content length for streams with a position. If a write accepts fewer bytes than offered, account for the remaining bytes before reporting success. A destination need only supply the approved write capability.

Caller-owned streams stay open on success and failure. Callers manage destination flushing, closure and any required external durability. Retrieval failure may leave a partial destination modification. No rollback or atomic destination-stream modification guarantee is approved. See [streaming and lifecycle rationale](../adr/0002-blob-storage-group-a.md#streaming-and-lifecycle).

An acknowledged store must be retrievable and inspectable within the configured service’s operating namespace. Operations report failure rather than successful incomplete content. Missing and conflicting requests have the explicit error classes above. [Group B](blob-storage-group-b.md#d-b2--durable-acknowledgment-semantics) specifies durability of the complete acknowledged object and its request association across interruptions. [Group C](blob-storage-group-c.md) requires linearizable individual operations, including immediate visibility after acknowledgement. [Group D](blob-storage-group-d.md) specifies interrupted-write outcomes, I/O failures, integrity and backend unavailability. The contract is synchronous and portable. A concrete backend may use internal asynchronous mechanisms while preserving the interface. Streaming enables incremental transfer, while bounded memory consumption and other resource limits require Group F measurement and qualification.

### Operational diagnostics

Concrete implementations receive an explicit injected `OperationalLogger` from the accepted [operational logging contract](operational-logging.md). When successfully creating an empty object, emit a WARNING with event `blob_storage.empty_object`, component `blob_storage`, a human-readable nonempty message and context containing `blob_id` (canonical UUID string) and `size_bytes` (integer zero). An identical empty replay may also emit this warning. Ordinary delivery outcomes including FAILED must leave successful storage, receipt and retrieval intact. Use safe diagnostic classifications and context. Avoid raw payloads and idempotency keys in logs. [Group D](blob-storage-group-d.md#required-diagnostic-events) specifies safe failure diagnostics. Audit and provenance remain separate. See [dependency inversion and diagnostic rationale](../adr/0002-blob-storage-group-a.md#dependency-inversion-and-diagnostics).

## Group A qualification

The lead architect supplies the executable tests under [tests/blob_storage/](../../tests/blob_storage/). A01–A24 qualify sequential functional behavior, stream ownership and transfer, identity, idempotency and the empty-object diagnostic. ARCH01–ARCH05 qualify dependency boundaries, import safety, configured namespace isolation and explicit logger injection. The source contains the application-facing contract and an import-safe infrastructure workspace. A test-only unfinished fixture raises a specific pending-capability exception. Pending tests use strict expected-failure markers. Architecture checks that need only available code are ordinary tests.

See the [contributor guide](blob-storage-contributor.md) for the isolated fixture, acceptance workflow and qualification procedure.

## Independent future qualification groups

| Group | Scope reserved for separate requirements and qualification |
| --- | --- |
| [B — Persistence and durability](blob-storage-group-b.md) | Approved persistence, durable acknowledgement, explicit provisioning/reopening, namespace and recovery requirements; integration and deployment qualification pending concrete backend. |
| [C — Concurrency and atomicity](blob-storage-group-c.md) | Approved concurrent access, linearizability, atomic publication, namespace isolation and finite-workload progress. Actual backend and independent-host qualification outstanding. |
| [D — Fault handling](blob-storage-group-d.md) | Approved interrupted transfers, outages, uncertain outcomes, corruption detection and recovery boundaries. D08 addresses the Group B individual-acknowledgement finding. Actual backend and deployment qualification outstanding. |
| [E — Authentication and authorization integration](blob-storage-group-e.md) | Independent application security contracts and namespace-bound authorization enforcement. Concrete security mechanisms and direct infrastructure access restrictions remain outstanding. |
| F — Performance characterization | Measured workload sizes, rates, bounded memory, throughput, latency, capacity and limits on representative infrastructure. |

Group A is a functional specification only. Group B now defines additional approved durability and recovery requirements; their actual qualification remains outstanding. Group C now defines approved concurrency requirements; its real backend and distributed qualification remain outstanding. Group D now defines fault handling and integrity requirements. Group E adds application-layer enforcement. Group F will characterize performance. Backend technology and internal physical layout are implementation choices within the contract. Deletion/retention, distributed topology, cross-store publication and relational metadata remain architect-led decisions where they affect shared contracts. Generic blob storage has no dependency on the PostgreSQL client. No production backend, catalog, database schema, authentication, API, or deployment functionality is delivered in the specification.

Internal auditability, logical transaction/provenance reconstruction, watchdogs and subsystem health monitoring remain separate architectural requirements. See [application architecture](../architecture.md#internal-auditability).
