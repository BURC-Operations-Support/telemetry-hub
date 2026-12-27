# Telemetry Hub application architecture

Telemetry Hub has a process entry point, a composition root, and an application lifecycle boundary. The installed package runs its smoke check today. The service command validates deployment inputs and reports that the API and application services are unavailable.

The historical phase-based roadmap is deprecated as an implementation sequence. Independent work packages follow the [revised implementation sequence and handoffs](work-packages/reliability-infrastructure.md). The previously proposed Phase 4A logical domain model is not adopted.

## Logical components

Solid arrows show implemented dependencies. Dashed arrows show intended dependencies once the corresponding contracts and implementations exist.

```mermaid
flowchart TD
    Entry["Console script or python -m telemetryhub"] --> CLI["cli.py"]
    CLI --> Smoke["Packaging smoke"]
    CLI --> Settings["Deployment environment, AppConfig, AppSecrets"]
    CLI --> Bootstrap["bootstrap.py · resource ownership"]
    Settings --> Bootstrap
    Bootstrap -. "construct and inject" .-> App["Application"]
    App --> Boundary["ServiceBoundary protocol"]
    Bootstrap -. "construct and inject" .-> API["API implementation"]
    API -. "implements" .-> Boundary
    API -. "calls" .-> Services["Application services"]
    Services -. "use" .-> Ports["Domain-specific persistence contracts"]
    Services -. "call protected operations" .-> AuthorizedBlob["AuthorizedBlobStorage"]
    AuthorizedBlob --> Authn["AuthenticationService protocol"]
    AuthorizedBlob --> Authz["AuthorizationService protocol"]
    AuthorizedBlob --> BlobPort["BlobStorageService protocol"]
    BlobInfra["Future concrete blob storage"] -. "implements" .-> BlobPort
    Bootstrap -. "construct and inject" .-> BlobInfra
    Persistence["Concrete domain persistence"] -. "implements" .-> Ports
    Persistence -. "uses" .-> Client["PostgreSQL client infrastructure"]
    Bootstrap -. "construct and inject" .-> Persistence
    Bootstrap -. "construct using explicit inputs" .-> Client
    Client -. "connects to configured endpoint" .-> Infrastructure["PostgreSQL server"]
```

The CLI owns command dispatch and resolves the deployment environment, config, and credentials. It passes validated objects to `bootstrap()`. Bootstrap will construct infrastructure, services, and the API in dependency order using explicit constructor arguments. Services will implement use cases against application-facing contracts. They receive their collaborators from bootstrap and never resolve environment variables, read settings files, or construct infrastructure clients.

## Physical deployment

Application composition assembles application dependencies and manages their lifetimes. Logical software architecture defines the behavior and contracts of those dependencies. Physical deployment determines where processes and data run or reside. Distributed administration operates and recovers the hosts, networks, storage, and services.

The application can connect to services on separate hosts through runtime-configurable endpoints and explicit credentials. Physical devices, host preparation, and operational control stay outside application contracts. The topology and failure guarantees remain open. The lead architect owns logical telemetry and audit semantics. [Distributed infrastructure work package](work-packages/distributed-infrastructure.md)

## Lifecycle and ownership

1. The process entry point opens the `bootstrap()` context with validated settings and credentials.
2. The composition root owns acquired resources through an `ExitStack`. Register cleanup immediately after each successful acquisition or enter the resource's context manager. Registration order must allow later dependencies to close before the resources they use.
3. Bootstrap yields an `Application` after construction completes. `Application.run()` delegates to the injected `ServiceBoundary.run()` for the lifetime of the service.
4. The service boundary stops the work it started before returning from orderly shutdown or propagating a failure. Exiting bootstrap releases registered resources in reverse order after normal return, run failure, interruption, or partial construction failure.

