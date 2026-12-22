# Blob storage infrastructure work package

Telemetry Hub is BURC's on-premises platform for robotics telemetry, computing, and storage. It will store binary observations and derived outputs, including objects large enough to need streaming. Storage and application processes may run on separate, heterogeneous hosts. Your assignment is to design and implement reliable binary persistence and retrieval behind an approved logical storage boundary.

The workspace is `src/telemetryhub/infrastructure/blob_storage/`. It currently contains only an import-safe package and a milestone TODO map. Start with design investigation and isolated experiments. The lead architect will establish the logical telemetry and audit data architecture, including object references and cross-subsystem consistency. You can investigate backend capabilities, failure modes, and trade-offs while that work proceeds.

## Ownership and boundaries

Own the storage subsystem's internal design, implementation, and isolated tests. Investigate backend and deployment alternatives, object identity and duplicate-write semantics, concurrency, streaming, and guarantees. Propose a coherent design through the [architecture ADR process](../architecture.md#todos-and-architecture-decisions).

The lead architect owns the composition root, configuration and secrets standards, logical telemetry and audit architecture, application-facing contracts, and cross-subsystem consistency. Coordinate changes that cross those boundaries before treating them as shared contracts.

| Layer | Responsibility |
| --- | --- |
| Domain telemetry models | Define application meaning, logical relationships, and association with an object reference. The lead architect owns this design. |
| Serialization and compression | Convert domain data to and from binary payloads independently of storage. |
| Logical blob persistence | Persist and retrieve binaries through an approved object boundary. Preserve V1 logical immutability. |
| Physical storage | Manage placement, backend metadata, devices, services, and recovery mechanisms behind the logical boundary. |

The proposed metadata split gives PostgreSQL authoritative domain metadata and relationships, and blob storage physical placement and backend-management metadata. The lead architect must approve logical reference ownership, publication ordering, and failure recovery across the database and blob store.

## Approved constraints and proposed design guardrails

**Approved V1 invariant:** The contents of an existing logical object are immutable. Conflicting writes must preserve its original contents, and transformed data uses a distinct object. Approved deletion, physical relocation, replication, tier migration, and backend maintenance may change placement or availability while preserving the contents of any surviving logical object. Content addressing is an option. The ADR must propose identity, conflicting and duplicate writes, deduplication if useful, and deletion semantics.

Keep resources and settings explicit. Bootstrap will own the resources it acquires and release them deterministically. The storage subsystem owns its internal lifecycle mechanics. Keep import and unstarted construction free of infrastructure I/O. Resolve environment, settings, and credentials at the process boundary. Avoid assumptions about hosts, filesystem layouts, shared devices, or network topology.

Investigate a logical object boundary that hides backend paths and placement. Keep the payload binary and format-agnostic. Compare conventional filesystems, mature open-source object stores, and distributed options as justified by the workload. Explain operational cost and any backend-specific behavior that could affect callers. A design should address atomic visibility, integrity, missing objects, concurrent access, incomplete writes, durability and acknowledgment, infrastructure outages, and recovery. Define bounded-memory transfer without presupposing a sync or async interface. Never acknowledge incomplete, corrupted, or uncertain persistence as confirmed success.

## Milestones and acceptance

| Milestone | Work and observable acceptance |
| --- | --- |
| **1. Storage architecture investigation** | Propose a backend and logical interface in a concise ADR. Compare alternatives for object identity, integrity, visibility, durability, acknowledgments, concurrency, streaming, lifecycle, failure recovery, and distributed deployment. Include workload assumptions and isolated experiments where useful. Identify logical design dependencies and obtain approval for shared decisions. |
| **2. Initial persistence** | Implement the approved read and write contract against the selected initial backend. Demonstrate binary round trips, immutable contents across duplicate or conflicting writes, and the approved missing-object result. |
| **3. Reliability and concurrency** | Implement approved integrity, streaming, concurrency, and cleanup behavior. Demonstrate that readers never see partial objects, interrupted writes have the documented outcome, simultaneous operations preserve immutability, and peak memory remains within the agreed limit. |
| **4. Integration and characterization** | Build a reproducible, isolated backend test environment. Run the relevant acceptance suite against the real backend and report throughput, latency, peak memory, test conditions, and observed failure and recovery behavior. Backend integration results become mandatory when production storage functionality is introduced. |
| **5. Integration and operations guidance** | Document public usage, guarantees and their limits, dependency injection, acquisition and shutdown, diagnostics, and operational requirements. Demonstrate the approved interface independently of the full application. Coordinate bootstrap wiring with the architect. |

