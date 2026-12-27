# PostgreSQL client infrastructure work package

Telemetry Hub is BURC's on-premises robotics telemetry, computing, and storage platform. The application and PostgreSQL server may run on separate hosts. PostgreSQL will support future telemetry persistence and structured internal audit workloads. This assignment covers the client infrastructure those implementations will use. The lead architect defines the logical telemetry and audit data models separately.

## Ownership and boundaries

Own the client implementation in `src/telemetryhub/infrastructure/postgres/` and its unit and integration tests. The existing `telemetryhub.postgres_adapter.PostgresAdapter` import remains a compatibility alias. The standalone `scripts/verify_postgres_adapter.py` is the development Compose connectivity probe. The disposable integration test also uses Psycopg directly. These probes establish that PostgreSQL is reachable and identify the server session. Neither exercises unfinished adapter behavior.

The lead architect owns the logical telemetry and audit models, application-facing persistence contracts, semantic transaction boundaries, configuration and secrets, composition, and cross-subsystem dependency direction. The architect also owns the approved V1 SQL strategy and audit semantics. You own client implementation choices within those constraints. Propose any decision that changes another subsystem's contract through the [architecture ADR convention](../architecture.md#todos-and-architecture-decisions).

| Layer | Responsibility |
| --- | --- |
| Application services | Apply use-case rules and coordinate approved semantic units of work. |
| Domain-specific persistence contracts | Describe the operations services need. The architect will define them when the relevant logical requirements are approved. |
| Concrete domain persistence | Implement those operations using parameterized SQL internally. This work follows the shared contracts. |
| PostgreSQL client infrastructure | Own connection, lifecycle, execution, and transaction mechanics. This is the initial assignment. |
| PostgreSQL server infrastructure | Own server operations, storage, deployment, and administration. These are separately scoped responsibilities. |

## Approved constraints

- Use **Psycopg 3 and explicit, parameterized SQL**. Keep access to PostgreSQL-specific SQL capabilities. Bind runtime values as parameters and use safe Psycopg identifier composition when a dynamic identifier is genuinely required. V1 excludes ORMs, query builders, and equivalent homegrown abstractions.
- Keep Psycopg types, connections, and generic SQL execution behind concrete persistence implementations. Future application-facing persistence operations express domain intent and must remain independent of driver types.
- Support atomic work spanning multiple persistence operations. Individual operations must participate in a caller-owned semantic transaction rather than commit independently. The design must explain commit, rollback, exception propagation, and cleanup. Selected audit records may share a transaction with state changes. Diagnostic and other audit records may require a path that survives rollback.
- Preserve `PostgresAdapter(*, config: PostgresConfig, credentials: PostgresCredentials)`. Use only these explicit inputs. Keep import and unstarted construction free of infrastructure I/O. Configuration files, process environment, and deployment identity are resolved at the process boundary. Avoid logging or serializing credential-bearing objects.
- Bootstrap will construct and acquire the resources it owns and register their release with its existing resource lifecycle. The client implementation owns the internal mechanics. Application services use approved persistence dependencies without acquiring pools or managing infrastructure-wide lifetimes.
- Use the configured host, port, database, and timeout. Production may use remote endpoints and has no assumed shared filesystem, machine, or orchestration platform. Compose is the development and test environment.

## Milestones and acceptance

| Milestone | Work and observable acceptance |
| --- | --- |
| **1. Design investigation** | Propose the sync or async model, connection and pool ownership, timeout and recovery policy, transaction shape, and error handling in a short ADR. Compare realistic alternatives and include small experiments when they inform a trade-off. Identify integration consequences and obtain approval for shared decisions before implementing them. |
| **2. Connectivity and lifecycle** | Implement explicit acquisition using the supplied settings and credentials. Verify connectivity and identity. Demonstrate a bounded failure with invalid credentials or an unavailable endpoint, deterministic cleanup after normal completion and failed initialization, and secret-safe errors. Import and unstarted construction remain I/O-free. |
| **3. Transactions and concurrency** | Implement the approved mechanism for explicit commit and rollback, exception propagation, and safe concurrent access. Demonstrate several operations sharing one atomic unit and no partial effects after rollback. Show bounded acquisition under contention, whether the chosen design uses a pool or another mechanism. |
| **4. Reliability and integration tests** | Exercise success, failure, cleanup, contention, and recovery on disposable PostgreSQL. Verify that injected failures preserve their meaning and leave usable resources or release them as designed. Keep unit tests service-free and separately mark database integration tests. |
| **5. Integration and operations guidance** | Document how bootstrap will acquire and release the client, including the shutdown order for any workers or asynchronous resources. Provide runnable examples and describe timeout, concurrency, and failure limits. Demonstrate the approved interface without requiring the full Telemetry Hub application. Actual bootstrap wiring requires architect coordination. |

