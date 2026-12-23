# Blob storage Group D — Fault handling, corruption and transaction recovery

[ADR 0006](../adr/0006-blob-storage-group-d.md) records D-D1–D-D10. The accepted [Group A contract](blob-storage.md#group-a-contract), [Group B durability](blob-storage-group-b.md), [Group C concurrency](blob-storage-group-c.md) and [test process supervision](../verification-infrastructure.md) remain authoritative. This executable specification awaits the real backend and genuine fault adapters.

## Commitment, response and recovery

A successful store means the entire input, UUID, original size, digest and key association are durably and atomically committed. The service cannot acknowledge incomplete ingestion. Internal staging is not a publicly committed object. A caller may lose a response after commitment, so absence of acknowledgement by itself cannot establish rollback.

```mermaid
flowchart TD
    U[Upload original bytes using key K] --> I[Ingest complete input]
    I -->|Failure before complete input| N[No complete commitment]
    I --> C[Atomic durable commitment]
    C -->|Response received| A[Caller retains original receipt]
    C -->|Response lost| Q[Caller outcome uncertain]
    N --> R[Replay K with original bytes]
    Q --> R
    R -->|Already committed| E[Original receipt]
    R -->|No committed request| F[One new durable commitment]
```

For example a caller submits key K and bytes X, then the connection fails. On replay with K and X the service either returns the original committed UUID or establishes the commitment that had not occurred. A later replay must return the same receipt. If X is known committed, replay with different bytes Y conflicts. If commitment was unobserved, Y can succeed only if no conflicting commitment existed; successful resolution fixes the authoritative value.

Input failure before EOF must be distinguishable from a durable commitment with a lost response. A failed retrieval does not modify stored bytes or their association; an output stream may contain a prefix because caller-owned destinations may not seek or roll back. Treat a destination from any failed retrieval as invalid. Underlying stream failures retain a meaningful cause, either propagated directly or through BlobUnavailableError.

## Integrity and failure classification

Successful retrieval verifies the original byte count and SHA-256 digest. A changed byte with unchanged length demonstrates why length alone is insufficient. Streaming verification may discover an error after delivering bytes; it must then fail explicitly. Metadata inspection validates available authoritative facts, but does not need to read every byte. A malformed identity or association must not be represented as a new logical object. A plausible but incorrect digest or length may be detected during retrieval. The service cannot promise detection of coordinated modification of both content and its authoritative reference.

| Public failure | Meaning |
| --- | --- |
| BlobNotFoundError | No such logical identity in the namespace. |
| BlobConflictError | Request key already has different committed content. |
| BlobIntegrityError | Known committed object or its authoritative facts are detectably corrupt or inconsistent. |
| BlobUnavailableError | Backend unavailable or operational failure prevents completion. |

A missing physical payload belonging to a known committed identity is an integrity problem. A disconnected backend may not be able to determine whether a logical ID exists and must report unavailability rather than invent absence. A process or channel that ceases to exist cannot necessarily return an exception. A temporary network outage can legitimately delay operations or cause explicit unavailability; durable, logically published receipts retain their meaning. Test watchdogs bound verification, not production response times.

If a redundant representation genuinely recovers the exact original bytes and all original metadata, successful retrieval may be valid. Otherwise corruption causes explicit integrity failure. Do not rewrite the original digest to match corrupted content or generate a replacement UUID. There is no requirement for automatic repair, scrubbing, replication or staging reclamation.

## Fault adapter and ownership

The architect controls the scenario, assertions and independent input oracle. The contributor supplies the actual backend via the existing PersistenceAdapter and the additional [FaultAdapter](../../tests/blob_storage/fault_contract.py) through [fault_backend.py](../../tests/blob_storage/fault_backend.py). The adapter operates only on uniquely attributable disposable storage. No production interface contains fault methods.

| Capability | Mechanism and evidence required |
| --- | --- |
| Caller input or output failure | Architect-owned deterministic borrowed streams produce a prefix then raise; no storage mechanism mocked. |
| Worker interruption | Real independent process, inherited owned group; input gate records observed consumed bytes or EOF boundary. For backend interruption, select the actual persistence boundary with PersistenceAdapter.crash_boundary and crash_external_storage where applicable. |
| Lost acknowledgement | Writer stores through the real service and writes the generated receipt to the independent controller. Controller deliberately withholds it from the logical external caller and kills the writer. This tests loss after generated receipt, separately from interruption before receipt generation. |
| TRUNCATE / MODIFY | Remove bytes or modify bytes while retaining authoritative metadata; MODIFY must include length-preserving mutation. |
| MISSING_PAYLOAD | Remove the accessible payload while retaining the committed identity/metadata where the real representation permits. |
| LENGTH / DIGEST | Change authoritative content length or digest independently of actual payload. |
| IDENTITY / ASSOCIATION | Introduce a malformed or inconsistent logical identity or key association while preserving other facts where possible. |
| unavailable | Existing PersistenceAdapter makes intended resource genuinely unreachable and restores it. |
| disconnect | FaultAdapter interrupts actual storage access during ingestion; the controller releases its input gate, adapter observes that active access encountered the interruption, then restores connectivity. This does not require the blocked operation to finish before restoration. |

FaultEvidence identifies namespace, blob identity where applicable, affected boundary and independently observed non-secret before/after descriptions or fingerprints. A no-op does not supply evidence of mutation. Retain actual mechanism evidence when transparent exact recovery is observed. Do not fabricate successful or failing API responses. An architecture where a requested corruption cannot be meaningfully injected requires architect review with evidence; it is not a passing or skipped capability. The service is already open before targeted corruption, so fail-closed startup does not prevent exercise of the public operations. Keep corrupt conditions active during observations and dispose of the test resource afterward. Shared infrastructure is never owned by virtue of a connection. A shared physical outage may temporarily affect both namespaces; after restoration unrelated logical state must remain intact.

All backend callbacks run inside the [supervisor](../verification-infrastructure.md). New workers inherit the scope and cannot detach. Record externally managed resources before acquisition and bound cleanup. A process crash on a remote client alone is not storage-server interruption. D08 independently interrupts immediately after each selected receipt with no artificial flushing delay, carrying forward the Group B finding. The B03 acceptance body remains unchanged.

## Required diagnostic events

Use the accepted injected [OperationalLogger](operational-logging.md), component `blob_storage`, meaningful sanitized message and ERROR or CRITICAL severity for detected failures.

| Event | Trigger | Safe context |
| --- | --- | --- |
| blob_storage.integrity_failure | Detected corrupt content or metadata | namespace, blob_id if known |
| blob_storage.backend_unavailable | Known storage access failure | namespace, blob_id if applicable and known |
| blob_storage.input_stream_failure | Input ingestion failure | namespace |
| blob_storage.output_stream_failure | Destination write failure | namespace, blob_id |
| blob_storage.recovery_failure | Detected failed recovery or startup | namespace |

Use known identifiers as canonical UUID strings, never raw payload, raw request keys, credentials, authentication tokens or sensitive connection strings. Use safe exception details and retain the underlying diagnostic cause. The logger tests independently verify event categories, delivery FAILED and canary exclusion from submitted diagnostic text and context. A process killed before logging cannot be required to emit a record. Operational delivery does not alter storage outcome or substitute for durable audit.

## Acceptance and traceability

The fixed [scenario registry](../../tests/blob_storage/fault_entrypoint.py) invokes [fault cases](../../tests/blob_storage/fault_cases.py) through [pytest entries](../../tests/blob_storage/test_group_d.py). Self-tests in [test_fault_harness.py](../../tests/blob_storage/test_fault_harness.py) use synthetic processes and histories only.

| Case | Executable test / procedure | Decisions |
| --- | --- | --- |
| D01 | test_d01_input_failure_before_ingestion | D-D1, D-D3, D-D10 |
| D02 | test_d02_input_failure_during_ingestion | D-D1, D-D3, D-D10 |
| D03 | test_d03_output_failure | D-D3, D-D10 |
| D04 | test_d04_interrupted_new_write | D-D1, D-D2, D-D9, D-D10 |
| D05 | test_d05_incomplete_process_termination | D-D1, D-D2, D-D9, D-D10 |
| D06 | test_d06_lost_acknowledgement | D-D2, D-D9, D-D10 |
| D07 | test_d07_conflicting_uncertain_retry | D-D2, D-D6, D-D10 |
| D08 | test_d08_individual_acknowledgement_crash | D-D1, D-D2, D-D9, D-D10 |
| D09 | test_d09_previously_acknowledged_state | D-D1, D-D3, D-D8, D-D10 |
| D10 | test_d10_payload_truncation | D-D4, D-D5, D-D7, D-D8, D-D9, D-D10 |
| D11 | test_d11_payload_modification | D-D4, D-D5, D-D7, D-D8, D-D9, D-D10 |
| D12 | test_d12_missing_acknowledged_payload | D-D4, D-D5, D-D7, D-D8, D-D9, D-D10 |
| D13 | test_d13_metadata_corruption | D-D4, D-D5, D-D7, D-D8, D-D9, D-D10 |
| D14 | test_d14_corrupted_replay | D-D4, D-D5, D-D7, D-D8, D-D9, D-D10 |
| D15 | test_d15_unavailable_before_operation | D-D5, D-D6, D-D7, D-D9, D-D10 |
| D16 | test_d16_interruption_during_operation | D-D1, D-D2, D-D5, D-D6, D-D9, D-D10 |
| D17 | test_d17_concurrent_failure | D-D1, D-D2, D-D3, D-D8, D-D10 |
| D18 | test_d18_namespace_failure_isolation | D-D4, D-D5, D-D6, D-D8, D-D9, D-D10 |
| D19 | test_d19_diagnostics (also D10–D15) | D-D3, D-D5, D-D7, D-D9, D-D10 |
| D20 | test_d20_repeated_recovery | D-D1, D-D2, D-D3, D-D6, D-D8, D-D9, D-D10 |
| D21 | [Distributed interruption qualification](blob-storage-group-d-qualification.md) | D-D1, D-D2, D-D5, D-D6, D-D8, D-D9, D-D10 |
| D22 | test_d22_suppressed_assertion | D-D10 |

| Decision | Reverse coverage |
| --- | --- |
| D-D1 | D01, D02, D04, D05, D08, D09, D16, D17, D20, D21 |
| D-D2 | D04–D08, D16, D17, D20, D21 |
| D-D3 | D01–D03, D09, D17, D19, D20 |
| D-D4 | D10–D14, D18 |
| D-D5 | D10–D16, D18, D19, D21 |
| D-D6 | D07, D15, D16, D18, D20, D21 |
| D-D7 | D10–D15, D19 |
| D-D8 | D09–D14, D17, D18, D20, D21 |
| D-D9 | D04–D06, D08, D10–D16, D18–D21 |
| D-D10 | D01–D22; test_fault_process_orchestration, test_group_d_dependency_boundaries and accepted supervisor tests |

## Oracle and verification limits

The independent [recovery model](../../tests/blob_storage/fault_model.py) retains definitely acknowledged objects, possible complete values for uncertain requests, and original intended values for known incomplete requests. The Group C sequential model checks identity, digest, size and immutability for observed receipts. An observed conflict must have a possible earlier complete commitment; the verifier does not presume every lost response rolled back or committed. Complete replay and subsequent observations resolve the uncertainty. The bounded scenarios resolve one uncertain key at a time; the model does not explore arbitrary multi-key uncertain concurrent histories. An unresolved request fails verification as inconclusive. Group C's bounded history checker remains unchanged for completed operation histories. Neither model proves every possible execution or observes unenumerable hidden staging IDs.

D22 exercises the actual Group C resource and pytest result boundary using a synthetic suppressing context. The configured scenario preserves and re-raises an escaping assertion if contributor resource cleanup suppresses it. Intentionally caught verification exceptions remain legitimate. Generic exception handling and supervisor ownership are unchanged.

## Commands and evidence

Run from the repository root:

```bash
uv run --locked pytest -rxX tests/blob_storage/test_group_d.py tests/blob_storage/test_fault_harness.py
uv run --locked pytest --runxfail -vv tests/blob_storage/test_group_d.py tests/blob_storage/test_fault_harness.py
uv run --locked pytest -o addopts='' -m blob_fault_extended -rxX tests/blob_storage/test_group_d.py
uv run --locked pytest -o addopts='' -m blob_fault_extended --runxfail -vv tests/blob_storage/test_group_d.py
uv run --locked pytest -vv -s tests/test_support/test_supervisor.py
make check
make test-postgres
```

Routine selection excludes the extended markers for both Group C and Group D. Extended Group D covers additional fault positions, larger and additional individual object types, concurrent failure and seeded recovery sequences. Use `--basetemp` with a new disposable directory for evidence. Retain supervision ownership/stage/result/cleanup files, writer plans, boundary markers, generated receipts, fault evidence, original exception trace, and seed/operation trace on failure. The existing centralized watchdogs bound routine and extended lifecycles at 120 and 180 seconds respectively, with explicit bounded overrides described in the [runbook](../verification-infrastructure.md#maintainer-runbook). Actual backend budgets and distributed performance remain unqualified.

PendingPersistence means unfinished provisioning; PendingFaultInjection means a named fault mechanism is unfinished. Only those exact pending outcomes at documented stages are expected failures. A failed assertion or cleanup must remain a failure. Unexpected passes are strict failures until architect review. Existing A–C specification acceptance does not qualify the real backend. Deployment qualification is mandatory where applicable and remains outstanding.
