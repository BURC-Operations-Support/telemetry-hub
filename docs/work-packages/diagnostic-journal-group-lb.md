# Group L-B — Independent nonvolatile diagnostic journal

[ADR 0010](../adr/0010-independent-diagnostic-journal.md) records D-LB1–D-LB10. This implements the independent diagnostic retention boundary for IMPORTANT records from [Group L-A](operational-logging-group-la.md). Production bootstrap remains unavailable. The layer has no PostgreSQL, remote service or worker dependency.

## Composition and resource lifecycle

A composing owner explicitly provisions or reopens one SQLite journal and passes the application-facing `DiagnosticJournal` port to its controlled consumer. Normal operational producers keep using `OperationalLogger.submit`. Neither producers nor unrelated services acquire SQLite or own the journal.

```mermaid
flowchart LR
    App["Ordinary producer"] -->|"submit"| Volatile["L-A volatile admission"]
    Root["Composition owner"] -->|"owns explicit journal and lifecycle"| SQLite["SQLiteDiagnosticJournal"]
    Volatile -->|"take transfers responsibility"| Caller["Designated consumer"]
    Caller -->|"retain or reconcile through DiagnosticJournal"| SQLite
    SQLite -->|"after confirmed commit"| Caller
    Caller -->|"publish identity-matched evidence"| Receipt["L-A passive confirmation channel"]
```

Use an absolute host-local file path. `provision(config)` exclusively creates a new main file and a sibling `.writer-lock`, then verifies SQLite WAL and FULL and installs the internal format. Provision without an expected identity. Save the returned UUID independently in trusted deployment configuration. `reopen(config)` requires that identity, opens existing data without create mode, checks the application marker, schema version, schema, structural integrity and counters, then sets and reads back WAL and FULL. Wrong or absent resources fail explicitly. Failed setup releases acquired handles and preserves files for operator review.

Keep the main file, SQLite auxiliary files and writer-lock sibling at the configured location. SQLite owns its `-wal`, `-shm` and related recovery state. Do not copy or remove sidecars from an active resource. A stable ownership sidecar separates the nonblocking advisory flock from SQLite's own file locks. Never unlink it as a stale-lock remedy. A valid database with missing ownership metadata is refused. Flock coordinates compliant adapters using the same location. It does not exclude an external writer bypassing that policy. The owner uses and closes the journal on its opening thread, with no forked handle or independent-host access. SQLite lock conflicts fail without a busy wait. OS storage calls can still stall, so calls belong on the consumer side.

Use the existing optional YAML application configuration section. There are no journal environment or credential dependencies. This illustration uses synthetic paths and deliberately small example limits:

```yaml
postgres:
  host: synthetic-postgres
  database: synthetic
diagnostic_journal:
  path: /tmp/th-example/diagnostics.sqlite
  max_records: 32
  max_payload_bytes: 32768
  max_batch_records: 8
  # Set to the actual provisioned UUIDv4 before reopening.
  # expected_identity: 6f1ca780-294a-45ca-85fe-1ba499265cb8
```

Limits are explicit positive integers. Configure the parent directory before provisioning and include access controls, storage provisioning and recovery procedures in deployment qualification. These values set no production policy.

## Interface and failure behavior

| Method | Behavior |
| --- | --- |
| `retain(record)`, `retain_batch(records)` | Bounded single or atomic batch. Return identity-matched DURABLE evidence in input order after a successful FULL WAL commit. Exact pending duplicates consume no extra record or bytes. Conflicting IDs return CONFLICT and roll back batch changes. |
| `inspect(record_id)` | Return a verified immutable entry or reliable absence. Avoid any consumption side effect. |
| `reconcile(record)` | Read an exact existing record as DURABLE, report reliable absence or explicit conflict. Unavailable reads return UNCERTAIN. Close and reopen the intended resource before reconciling a commit exception. |
| `pending(limit=..., after=0)` | Return a bounded page ordered by local sequence and excluding the given cursor. Require a positive limit no greater than the configured batch count. A corrupt entry makes the requested page fail explicitly. A consumer may still inspect an unaffected known identity or request an independently valid range. |
| `retire(record_id, evidence)` | Require trusted matching PERSISTED evidence, verify the pending row, delete it and update accounting in the same transaction. Return confirmed historical retention and retirement after commit. Unknown or repeated retirement returns None and proves no previous outcome. |
| `usage()` | Return pending record count and actual serialized logical payload bytes. |

