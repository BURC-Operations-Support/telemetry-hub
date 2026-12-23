# ADR 0002 — Blob storage Group A logical contract

Status — Group A specification, including A01 and A24 amendments, is the accepted architectural baseline for Group B. Concrete backend qualification remains outstanding.

## Context

Telemetry Hub needs opaque immutable binary storage with independently qualified backend implementations. An application may associate the same bytes with different observations, decisions, or derived outputs. These associations must survive changes in how and where bytes are stored. Domain metadata and cross-store consistency require architect-led design.

## Decision

The [Group A contract](../work-packages/blob-storage.md#group-a-contract) defines a synchronous, stream-oriented `BlobStorageService` with store, retrieve and inspect operations. The service assigns logical UUIDs. Callers supply request idempotency keys. Distinct requests have distinct identities, previously successful requests can be replayed with identical content, and conflicting replay preserves the original object. Content facts describe original bytes. Borrowed streams stay open, successful transfer accounts for short reads and writes, and retrieval failure may partially modify the destination. Concrete storage receives an explicitly injected `OperationalLogger`.

The lead architect owns the public contract, acceptance-test changes and logical data architecture. The contributor owns concrete implementation and investigation, as described in the [work-package ownership and authority](../work-packages/blob-storage.md#ownership).

## Rationale and trade-offs

### Logical identity and idempotency

The storage service is the authority that assigns an identity and associates it with a completed object and its request key. If callers allocated blob IDs independently, the storage boundary would have to reconcile caller-chosen identities, competing assignments and potential collisions or attempts to reuse the ID of an immutable object. Centralizing assignment makes one component responsible for the mapping and its invariants. The caller has an upload request before it has a storage receipt, so the caller identifies that request with a key.

UUIDs offer a compact, portable value with broad language and relational database support, including PostgreSQL's UUID type. Future PostgreSQL-backed domain metadata can reference the returned blob UUID to associate observations and other application records with stored content. The logical UUID remains valid if the contributor changes object names, directories, host placement, storage technology or internal representation. No relational schema or cross-store foreign-key mechanism is implied.

Two observations may contain identical binary bytes yet represent distinct logical uploads with different provenance. Content-derived logical identifiers would merge their identities and make it impossible to distinguish those uploads solely by blob ID. A UUID represents a logical upload. A request key represents the caller's intent to carry out that upload once. A checksum represents its bytes.

The caller supplies and retains the request key because it knows whether a new invocation is a new logical request or a retry of one whose result is uncertain. For instance, a write can succeed and its receipt can be lost before the caller records the UUID. Supplying the original key on retry lets the service resolve the completed request and return its original receipt. Reusing the key with different bytes would reinterpret that request and potentially replace existing content, so the service reports a conflict. A different logical upload uses a different key. See the [worked retry example](../work-packages/blob-storage.md#idempotency) and the qualification limits for restart and concurrent retries.

### Original content facts, immutability and physical deduplication

SHA-256 describes the original byte sequence supplied by the caller. It allows an independent party to compute a digest from those bytes, compare it with the receipt or inspection value, and detect accidental content changes when verifying a subsequent transfer. Equal digests support content comparison, while the logical identity rules still distinguish separate uploads and require byte-identical replay. Original size allows callers to check the expected transfer length. It can differ from the physical storage consumed when an implementation compresses bytes or shares a physical representation across multiple logical objects.

The service owns both facts because it accepts and retrieves the content. Application-specific labels, relationships and provenance belong to the domain metadata boundary. Immutable logical objects make already-issued receipts, checksums and future metadata references stable over time. Changing an existing object's bytes could invalidate historical observations, derived outputs or provenance. Conflict rejection protects that invariant. Physical deduplication is a possible storage optimization: multiple logical identities may refer internally to one representation of identical bytes, provided each retains its own identity and original facts. The contract leaves deduplication and physical layout to the implementation.

### Streaming and lifecycle

A whole-payload byte-array interface would require callers to materialize every object in memory before transferring it. Streams allow incremental transfer of larger observations and accommodate files, generators and network-derived streams whose length may be unknown. The caller owns its stream because it may have opened it for other work, positioned it within a larger object, or need to reuse or flush it after the operation. A streaming source may have no seek or rewind capability, and a positive short read can reflect currently available bytes rather than EOF. A positive short write likewise acknowledges only the accepted prefix. Complete retrieval requires delivery of every original byte at the caller's supplied position, with surrounding destination bytes preserved. These rules protect the observable byte sequence while leaving internal transfer strategies flexible.

After an output error, arbitrary destinations may already contain delivered bytes. General rollback would require capabilities the minimal stream protocol cannot assume. The caller can choose a temporary destination if its use case requires atomic publication. Stream capability permits incremental transfer, but the Group A size cases do not measure peak memory or demonstrate bounded memory under production workloads. Group F will characterize those properties.

### Dependency inversion and diagnostics

The application-facing Protocol gives consumers a stable logical service independently of storage technology and deployment. Concrete storage can be replaced and qualified against the same executable specification. Separating generic blob storage from the PostgreSQL client preserves ownership of domain metadata and avoids binding arbitrary binary transfer to a specific relational dependency. Future application services may coordinate a blob receipt with relational metadata through approved domain contracts. Decisions about transaction boundaries, cross-store publication, incomplete work, audit and logical provenance belong to the lead architect because they govern multiple subsystems. See [internal auditability](../architecture.md#internal-auditability).

Explicit logger injection prevents storage from selecting a global diagnostic destination or constructing its own logging infrastructure. It also allows tests to observe the diagnostic contract independently and allows diagnostic destinations to evolve. Operational diagnostics are best-effort. A failed delivery should not reinterpret valid stored content as an unsuccessful upload or force a new logical upload. Transactional audit requirements are separate from this logger.

## Consequences and qualification

Group A specifies sequential functional behavior, configured namespace isolation, stream ownership and the required operational warning. The [contributor guide](../work-packages/blob-storage-contributor.md) explains how the same acceptance bodies qualify independent concrete implementations.

The contributor selects backend technology, internal data structures, physical layout, UUID version and transfer strategies within the approved contract. [ADR 0003](0003-blob-storage-group-b.md) resolves the durability, request lifetime and namespace deferrals for Group B without changing Group A functional behavior. Decisions affecting shared contracts, resources or deployment follow the [architecture ADR process](../architecture.md#todos-and-architecture-decisions). The [future qualification groups](../work-packages/blob-storage.md#independent-future-qualification-groups) reserve durability and restart behavior, concurrency and atomicity, fault recovery, authentication and authorization, and performance. Persistent catalog mechanisms, logical schemas, cross-store transactions and deletion/retention policy remain open where they affect shared semantics. Group B specifies persistent idempotency without automatic expiry. Group A alone cannot establish the later guarantees. Concrete functional behavior awaits successful qualification of the real backend.