```mermaid
sequenceDiagram
    participant CLI
    participant Bootstrap
    participant Stack as ExitStack
    participant App as Application
    CLI->>Bootstrap: Enter with validated settings
    Bootstrap->>Stack: Register acquired resources
    alt Construction succeeds
        Bootstrap-->>CLI: Yield Application
        CLI->>App: Run the injected service boundary
        App-->>CLI: Return or raise
        CLI->>Bootstrap: Exit context
        Bootstrap->>Stack: Unwind registered resources
    else Construction fails
        Bootstrap->>Stack: Unwind registered resources
        Bootstrap-->>CLI: Propagate failure
    end
```

`ServiceBoundary.run(self) -> None` is a blocking **process boundary**. An implementation can drive a synchronous server or an asynchronous runtime internally. Readiness and event-loop ownership are decisions for the first concrete API and resource lifecycles. Any asynchronous resources will need explicit ownership, including acquisition and cleanup on the appropriate loop. The existing stack owns resources that expose synchronous context managers or cleanup callbacks.

### Shutdown and diagnostics

The process installs no signal handlers. With Python's usual SIGINT handler, an interrupt during composition, service execution, or context unwinding is delivered as `KeyboardInterrupt`. If it unwinds the service context and reaches the CLI handler, the CLI returns 130. A signal delivered before that handler is active, or a further interrupt during cleanup, has no application-level cleanup guarantee. SIGTERM has no graceful path into the Python context. A regular POSIX process terminates by default, and container PID 1 behavior can differ. Deployments cannot rely on either case to release Python-managed resources on SIGTERM.

Real service integration must define who handles both signals and how they request an orderly, bounded shutdown. The boundary should stop accepting work, drain or cancel active work according to policy, and finish its own activity before bootstrap closes borrowed resources. Bootstrap remains the sole owner of resources it acquired. Test both signals at the process boundary and verify shutdown under the deployment stop deadline, including the chosen behavior for timeout or repeated signals.

The composition root currently raises `ServiceUnavailableError` before acquiring anything. The CLI reports validation and service failures on stderr. Its generic unexpected-failure message protects sensitive driver or server details and is temporary. Before production, provide redacted operational diagnostics that identify the failure phase and support correlation while keeping credential values and sensitive exception payloads out of output.

## Operational logging and health

[ADR 0008](adr/0008-diagnostic-reliability-and-autonomous-recovery.md) approves the direction for observable, fault-isolated operation and controlled autonomous recovery. The [reliability invariants](reliability-invariants.md) define the target guarantees. The [work-package sequence](work-packages/reliability-infrastructure.md) identifies dependencies and verification responsibilities. The [decision register](reliability-decisions.md) records choices reserved for the Lead Software Architect.

### Accepted foundation

[ADR 0001](adr/0001-operational-logging.md) and the [foundation work package](work-packages/operational-logging.md) describe the retained synchronous logger and its sink-call delivery status. [ADR 0009](adr/0009-operational-logging-group-la.md) and [Group L-A](work-packages/operational-logging-group-la.md) define the separate hardened producer port with bounded volatile admission and optional independent evidence confirmation. `Application` and `AuthorizedBlobStorage` use the hardened port. Bootstrap does not yet assemble a production service graph or logging sink. Volatile admission confers no durable acknowledgement.

```mermaid
flowchart LR
    App["Application (optional logger)"] --> Port["OperationalLogger Protocol"]
    Blob["AuthorizedBlobStorage (required logger)"] --> Port
    Hardened["OperationalDiagnosticLogger"] --> Port
    Hardened --> Admission["DiagnosticAdmission Protocol"]
    Pool["VolatileAdmission"] --> Admission
    Legacy["StructuredLogger (legacy)"] --> Sink["LogSink Protocol"]
    Stream["StreamSink"] --> Sink
    Recorder["RecordingSink (tests)"] --> Sink
    Stream --> Output["Borrowed text stream"]
    Legacy --> Fallback["Separate borrowed fallback stream"]
```