### Design questions

- Which initial backend meets expected object sizes, ingest rates, and operational capacity? What workload assumptions would change the recommendation?
- How are identity and conflicts decided, including retries after ambiguous acknowledgments? What does an acknowledged write guarantee about visibility, durability, and integrity?
- How do readers and writers behave concurrently? Where are temporary data and checksums owned, and how are resources reclaimed after interruption or failure?
- What measurements demonstrate bounded-memory transfer, useful concurrency, and acceptable latency? How will results change over separate hosts?
- What failure modes need explicit detection or recovery? Which can be handled locally and which require coordination with the application and PostgreSQL?

### Candidate contract tests

These cases guide the ADR and subsequent red-green-refactor work. Executable tests follow approval of the interface and any backend-specific fixtures.

| Capability | Candidate check and decision to settle |
| --- | --- |
| Binary round trip | Write synthetic arbitrary bytes and retrieve exactly those bytes. Settle input and output stream ownership. |
| Immutability and conflicting writes | A different payload leaves the original object's bytes intact. Exercise duplicate writes and competing writers using the approved identity and conflict policy. Derived data uses a distinct reference. |
| Missing objects | Read an absent object and verify the approved error or result. |
| Integrity and interrupted writes | Introduce controlled corruption and interrupt a write. Verify that corrupted or incomplete data is never represented as confirmed success, readers see no partial object, and recovery follows the approved policy. |
| Cleanup | Check release of owned resources and temporary data after success, cancellation, and injected failure. |
| Concurrent operations | Exercise concurrent readers and writers. Verify the approved race outcomes and visibility guarantees. |
| Large-object transfer | Use a synthetic streamed payload larger than the agreed memory budget and measure peak memory for reads and writes. |
| Secret-safe diagnostics | Trigger failures with synthetic sensitive input. Confirm diagnostics identify the failure without exposing credentials or payloads. |
| Infrastructure unavailable | Inject an outage, including ambiguous persistence acknowledgment where feasible. Verify bounded behavior, explicit reporting, and the approved recovery outcome. |

### Internal auditability

Consider future audit events for creation, deletion, integrity failures, interrupted writes, replication, relocation, capacity conditions, recovery, and persistence acknowledgments. Preserve correlation with application operations. Keep diagnostics and fallback reporting available when storage or the network is unavailable, without recursive attempts to use a failing recorder or exposure of secrets and payloads. Audit dependencies will be injected after the architect approves the contract and event model. [Internal audit architecture](../architecture.md#internal-auditability)

### Non-goals and subsequent work

The initial assignment excludes telemetry and audit schema design, serialization and compression, API and database implementation, production audit persistence, cluster orchestration, and unapproved shared contract changes. Distributed replication, tiering, automated failover, capacity management, production deployment, and advanced recovery are subsequent work subject to approval. The initial design should state capacity and failure limits even when automated management is deferred.

## Developer workflow

From the repository root, use the existing commands.

```bash
make help
uv sync --locked
uv run --locked pytest
make check
make ci
```

The uv commands use host Python 3.14 and require no running storage or database service. The Make quality gates use the existing Compose development environment. There is no blob backend or blob-specific Make target in the scaffold. The import-safety test runs with ordinary tests. [Development prerequisites](../../README.md#get-started)

Use pytest's `tmp_path` for temporary assets and inject explicit doubles when a test needs another component. Follow the [testing convention](../architecture.md#engineering-and-testing) for pending approved contract tests. Run an expected failure as an ordinary test with `uv run --locked pytest --runxfail PATH`. No blob behavior test is marked expected failure today because its callable interface is still open.

After backend approval, establish a separate integration command using the isolation principles in the [PostgreSQL work package](postgresql.md#developer-workflow). Use synthetic data, isolated endpoints or directories, readiness checks where applicable, and teardown confined to resources the test owns. Keep developer and production objects outside test scope.