### Design questions

- Which of synchronous and asynchronous Psycopg best fits likely callers and the expected concurrency? Which acquisition and shutdown contracts would each require?
- When would pooling improve the workload? Who should own it, what bounds apply to acquisition and use, and how should exhaustion or broken connections surface? Which failures might permit recovery, and which should propagate without retry?
- How can multiple operations share a connection and transaction without exposing driver types across the application boundary? How will you test rollback, cleanup, and error propagation?
- What cursor and connection ownership rules suit small operations, future bulk ingestion, and analytical retrieval? Keep future SQL features available without inventing their application operations.
- What health verification and diagnostics distinguish an unhealthy server, invalid credentials, an exhausted pool, and a failed operation? What should maintainers be able to verify without exposing credentials or sensitive data?

### Auditability and local recovery handoff

Follow [ADR 0008](../adr/0008-diagnostic-reliability-and-autonomous-recovery.md), the [reliability invariants](../reliability-invariants.md) and the [revised implementation sequence](reliability-infrastructure.md#implementation-sequence). In the client role, consume approved injected diagnostic and health interfaces. Preserve authoritative database errors and transaction outcomes. Expose safe lifecycle and failure observations under the approved contracts. A future relational destination fulfils its own delivery, confirmation and idempotency contract and must not become a dependency of the client that emits diagnostics about its failure. Verify the operational dependency graph against REL-01 and REL-02, including the same-client failure case.

Keep connections and recovery under explicit client ownership. Expose bounded factual observations of local recovery and progress where justified, including applicable retry epochs, outcomes and verified reconciliation for watchdog assessment and later supervisory coordination. Support explicit commitment outcomes and idempotent operation semantics where declared. Preserve compatibility with [native or managed backup and recovery](../adr/0013-recovery-authority-and-disaster-recoverability.md#d-r9--deployment-independent-backup-strategy). Later recovery policy must be able to respect local ownership and obtain safety-critical intervention accounting independently of PostgreSQL availability.

The client must support atomic persistence of approved audit records with selected state transitions. The architect determines which audit and provenance records participate in a transaction and which observations must survive rollback. These are separate from operational logging. Existing constructor and compatibility behavior remain the baseline until an explicit shared contract revision is approved. See [RD-09 and related decisions](../reliability-decisions.md) and the [internal audit architecture](../architecture.md#internal-auditability). Recorder implementation, relational architecture and persistence integration remain separate work.

### Scope after this assignment

Domain persistence implementations, physical schema, migrations, indexing and partitioning, PostgreSQL server configuration, and production administration are subsequent work. Backup, recovery, and replication proposals should be coordinated with infrastructure specialists. Logical telemetry and audit schema design, API and blob storage implementation, distributed orchestration, production audit persistence, and changes to shared architecture without approval are outside the initial assignment.

## Developer workflow

From the repository root:

```bash
make help
make setup
make test-postgres
make check
make ci
```

`make setup` initializes and checks the ordinary Compose development environment. To run only unit tests with host Python 3.14 and uv, use `uv run --locked pytest`. The default pytest selection excludes `postgres_integration`. Existing `make check` and `make ci` still start the ordinary Compose environment for the existing checks. `make ci` also runs its existing development database connectivity probe.

`make test-postgres` requires Docker with Compose. It selects `tests/integration/postgres/` with `-m postgres_integration`. Each run builds a runner with locked dependencies, allocates a uniquely named Compose project, waits for PostgreSQL TCP readiness, and runs on an internal network with no host database port. It uses a disposable in-memory database, synthetic credentials, and a read-only checkout mount. It ignores the repository's `.env` and does not join the developer database network. On success or failure, it removes its own test project resources and preserves the originating command failure. Build cache and the shared PostgreSQL base image can be reused.

Place service-free tests under `tests/` and disposable database fixtures and tests under `tests/integration/postgres/`. Select the marker explicitly only through the disposable test command. The current integration test verifies credentials, database identity, and Psycopg parameter binding. Add tests for substantive client behavior as it is implemented. Full application integration tests remain a separate future layer.