The concrete adapter implements context manager cleanup and exposes its resource `identity`. The portable store port raises `JournalError` with a safe `JournalFailure` class and affected record UUID when known. Record failures such as digest, content or identity mismatch differ from structural failure, inaccessible storage or uncertain commit. Callers receive no payload, path, SQLite error text or fallback log. No automatic repair, replacement, quarantine, eviction or salvage occurs.

## Format and transaction rules

The SQLite format has an application marker, schema version, one resource identity and usage row, and a pending table with a monotonic local sequence, unique UUID, format version, payload BLOB and digest BLOB. This is journal infrastructure. Local sequence enables bounded reads and is independent of authoritative data order and cross-host causality.

Format v1 uses canonical UTF-8 JSON with sorted string keys, compact separators, ASCII escapes and finite JSON numbers. All L-A fields appear. Absent optionals use JSON null while empty present data stays empty. Severity uses the enum name. UUID uses its canonical string. Exception frames are function/line pairs. Context arrays and objects recover as immutable tuples and read-only mappings. The SHA-256 BLOB covers the entire canonical payload including UUID and optional fields. Reads check version, digest, canonical shape and row/payload identity. The digest detects corruption and provides no authenticity against a coordinated rewrite.

A bounded transaction uses `BEGIN IMMEDIATE` and commits pending records and counters together. A rejected batch leaves existing rows and counters intact. A commit exception produces UNCERTAIN and disables further use of that handle. Reopen using the independently held expected identity. Confirm exact existing content or retry a reliably absent, still-owned prepared record. An unavailable or corrupted resource cannot establish a successful commit or loss. On a known absence after retirement the journal has no historical registry. L-C must manage downstream idempotency, uncertainty and retirement proofs without replaying completed records as new observations.

Record-count and serialized byte limits govern admission of additional records. Reopen checks the stored counters against actual row counts and payload lengths. Reducing either limit below existing occupancy leaves a valid journal accessible with degraded admission. Compare `usage()` with the configured limits to observe this condition. Inspection, bounded enumeration, reconciliation, exact idempotent repeats and retirement with matching downstream evidence remain available. The journal preserves unconfirmed records. Each addition must still fit both configured limits, and a batch that exceeds either limit rolls back in full. Normal admission resumes as verified retirement reclaims sufficient capacity. These logical limits do not impose a filesystem quota or cap the transient memory used while preparing a large record. SQLite's indexes, allocated pages and WAL files require additional space. The initial journal leaves SQLite’s normal reuse and checkpoint behavior in place. Production physical sizing, checkpoint policy and quota handling remain open.


## Failure classification and connection recovery

- `CAPACITY` is reserved for configured pending-record count or payload-byte refusal. `capacity_limits` identifies the dimensions exceeded by the rejected addition. Both use the established atomic capacity-waiting and retirement recovery policy.
- `STORAGE_FULL` is SQLite allocation refusal, including a controlled page limit. A usable, successfully rolled-back handle can retry on the independent journal backoff. This condition does not prove that the staging batch exceeds configured limits.
- `RECORD_TOO_LARGE` identifies a permanent SQLite `SQLITE_TOOBIG` representation refusal. `INVALID` continues to cover unsupported operation or malformed inputs. Automatic retries do not repair these conditions. Structural corruption or resource identity mismatch remain sticky unsafe conditions.
- Failed rollback or an interrupted commit invalidates the open handle. `UNCERTAIN` preserves the unknown transaction outcome. The journal coordinator closes that handle and reopens the same configured resource under its existing backoff. It verifies resource identity and reconciles the exact record before replay. Temporary reopen failure continues the retry discipline. Ordinary usable-connection refusal requires no reopen. The correction does not create a replacement resource or reclaim unconfirmed records.

