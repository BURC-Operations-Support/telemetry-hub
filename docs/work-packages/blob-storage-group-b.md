# Blob storage Group B — Persistence, durability and recovery

Group B extends the [accepted Group A public contract](blob-storage.md#group-a-contract). The lead architect defines externally observable durability and recovery requirements. The contributor implements and qualifies the concrete backend and its infrastructure. [ADR 0003](../adr/0003-blob-storage-group-b.md) explains the rationale and delegated choices. Shared `BlobStorageService` operations, UUID, original SHA-256, byte length, and idempotency behavior remain compatible with Group A.

## Approved requirements

### D-B1 — Persistence across interruptions

An acknowledged store survives graceful shutdown/restart, complete process recreation, abrupt process termination without cleanup, container replacement where applicable, host reboot and sudden host power loss followed by reboot. The physical power-loss guarantee assumes the underlying storage media remain operational and the storage stack honors its durability commitments. No acknowledged write may depend on later graceful shutdown, destructors, background flushing or post-acknowledgment actions for durability.

Process crash and container replacement tests do not establish physical power-loss resilience. Qualify the relevant persistence boundary and deployment using the [separate procedures](blob-storage-group-b-qualification.md).

### D-B2 — Durable acknowledgment semantics

Successful return from `store` is a durability commitment for the original binary content, logical blob UUID, original size and SHA-256, request key association, and every other internal fact required to recover the public contract. Partial durability is not successful acknowledgment. Storage mechanisms are implementation choices. A request interrupted before receipt delivery may or may not have committed. Group D will separately qualify in-flight interruption and broader uncertain outcomes.

### D-B3 — Persistent idempotency

The [Group A idempotency semantics](blob-storage.md#idempotency) survive D-B1 interruptions. Identical replay of an acknowledged key returns the original receipt; conflicting content raises the defined conflict error and preserves the original; distinct keys retain distinct logical identities, including identical content. Idempotency associations do not automatically expire. Physical deduplication may preserve shared bytes internally without collapsing logical objects.

### D-B4 — Logical namespace isolation

A logical namespace identifies an organizational or data ownership boundary such as a robot, experimental system or application. It is configured explicitly at composition and need not correspond to a particular physical storage layout. Independently configured namespaces isolate retrieval, modification and request-key associations. PostgreSQL-backed metadata and blob storage must accept the same authoritative logical namespace semantics from composition without direct dependency on a PostgreSQL client from generic blob storage. Future relational representation and cross-store synchronization are architect-led designs. Isolation establishes a structural boundary; authentication and authorization have separate requirements.

### D-B5 — Integrity after recovery

Recovery preserves original UUID, exact original bytes, byte length, SHA-256 and request association. Verification uses original synthetic bytes and independently retained acknowledged identities and associations outside the backend and relevant failure domain. Compare receipt/inspection length and digest with independently calculated facts. Object existence alone cannot qualify recovery. Corruption detection, scrubbing and repair remain separate work.

### D-B6 — Physical redundancy and disaster recovery

Qualify persistence and recovery while underlying durable storage remains operational. Physical redundancy, storage hardware, replication topology, backup and recovery after media destruction belong to the distributed infrastructure work package. Group B sets no RAID, replication-factor, consensus, filesystem, product, backup destination or node-placement requirements.

### D-B7 — Explicit runtime configuration

Composition supplies the intended resource, logical namespace and dependencies. Source-controlled schemas, safe examples and conventional non-sensitive defaults may document expected configuration. Deployment-specific settings identify the actual persistent resource. Sensitive credentials are supplied through appropriate secret management. No deployment-specific location or credentials may be hard-coded in service implementation. A conventional internal mount path does not replace explicit actual persistent resource configuration. Concrete backend-specific inputs remain outside the public BlobStorageService contract.

### D-B8 — Storage identity, provisioning and fail-closed startup

Intentional provisioning of a new namespace and ordinary reopening of existing storage are different operations. When reopening, verify the intended persistent resource identity and logical namespace against independently retained expected values. Unavailable, incorrectly selected, unexpectedly uninitialized or bound-to-incompatible-identity resources must produce explicit rejection before a usable service is exposed. Do not silently initialize an empty replacement or fall back to temporary or in-memory storage. Reprovisioning must not silently destroy acknowledged data. Storage identity format, provisioning mechanism and internal catalog implementation are contributor choices.

## Integration acceptance suite

The executable behavioral tests are in [test_group_b.py](../../tests/blob_storage/test_group_b.py). The [test-only adapter contract](../../tests/blob_storage/persistence_contract.py) adapts actual backend composition to these assertions. It introduces no public storage API fields. The same concrete backend qualifies Groups A and B.

### Requirements-to-tests matrix

| ID | Executable test or deployment qualification | Approved requirements | Expected evidence |
| --- | --- | --- | --- |
| B01 | test_b01_graceful_restart | D-B1, D-B2, D-B5 | Empty, binary, valid image objects exactly recovered after actual normal persistence shutdown/reopen |
| B02 | test_b02_independent_process_recreation | D-B1, D-B2, D-B3, D-B5, D-B7 | Separate writer and verifier interpreters and graceful persistence shutdown, retained original receipt/content oracle, all facts and replay |
| B03 | test_b03_abrupt_process_termination | D-B1, D-B2, D-B3, D-B5, D-B6 | Actual termination at declared persistence boundary after final receipt, fresh verifier and complete oracle comparison |
| B04 | [Container replacement](blob-storage-group-b-qualification.md#b04--container-replacement) | D-B1, D-B2, D-B3, D-B5, D-B7, D-B8 | Actual deployment container replacement with same intended persistent resource and verification oracle |
| B05 | test_b05_stable_blob_identifiers | D-B2, D-B3, D-B5 | Original UUID preserved, including equal-byte distinct logical uploads |
| B06 | test_b06_bitwise_recovery_integrity | D-B1, D-B2, D-B5 | Original empty, one-byte, binary, PNG/BMP, compressible and seeded poorly compressible multichunk bytes |
| B07 | test_b07_metadata_recovery_integrity | D-B2, D-B5 | Original acknowledged UUID plus independent length and SHA-256 |
| B08 | test_b08_idempotent_replay_after_recovery | D-B2, D-B3, D-B5 | Empty/nonempty original receipt and exact content on replay |
| B09 | test_b09_idempotency_conflict_after_recovery | D-B2, D-B3, D-B5 | Conflict for differing content, preserved original object and receipt |
| B10 | test_b10_namespace_isolation | D-B3, D-B4, D-B5, D-B7 | Same key in independent namespaces, different content, foreign lookup rejected, operations isolated across two reopen cycles |
| B11 | test_b11_repeated_recovery | D-B1, D-B2, D-B3, D-B5 | Four cycles introducing new objects and validating every prior acknowledgment |
| B12 | test_b12_seeded_model_based_persistence[20261222, 60217] | D-B1, D-B2, D-B3, D-B5 | Independent request/content model, required operations and 36 seeded random steps, full validation at every restart, seed and trace on failure |
| B13 | test_b13_reopen_intended_storage | D-B2, D-B5, D-B7, D-B8 | Explicit configured target with independently retained provisioning identity and namespace |
| B14 | test_b14_reject_wrong_binding[identity, namespace] | D-B4, D-B5, D-B7, D-B8 | Wrong resource or namespace rejected before service exposure; original objects and request associations in both stores unchanged |
| B15 | test_b15_reject_unavailable_resource; test_b15_reject_uninitialized_resource | D-B1, D-B5, D-B7, D-B8 | Actual resource unavailable or uninitialized, reopen rejected before exposure, no implicit initialization; original storage recovered |
| B16 | [Host reboot](blob-storage-group-b-qualification.md#b16--host-reboot) | D-B1, D-B2, D-B3, D-B5, D-B6, D-B7, D-B8 | Acknowledged oracle held externally, actual reboot evidence, same resource verified afterwards |
| B17 | [Physical power loss](blob-storage-group-b-qualification.md#b17--physical-power-loss) | D-B1, D-B2, D-B3, D-B5, D-B6, D-B7, D-B8 | Authorized real power interruption, externally retained oracle, hardware/stack evidence and correct recovery |
| B18 | test_b18_explicit_provisioning | D-B4, D-B5, D-B7, D-B8 | Reopen of uninitialized target rejected with no side effects, explicit provisioning succeeds, repeated provisioning refuses or preserves all data |

### Decision coverage

| Decision | Tests and qualifications |
| --- | --- |
| D-B1 | B01, B02, B03, B04, B06, B11, B12, B15, B16, B17 |
| D-B2 | B01–B09, B11–B13, B16, B17 |
| D-B3 | B02–B05, B08–B12, B16, B17 |
| D-B4 | B10, B14, B18 (structural isolation, no authorization qualification) |
| D-B5 | B01–B18, including independent receipt and original bytes in deployment oracle |
| D-B6 | B03, B16, B17 boundary limitations and [infrastructure qualification](blob-storage-group-b-qualification.md#separate-infrastructure-qualification) |
| D-B7 | B02, B04, B10, B13–B18, adapter configuration and deployment evidence |
| D-B8 | B04, B13–B18, explicit provisioning and independent binding checks |

B01–B03, B05–B15 and B18 comprise 18 executable behavioral cases and await the concrete backend. The [harness checks](../../tests/blob_storage/test_persistence_harness.py) establish the test dependency boundary, actual child-process control, oracle validation and logical identity oracle. They supply no evidence of durable storage. B04, B16 and B17 are identified separately as outstanding deployment qualifications. Container replacement is applicable when the actual deployment uses containers. Its applicability must be documented; no durability case may be skipped merely because a backend fails it.

## Scope and review

D-B1–D-B8 resolve the durability, restart, request lifetime and namespace semantics previously deferred in Group A. No Group A functional requirement is weakened. No PostgreSQL client/schema, cross-store coordination, authentication, authorization, in-flight comprehensive fault tests, repair, replication, backup, image processing or additional operational subsystems are introduced. See [contributor guide](blob-storage-contributor.md#group-b-persistence-adapter) for lifecycle adaptation and verification commands. The lead architect owns this matrix and shared assertions. The contributor supplies the concrete implementation and evidence for applicable deployment qualifications.
