# ADR 0006 — Blob storage fault handling and integrity

Status — D-D1–D-D10 are architect-approved. Groups A–C and the test process supervisor are the accepted specification baseline. Concrete backend fault recovery and deployment qualification remain outstanding.

## Context

[ADR 0002](0002-blob-storage-group-a.md) establishes immutable logical identities and request idempotency. [ADR 0003](0003-blob-storage-group-b.md) requires durable acknowledgement of the complete logical state. [ADR 0004](0004-blob-storage-group-c.md) requires linearizable public operations. [ADR 0005](0005-test-process-supervision.md) establishes independent test lifecycle supervision. Group D covers failures before, during and after logical commitment and addresses the prior review findings regarding individually acknowledged crash trials and suppressed assertions.

## Decisions and rationale

| Decision | Accepted commitment and rationale |
| --- | --- |
| D-D1 | Atomic interrupted writes. Complete original input and all identity, content, metadata and request associations commit together or remain uncommitted. Partial ingestion cannot become a successful logical object. Internal staging may remain invisible. |
| D-D2 | Uncertain outcomes. The response and durable commitment are distinct events. A lost response may follow commitment; identical replay resolves the same logical request. A known committed association always wins subsequent conflict. |
| D-D3 | Stream failure. An input failure before EOF cannot commit incomplete content. Output failure may leave partial caller-owned output; prior committed state and the request association remain unchanged. Preserve actionable causes. |
| D-D4 | Integrity. Successful retrieval checks original length and SHA-256. Equal-length changes evade length checks, and existence establishes neither completeness nor integrity. Inspect validates observable authoritative metadata without necessarily hashing the payload. A coordinated change to payload and its authoritative digest may evade detection without an independent trusted oracle. |
| D-D5 | Failure classification. Preserve BlobNotFoundError and BlobConflictError; add BlobIntegrityError and BlobUnavailableError. Known corrupted data differs from unknown identity, and inaccessible backend data cannot be represented as missing. Exception delivery may itself be impossible after process or channel loss. |
| D-D6 | Network interruption. Temporary unavailability is permissible when required to preserve consistency and durable acknowledgement. Recovery preserves acknowledged content and resolves uncertain requests by replay. No partition protocol or production timeout is mandated. |
| D-D7 | Diagnostics. Inject the existing OperationalLogger. Distinguish integrity, availability, input, output and recovery failures using safe structured events. Delivery failure cannot mask the storage outcome. |
| D-D8 | Recovery and repair. Transparent recovery of exact original acknowledged content and metadata is permitted. Destructive replacement, overwriting or hiding known corruption is prohibited. Scrubbing, repair implementations, redundancy and staging reclamation remain separate concerns. |
| D-D9 | Controlled fault injection. Test-only adapters affect actual storage and network mechanisms in disposable resources. Independent verification retains original input and receipts. Public storage APIs cannot expose test manipulation. |
| D-D10 | Verification containment. Use the accepted independent process supervisor, bounded lifecycle, explicit ownership and host-local supervision. Local worker termination is not proof of remote persistence failure or remote cleanup. |

## Alternatives and consequences

Definitive rollback on lost acknowledgement would permit duplicate logical objects after retry. Retrying with a new key would represent a different request. Hashing recovered bytes and treating that hash as authoritative would hide corruption; requiring whole-object buffering or a full hash on every inspection would impose unnecessary storage strategies. Returning missing-object errors on connectivity failure would hide acknowledged state. Mocking a fault response would test the mock rather than the actual commit or integrity mechanism.

The contributor retains freedom over genuine storage technology, journalling, internal staging, transfer strategy, integrity implementation, coordination, transparent repair and fault instrumentation. The approved contract adds only the two public exception types and clarified failure semantics. The [Group D work package](../work-packages/blob-storage-group-d.md) is authoritative for acceptance cases, adapter responsibilities and diagnostic names. Its [deployment qualification procedure](../work-packages/blob-storage-group-d-qualification.md) preserves mandatory independent-host evidence and applicable outstanding Group B hardware qualification. No new relational policies, production retries, replication, audit, watchdog or repair infrastructure are adopted.