### Approved logical responsibilities

These responsibilities can share a process, executable, container or host where the approved fault model permits. Boundaries protect authority and fault independence. They do not prescribe deployment units.

| Responsibility | Boundary |
| --- | --- |
| Operational logger | Records structured observations, diagnostics, exceptions and internal activity. Health assessment belongs to the watchdog, corrective action to policy and execution, and authoritative lineage to transaction provenance. |
| Diagnostic journal | Retains designated reliable diagnostics independently in nonvolatile storage while downstream confirmation is pending. The journal maintains integrity and bounded retention without interpreting record meaning. |
| Delivery and reconciliation service | Transfers records to configured destinations, handles acknowledgements, retries, backlog and reconciliation, and preserves record identity and meaning. |
| Watchdog | Pulls subsystem-owned facts and assesses declared capabilities independently of diagnostic persistence. [ADR 0012](adr/0012-watchdog-capability-assessment.md) defines its interpretation and authority boundaries. |
| Subsystem-local recovery | Resource owners perform their own ordinary retry, reopening and reconciliation within approved boundaries. |
| Recovery policy | One logical authority per application instance decides whether evidence warrants authorized intervention beyond subsystem-local recovery. |
| Recovery executor | Carries out allowlisted actions within granted authority and reports their outcomes. |
| Human-authorized integrity restoration | Authorizes consequential backup restoration, authoritative rollback and promotion after scoped verification and reconciliation. |
| External supervisor | Observes and supervises from outside the Telemetry Hub application process, including when the internal watchdog or process is disabled. |
| Audit service | Produces attributable records of actions, authority and outcomes under separate completeness, integrity and retention guarantees. |
| Transaction provenance | Establishes reliable provenance for authoritative data and transactions under separate transactional and durability guarantees. |

### Intended observation, delivery and recovery flows