Verified retirement, existing durability facts and producer isolation survive these paths. See [L-C4 component qualification](diagnostic-delivery-group-lc.md#l-c4-component-qualification).

## Evidence and controlled handoff

Taking an L-A entry transfers responsibility and frees its volatile slot. A controlled consumer explicitly calls `journal.retain(entry.record)` and publishes the returned evidence if the entry requested it. Never publish it before the journal returns. On failure or uncertainty the caller remains responsible for the prepared record, even when its volatile slot is free. Timing out a receipt does not cancel it. L-B proves the handoff manually in tests and leaves autonomous retry, scheduling and delivery to L-C.

The augmented receipt retains historical `journal_committed` and `journal_retired` facts alongside the latest observation. DURABLE implies commitment for existing L-A publishers. Retirement evidence first enters the channel as PERSISTED with both facts. Later uncertainty can coexist with established commitment or retirement. Pending/timeout cannot establish either fact. A known current loss can coexist with historical commitment, and cannot be inferred from retirement. The flags do not guarantee current integrity. The channel keeps identity matching and bounded observation without a durable status registry or a full downstream state machine.

## Qualification and traceability

See `tests/test_diagnostic_journal.py`. Real temporary SQLite resources cover ordinary close/reopen, actual WAL/FULL settings, logical limits, database page-limit refusal, record damage and structural damage. Controlled body exceptions and commit refusal are simulated faults. The uncertain outcome case executes a real SQLite commit and then simulates acknowledgement failure. The approved supervisor verifies a marked post-commit stage and a marked uncommitted batch before killing each owned process group. Neither exercises sudden power loss or host reboot. Deployment hardware, storage stack, physical quotas and filesystem behavior remain unqualified.

| Family | Public invariant and executable cases |
| --- | --- |
| LB01 | Explicit writer ownership and import independence, `test_lb01_injected_protocol_and_failed_owner_release`, `test_lb01_imports_have_no_ambient_resources_or_postgres` |
| LB02 | Explicit config, provision/reopen and effective configuration, `test_lb02_explicit_config_and_no_fallback_open`, `test_lb02_unavailable_wal_fails_without_downgrade_and_releases_resources` |
| LB03–LB04 | Complete immutable roundtrip, digest and canonical representation, `test_lb03_lb04_canonical_roundtrip_integrity_and_optional_fields` |
| LB05–LB06 | Idempotence, batch rollback and committed evidence, `test_lb05_lb06_atomicity_duplicates_and_conflicts`, `test_lb06_rolls_back_real_insert_when_transaction_body_fails`, `test_lb06_lb13_rejects_batch_after_inserting_first_new_row` |
| LB07 | Real commit boundary and no false evidence on failure, `test_lb07_lb16_acknowledgement_follows_real_commit`, `test_lb06_lb07_commit_refusal_keeps_receipt_pending` |
| LB08–LB09 | Post-commit and uncommitted process interruption, `test_lb08_lb09_supervised_process_interruption` |
| LB10 | True commit then lost acknowledgement, `test_lb10_post_commit_failure_is_reconciled_after_reopen` |
| LB11–LB12 | Bounded non-destructive paging and verified retirement, `test_lb11_lb12_nondestructive_paging_and_verified_retirement` |
| LB13 | Logical and physical SQLite-limit boundary, `test_lb13_byte_capacity_and_actual_sqlite_page_refusal`, `test_lb06_lb13_rejects_batch_after_inserting_first_new_row`. Supervised count, byte and dual-limit reductions, draining and guarded reopening, `test_lb13_reduced_capacity_allows_draining_and_resumes_admission`, `test_lb13_reduced_capacity_preserves_reopen_validation` |
| LB14 | Record and structural corruption, `test_lb14_corruption_refuses_record_and_preserves_unaffected`, `test_lb14_lb15_structural_damage_and_rollback_preserve_resource` |
| LB15 | Failure isolation and unrelated producer progress, `test_lb15_producer_progress_while_journal_writer_is_stalled`, `test_lb14_lb15_structural_damage_and_rollback_preserve_resource` |
| LB16 | L-A through real journal and retained evidence, `test_lb07_lb16_acknowledgement_follows_real_commit` |