The diagram is conceptual. Its arrows describe information and action flows, not calls, process placement or selected technologies. Composition owns the resource lifetimes and injects abstract dependencies. The persistence path must satisfy the [operational cycle prohibition](reliability-invariants.md#rel-01--dependency-direction-and-ownership).

```mermaid
flowchart LR
    Subsystems["Subsystems"] -->|"facts on watchdog request"| Watchdog["Watchdog"]
    Subsystems -->|"operational observations"| Logger["Operational logger"]
    Watchdog -->|"assessments and transitions"| Policy["Recovery policy"]
    Policy -->|"authorized actions"| Executor["Recovery executor"]
    Executor -->|"approved interfaces"| Subsystems
    Watchdog -->|"health observations"| Logger
    Policy -->|"selected actions"| Logger
    Executor -->|"attempts and outcomes"| Logger
    Logger -->|"diagnostics requiring durable retention"| Journal["Independent nonvolatile journal"]
    Journal -->|"pending records"| Delivery["Delivery and reconciliation"]
    Delivery -->|"idempotent persistence"| Destination["Configured destination"]
    Destination -->|"confirmation"| Delivery
    Delivery -->|"retire only confirmed records"| Journal
    Supervisor["External supervisor"] -->|"outside-process observation and supervision"| TH["Telemetry Hub application process"]
```

[ADR 0013](adr/0013-recovery-authority-and-disaster-recoverability.md) defines the recovery authority, progress-aware intervention hierarchy, integrity precedence and disaster recovery requirements. Recovery policy follows audit and provenance, the PostgreSQL client and relational architecture. Those dependencies establish decision evidence while preserving safe behavior when PostgreSQL is unavailable. Future recovery policy and execution must satisfy [REL-09](reliability-invariants.md#rel-09--authorized-recovery-and-external-supervision).

Systemd, Docker Compose restart mechanisms and other supervisors are illustrative deployment options. The architect has selected no supervisor or automatic action policy through this decision. The diagram shows diagnostic feedback. Authoritative intervention evidence has a separate [audit and provenance boundary](#internal-auditability). Future persistent relational operational log storage remains required. A relational adapter is a destination in the delivery architecture and does not own diagnostic semantics or determine health.

### Independent diagnostic journal

[ADR 0010](adr/0010-independent-diagnostic-journal.md) and [Group L-B](work-packages/diagnostic-journal-group-lb.md) provide one composition-owned SQLite journal behind `DiagnosticJournal`. Only designated consumer code takes and persists IMPORTANT L-A records. SQLite performs independent journal retention and never sits on an ordinary producer call path. Diagnostic delivery builds on this journal through a separate consumer boundary. Production wiring and deployment qualification remain separate work.

### Diagnostic delivery and reconciliation

[ADR 0011](adr/0011-diagnostic-delivery.md) approves separate L-C1–L-C4 work packages. [L-C1](work-packages/diagnostic-delivery-group-lc.md) supplies synchronous coordinator operations and a separate injected destination executor. L-C2 composes the two exclusive owners using bounded immutable mailboxes and explicit lifecycle control. L-C3 schedules bounded epochs, independent retry, weighted dispatch, pacing and capacity recovery over those owners. L-C4 closes physical SQLite storage retry and invalidated journal recovery gaps. Component qualification covers controlled process interruption, idempotent restart replay, retirement and combined failures with independent synthetic persistence. Production adapters and composition, deployment policy, hardware durability and supervisory recovery remain separate.

### Watchdog

[Group W-A](work-packages/watchdog.md) provides accepted synchronous capability assessment for injected local observations. [Group W-B](work-packages/watchdog.md#w-b-autonomous-monitoring) adds a single explicit-lifecycle worker, independently readable assessment publication and bounded change notification. [Group W-C](work-packages/watchdog-logger-integration.md) integrates passive component observations for the operational logger and completes the accepted watchdog component workstream. Production activation and integration of future persistence backends remain separate.

## External telemetry ingress and client SDK

Future external API ingestion requires a separately specified durable ingress spool for graceful degradation. If the watchdog assesses PostgreSQL authoritative persistence as unavailable, the API can route eligible incoming work to the spool under its own policy. The API owns authentication, authorization and request identity alongside admission, routing, acknowledgement, fallback and reconciliation of actual operation outcomes. Authorized recovery can act independently. After the watchdog observes genuine restoration evidence, the API can resume appropriate authoritative persistence and drain retained work. The API may use bounded degraded operation during authorized maintenance or recovery when justified by contention, consistency requirements or actual unavailability. Ordinary online backup does not require this. The API must handle actual failures and uncertain commits even after an AVAILABLE assessment. UNKNOWN or stale results, unresolved consequential failures and an unavailable watchdog require conservative fallback or bounded verification under the API’s own policy. Resume use of an affected capability on genuine supporting evidence.

The spool must provide substantial configurable but bounded retention and support eventual authoritative persistence and reconciliation, including large telemetry payloads. Storage technology remains open. Distinguish received, durably accepted and authoritatively committed requests. Preserve request identity and idempotence, bounded backpressure, explicit failures, and authentication, authorization and request context relevant to accepted operations. Durably accepted means all information necessary to recover that request is appropriately retained. Streaming and separate payload retention may be needed for images, video, ROS bags and bulk telemetry. Consider transaction manifests, payload storage, relational metadata and blob publication together. The architect owns cross-store publication and authoritative transaction semantics. These payloads stay outside the diagnostic journal.

A server-side spool can protect only telemetry the server received. Robot-side persistent buffering remains optional future work. The future BURC Telemetry Client SDK is an independently versioned Python library, initially for lightweight direct submission with explicit bounded timeouts and accurate acknowledgements. Base operation requires no local persistent buffer, hidden worker or uncontrolled retry. Dependency-inverted recording and optional buffered implementations are candidates for later design. Launchpad may integrate through optional dependencies and documented examples. Robot-side Python compatibility remains a separate decision. Group L-B does not implement ingress or SDK capabilities.

## Internal auditability

[REL-10](reliability-invariants.md#rel-10--separate-authoritative-records) separates attributable audit and transaction provenance from operational diagnostics. Their guarantees remain subject to [RD-08](reliability-decisions.md).

Telemetry Hub requires a structured, queryable internal audit trail to reconstruct its own activity, operational decisions, failures, recovery actions, and state evolution across machines. Operational software logs support troubleshooting. Internal audit records support reconstruction and accountability. Robot telemetry represents the behavior of external robots. Each concern has its own logical contract even if physical infrastructure is shared. Auditability does not require event sourcing. Reliable logical transaction and provenance records must support historical reconstruction of operations, inputs, decisions, state transitions and recovery outcomes. Their semantics are distinct from database-engine recovery logs such as PostgreSQL WAL. The lead architect will define the logical contracts, required guarantees and authoritative sources before persistence is implemented.

```mermaid
flowchart LR
    CLI["Process composition roots"] -. "construct and inject" .-> Recorder["Audit recorder and owned resources"]
    Producers["Application services, API, adapters, and workers"] -. "emit via injected contract" .-> Port["Future application-facing audit recording contract"]
    Recorder -. "implements" .-> Port
    Recorder -. "record and deliver" .-> Store["Queryable internal audit trail"]
    Recorder -. "report recording failures" .-> Diagnostics["Operational diagnostics"]
    Robots["External robots"] -. "produce" .-> Telemetry["Robot telemetry"]
```

Place the eventual audit and provenance contracts at architect-owned application-facing boundaries. Keep concrete persistence and delivery behind those boundaries. Producers receive explicit dependencies and leave record persistence and client construction to the appropriate owners. Each process composition root owns the recording resources it acquires and wires them into its local producers, including distributed workers. Define shutdown order and any required recording flush before closing dependencies such as a database or transport. No recorder or recording Protocol is wired today.

Candidate record fields include event classification, component and execution-node identity, service instance and software revision, occurrence and recording times, correlation and causation IDs, outcome, state transition, failure or recovery details, performance measurements, and structured event-specific metadata. These are inputs to the logical design.

- **Failure and delivery.** Decide how each event class behaves when the database, storage, or network is unavailable. Define durability, delivery and retry guarantees, and which state changes need transactional consistency with their audit records. Provide a bounded fallback diagnostic path when persistence fails and keep it independent of the failing recorder to avoid recursion.
- **Concurrent and distributed production.** Define the ordering guarantees and causal links needed to reconstruct activity across machines. Timestamps help describe when events occurred. Causal reconstruction also needs explicit relationships or ordering guarantees.
- **Data protection and operating costs.** Keep secrets and sensitive payloads out of audit records, including fallback diagnostics. Define access, retention, storage growth limits, and the acceptable recording cost for each event class.

The [audit and transaction provenance handoff](work-packages/reliability-infrastructure.md#audit-and-transaction-provenance) includes authoritative intervention evidence, independent safety accounting, integrity restoration and backup correlation. [D-R7](adr/0013-recovery-authority-and-disaster-recoverability.md#d-r7--recovery-accountability-and-provenance) defines the conceptual recovery record requirements.

## Internal health history

Future relational persistence of internal watchdog health history must support correlation with exceptions, operational failures, recovery interventions and transaction outcomes. Consider a latest persisted projection, meaningful capability transitions and sparse checkpoints where useful. The logical design must account for source observation and assessment timing, stable capability and resource identities, application instance, correlation, restrictions and unresolved consequential evidence. Per-poll persistence is not required.

Independent live watchdog publication must continue during relational history failure. The design must address retention and reconciliation of important history during authoritative storage outages. No health-history schema, separate journal or fallback mechanism is selected. See the [relational handoff](work-packages/reliability-infrastructure.md#relational-data-architecture).

## Backup and disaster recovery

[ADR 0013](adr/0013-recovery-authority-and-disaster-recoverability.md#backup-and-disaster-recovery) defines generation publication, independent failure domains, authorized restoration and cross-store reconciliation. Operational durability and disaster recoverability have different claims and qualification boundaries. The [distributed infrastructure work package](work-packages/distributed-infrastructure.md#failure-and-recovery) governs deployment evidence and resource placement.

## Blob storage

The architect-owned [Group A contract](work-packages/blob-storage.md#group-a-contract) defines a replaceable stream-oriented BlobStorageService. The storage service alone assigns stable logical UUIDs. Future PostgreSQL-backed domain metadata can refer to those UUIDs while storage independently controls physical placement and representation. The logical reference survives storage changes and retains its original-content meaning. The domain metadata schema, relationship semantics and cross-store publication and transaction policy remain architect-led design decisions.

Consumers depend on the application-facing Protocol and retain ownership of the streams they supply. Concrete storage receives the accepted OperationalLogger through explicit injection, making its diagnostics independently testable and keeping delivery failure separate from storage outcomes. Generic blob storage has no dependency on the PostgreSQL client, so backend changes do not impose a new relational dependency on consumers. The [decision rationale](adr/0002-blob-storage-group-a.md#rationale-and-trade-offs) explains identity, idempotency, immutability, content facts, streaming and dependency boundaries. The lead architect owns the shared contract and acceptance assertions. The storage contributor owns the concrete implementation and fixture composition, with flexibility within the approved contract. See the [contributor guide](work-packages/blob-storage-contributor.md) for qualification. Group A covers sequential functional behavior. [Group B](work-packages/blob-storage-group-b.md) defines approved persistence and recovery behavior, and [Group C](work-packages/blob-storage-group-c.md) defines linearizable concurrency and atomic publication. [Group D](work-packages/blob-storage-group-d.md) defines interrupted-write, integrity and failure semantics. [Group E](work-packages/blob-storage-group-e.md) adds application security contracts and a namespace-bound authorization boundary. Group F reserves performance characterization.

Successful store return is a durable commitment to original content, blob UUID, length, digest and idempotency association across the interruptions specified in [ADR 0003](adr/0003-blob-storage-group-b.md). Acknowledgement cannot rely on later cleanup or background flush. Composition supplies an explicit resource and authoritative logical namespace identity, shared semantically with future relational metadata without coupling the blob service to the PostgreSQL client. Expected storage identity and namespace are independently retained and verified on reopening. Intentional provisioning is distinct from ordinary startup, which fails explicitly when the intended resource is unavailable, unexpectedly uninitialized or incompatible. Source-controlled examples, deployment runtime settings and secrets retain their distinct roles. Structural namespace isolation is separate from authorization. No relational namespace schema is defined. The Group B integration adapter and external deployment procedures qualify the actual backend and its relevant persistence boundary; host reboot and physical power-loss evidence remain independent of software crash or container tests.

[ADR 0004](adr/0004-blob-storage-group-c.md) requires individual public operations to be linearizable across shared threads, independent instances, processes and physical hosts. Acknowledgement includes complete logical publication and durable state. Request identity, original bytes and metadata must be established atomically. Independent keys retain distinct UUIDs, identical concurrent requests return one authoritative receipt, and conflicting requests preserve the first atomic commitment. Namespace isolation survives concurrency and recovery. Multi-object and cross-service transaction policy remains outside this contract. The common oracle and bounded history checker qualify sampled actual behavior. Networked and physical-host qualification are distinct and [independent-host acceptance](work-packages/blob-storage-group-c-qualification.md) is mandatory.

## Ownership and implementation locations

| Work area | Location and ownership | Work remaining |
| --- | --- | --- |
| Process entry, settings, composition, and lifecycle | Architect owns `cli.py`, `__main__.py`, `config.py`, `secrets.py`, `environment.py`, `bootstrap.py`, and `application.py`. | Wire a real service graph after the required dependencies and contracts exist. |
| Logical data model and use cases | Architect approves domain models, service operations, and shared contracts. | Add modules when the first use case and its logical data model are agreed. |
| Operational logging | Architect owns the contract in `operational_logging.py` and foundation in `infrastructure/operational_logging.py`. | Wire the accepted logger components and approved destinations in future composition. |
| Reliability and recovery infrastructure | Architect owns shared guarantees and responsibility boundaries. Composition owns resources it acquires. Deployment supervision remains separately scoped. | Follow the [reliability work packages](work-packages/reliability-infrastructure.md) for journal, delivery, watchdog, recovery and supervision. |
| Internal auditability | Architect owns the logical audit design and application-facing contract. Contributors may propose physical persistence, delivery, and reliability mechanisms through ADRs. | Agree on event classes, transaction and failure behavior, and resource ownership before wiring any producers. |
| PostgreSQL | Persistence contributor owns `infrastructure/postgres/` within the approved contract. See the [PostgreSQL work package](work-packages/postgresql.md). | Implement the adapter with explicit `PostgresConfig` and `PostgresCredentials`. Before implementation, settle the first required operations, transaction and resource ownership, and execution model. |
| API | API contributor owns `telemetry_api.py` and its tests within the approved external and application service contracts. | Implement the service boundary after its use cases, external contract, and lifecycle requirements are agreed. |
| Blob storage | Architect owns `blob_storage.py`, shared Group A and B acceptance tests, logical references and cross-subsystem consistency. Contributor owns `infrastructure/blob_storage/`, backend-specific tests and concrete test composition. | Investigate and implement an isolated concrete backend against the Group A and B contracts, then qualify later independent groups. See the [blob storage work package](work-packages/blob-storage.md). |
| Distributed infrastructure | Infrastructure contributor owns physical deployment design and operations guidance, with PostgreSQL and blob owners coordinating service deployment. | Verify equipment, propose topology and operational guarantees, and seek approval for changes to shared contracts. See the [distributed infrastructure work package](work-packages/distributed-infrastructure.md). |
| Serialization and data processing | Contributors own concrete implementations once each work package names its contract and location. | Approve payload contracts, technology choices, and deployment requirements before creating packages. |

Application services will use architect-approved domain persistence contracts. Concrete persistence implementations may call PostgreSQL client infrastructure and use explicit, parameterized Psycopg 3 SQL internally. Driver types and generic SQL execution stay behind the application-facing boundary. The lead architect defines semantic transaction boundaries. The client contributor proposes mechanics that support them. Server administration is a separate infrastructure responsibility.

Application-facing Protocols include `ServiceBoundary` in `application.py`, `OperationalLogger` in `operational_logging.py`, and `BlobStorageService` in `blob_storage.py`. Introduce future persistence or processing Protocols at their application consumer boundary when the first operation and its failure semantics are understood. Shared contracts and changes to their signatures, semantics, data types, or lifecycle rules require architect approval.

Find the agreed contract and implementation path in the work package and this table. Contributors choose implementation details within the approved contract and propose changes that affect other components. Test the concrete subsystem with explicit inputs and dependencies. Use in-memory doubles for consumer tests, and use disposable infrastructure only in subsystem integration tests that need it. Composition tests can check dependency assembly and cleanup with test doubles. The full service graph is unnecessary for subsystem development.

## Engineering and testing

The [BURC Software Engineering Standards](engineering-standards.md) define general verification, review, and definition-of-done requirements. Telemetry Hub applies them with the following pytest and Compose workflow.

| Test category | How to use it |
| --- | --- |
| Architecture and implemented behavior | Run in the ordinary suite. Use synthetic inputs, temporary resources, or explicit test doubles for service-free tests. |
| Pending approved contract | Once the callable interface is stable, write the behavioral assertion. Use a test-level `pytest.mark.xfail(strict=True, raises=NotImplementedError, reason="…")`, or a specific approved unfinished-capability exception. Name the capability and work package in the reason. Keep setup outside the expected-failure scope and ensure unrelated calls cannot satisfy the marker. When needed, limit the allowance to the intended invocation. |
| Backend integration | Run separately against isolated resources. Use the work package's integration command and require the relevant checks when production functionality is delivered. |

```bash
uv run --locked pytest -rxX
rg -n 'pytest\.mark\.xfail' tests
uv run --locked pytest --runxfail PATH
make test-postgres
```

The first command runs the ordinary suite and reports expected failures and unexpected passes. The search identifies pending tests when any exist. Replace `PATH` with the affected test file or node ID to disable expected-failure handling. `make test-postgres` runs the current isolated infrastructure probe. Future backend integration commands belong in their work packages.

For an approved capability, review its contract and pending tests. Run the relevant tests with `--runxfail` and confirm the intended red state. Implement the capability, prove it passes with expected-failure handling disabled, remove the marker, and run the applicable gates. Submit the verification results with the change. An unexpected exception or a strict unexpected pass must fail verification. Unresolved behaviors stay as candidate cases in the work packages.

## TODOs and architecture decisions

Use `TODO(work package)` for substantive missing functionality. Point to its contract or design section, state what must be delivered, and record which decisions the contributor owns. Include known acceptance criteria. For composition, the current acceptance criteria are explicit dependency construction, no import-time acquisition, and reverse-order cleanup for normal and failed startup. For PostgreSQL, the approved settings and credentials must be injected. For API integration, the injected boundary must stop its activity before the composition root releases its resources. For internal audit integration, define the approved producer contract, delivery guarantees, fallback diagnostics, and shutdown order before adding dependencies. Each subsystem needs tests for its approved contract.

For future cross-subsystem decisions, add a short numbered ADR under `docs/adr/` after recording its status. Include context, decision, alternatives considered, consequences, and the approval or supersession record. Use proposed status while a decision is under review. Record accepted choices only after architect approval.


### Test process supervision

[ADR 0005](adr/0005-test-process-supervision.md) establishes independent, test-only lifecycle supervision and explicit POSIX group ownership. The [verification infrastructure guide](verification-infrastructure.md) describes the reusable implementation, deadlines, ownership, evidence and self-test traceability. Group C uses it for routine, extended and host-local qualification controllers. Individual operation watchdogs remain in effect; complete scenario lifecycle supervision also covers potentially blocking provisioning and disposal. Production contracts have no supervision dependencies. Group A/B and PostgreSQL lifecycle migration remains future work.


### Fault handling and integrity

[ADR 0006](adr/0006-blob-storage-group-d.md) records atomic interrupted-write recovery, uncertain outcomes resolved by original-key replay, verified retrieval, explicit integrity and unavailability failures, and secret-safe diagnostics. Group D uses existing test supervision and a narrow test-only contributor fault adapter. The [acceptance specification](work-packages/blob-storage-group-d.md) and [distributed qualification](work-packages/blob-storage-group-d-qualification.md) retain independent input/receipt oracles and explicit resource ownership. Concrete recovery, actual distributed interruption and outstanding Group B hardware qualification remain pending.


### Application security boundary

[ADR 0007](adr/0007-blob-storage-group-e.md) separates authentication, which establishes stable principal identity, from centralized authorization, which checks principal, namespace and action. The concrete AuthorizedBlobStorage authenticates and enforces permission before invoking the internal raw port. Bootstrap remains responsible for real implementation, authoritative namespace binding, runtime configuration, secrets and resource lifetime. Current production composition remains unavailable. The [Group E work package](work-packages/blob-storage-group-e.md) defines the interfaces, enforcement and remaining deployment qualification, including protection against direct access to infrastructure.
