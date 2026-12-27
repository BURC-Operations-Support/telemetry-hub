# Distributed infrastructure engineering work package

Telemetry Hub is BURC's on-premises robotics telemetry, computing, and storage platform. The platform itself may spread application hosting, persistence, and computation across machines. Your assignment is to investigate the available environment, recommend a physical architecture, and, after approval, deliver a reproducible first deployment that other club members can operate.

## Starting point

The anticipated resources are a ThinkPad intended as the initial application and API host, a Dell OptiPlex, Raspberry Pi compute modules, assorted SSDs and HDDs, and network infrastructure connecting participating machines. Treat the ThinkPad role as a planning intent to verify. The assignment establishes no other host roles.

Exact processor architectures, CPU and memory resources, OS and runtime compatibility, disk capacities and condition, network capabilities, access rights, and power and availability constraints are unverified. Confirm which equipment is available and usable. A small deployment, including several services on one host, may meet the first deployment's needs. Recommend which equipment to use and which to leave available for later. The equipment list establishes no redundancy or fault-tolerance guarantee.

The repository provides GitHub Container Registry (GHCR) images for Linux AMD64 and ARM64 and local Docker Compose development and disposable PostgreSQL test environments. Check the intended host's OS, architecture, runtime compatibility, and authorized package access before relying on an image. The current image runs a packaging smoke check. A successful smoke establishes image execution, while service readiness requires a functional service and its own evidence. [Image pull and smoke procedure](../../README.md#pull-and-smoke-test-on-the-deployment-thinkpad)

## Ownership and constraints

| Boundary | Responsibility |
| --- | --- |
| Application composition | The Python composition root constructs and injects application dependencies and owns the resources it acquires. |
| Logical software architecture | The lead architect owns application-facing contracts, logical telemetry and audit semantics, and shared configuration and secrets standards. |
| Physical deployment | The infrastructure contributor investigates topology, host and OS choices, service placement, addressing, allocation, deployment tooling, and failure isolation. |
| Distributed administration | The infrastructure contributor proposes access, security, monitoring, time synchronization, maintenance, backup, capacity planning, and recovery procedures within authorized environments. |

Keep service endpoints runtime-configurable and preserve explicit configuration, credential provisioning, dependency injection, application-facing abstractions, and resource ownership. Domain behavior must remain independent of backend placement. Application contracts should never need device paths or host administration details. Reuse the existing delivery artifacts and bring new endpoint types or deployment guarantees that affect shared contracts to the architect.

You own the investigation and technology recommendation. Compare suitable options, explain the trade-offs, and bring evidence to review. The lead architect retains approval of significant cross-subsystem changes, shared configuration and credentials, composition, logical data and audit architecture, and BURC standards. Apply the [BURC Software Engineering Standards v1.0](../engineering-standards.md):

- **Simplicity:** Establish the minimum deployment that meets justified requirements. Explain which concrete requirement warrants each extra service, machine, or automation layer.
- **Rigor:** Identify assumptions about workload, hardware, compatibility, networks, storage durability, security, failure domains, and recovery. Attach measurements, experiments, or established guarantees to significant claims.
- **Reliability:** Deliver repeatable procedures, observable failure states, and recovery steps that a maintainer with limited distributed systems experience can follow.

### Coordination and approvals

| Workstream | Coordination required |
| --- | --- |
| PostgreSQL | The database contributor owns PostgreSQL client infrastructure and internal database implementation. Agree on server placement, access, resource needs, administration, backups, restores, and any replication proposal together. [PostgreSQL work package](postgresql.md) |
| Blob storage | The storage contributor owns backend design and approved object persistence and integrity semantics. Coordinate physical capacity, devices, network dependencies, storage-node administration, and any replication or relocation proposal. [Blob storage work package](blob-storage.md) |
| Application and logical design | The lead architect owns logical data, workload semantics, application contracts, and internal audit requirements. Flag missing input and propose measurable alternatives. Bring required configuration changes or cross-subsystem guarantees for approval. [Application architecture](../architecture.md) |

When requirements conflict, record the affected services, evidence, constraints, and options in a short note. Review it with the affected owners. Resolve local trade-offs within established contracts and send consequential choices or proposed contract changes through the [ADR process](../architecture.md#todos-and-architecture-decisions) before implementation.

## Investigation agenda

### Inventory and workload characterization

Use the [hardware and resource inventory template](../infrastructure/inventory.md). Record verification methods and distinguish confirmed measurements, provisional estimates, and unknowns. Start with authorized records, interviews, and read-only observations. Scope active benchmarks and failure exercises separately.

| Workload | Evidence to collect |
| --- | --- |
| API and telemetry ingestion | Characterize burst shape, request size, concurrent producers, and acceptable interruption using representative synthetic traffic or approved traces when available. |
| Relational persistence and internal audit | Coordinate representative write rates, query mix, retention, and consistency requirements with the architect and PostgreSQL owner. Separate audit classes by delivery or recovery needs when those semantics are approved. |
| Blob writes and concurrent retrieval | Measure representative object sizes, streaming memory use, concurrent reads, access patterns, and growth using synthetic workloads. |
| Auxiliary processing and operational tools | Identify where CPU, memory, disk, and networking limit processing. Measure monitoring and administration overhead separately where practical. |

Keep measurements separate from requirements. Approved logical requirements must inform data shapes, semantics, retention, and related demand estimates. Where rates, volume, latency, or throughput targets are unknown, state the assumptions and propose measurement scenarios with a method, dataset, concurrency, and observation period. Label such numbers as experimental results or provisional estimates.

### Design questions

- **Topology and placement.** Which services should share a host? Compare resource contention, storage performance, network transfer costs, dependencies, maintenance effort, and isolation. Produce a diagram showing host, service, network, and failure boundaries. Mark unverified links and provisional placements.
- **Network and time.** Compare host addressing and service endpoint resolution, robot connectivity, inter-node paths, segmentation and access controls where appropriate, authorized remote administration, and time synchronization. Consider different network conditions in development, club facilities, and robot operating environments. Describe how outages and clock problems become visible and what users can expect during each.
- **Deployment and orchestration.** Compare operationally suitable options such as native services, containers, host-local Compose, lightweight or cluster orchestration, and automation tools. Show that the selected approach fits the verified OS and CPU architecture, permits reproducible deployment and rollback, and justifies its operating burden. Carry existing image and configuration conventions forward.
- **Security and access.** Identify owners of administrative access and service identities. Propose authentication, authorization, least privilege, network exposure, credential provisioning and rotation, secure transport where appropriate, updates, and protection of experimental data. Separate development and deployment access. Verify authority with the resource owner before administering any university-managed resource. Keep credentials, private keys, and sensitive access details outside the repository.
- **Observability and auditability.** Decide what evidence maintainers need about host and service availability, utilization, disk health and capacity, network reachability, deployed revisions, failures, and recovery actions. Explain how essential diagnostics remain accessible when the application, database, or network is unavailable. Infrastructure diagnostics and monitoring have their own purpose alongside the application's structured audit records. Justify the overhead and dependencies of any monitoring service. [Internal audit architecture](../architecture.md#internal-auditability)

### Failure and recovery

Use [ADR 0008](../adr/0008-diagnostic-reliability-and-autonomous-recovery.md), [ADR 0013](../adr/0013-recovery-authority-and-disaster-recoverability.md) and the [reliability invariants](../reliability-invariants.md) for future diagnostic and recovery qualification. Work with the journal and delivery owners to characterize hardware, persistent capacity, representative workloads and independent fault domains before proposing guarantees. Separate process termination, reboot and sudden power loss evidence. Assess the independent diagnostic path while PostgreSQL is unavailable and supervision when the application or internal watchdog is unavailable. Deployment investigation should compare external supervision and escalation options under [RD-07](../reliability-decisions.md). Production supervisor selection and automatic restart policy require approval. See stages 10 and 11 of the [implementation sequence](reliability-infrastructure.md#implementation-sequence) for backup and disaster recovery qualification, production composition and deployment.

For each relevant failure, document affected services and data, how operators detect it, impact, proposed mitigation or recovery, verification evidence, and residual limits. Consider independent and correlated events.

| Failure class | Questions to investigate |
| --- | --- |
| Application, database, storage service, or auxiliary node failure | What stops, where does state remain, and how are restart or node replacement validated? |
| Storage device failure, corruption, or accidental deletion | How is damage detected and contained? Which independent copy can be restored and checked? |
| Network or power interruption | Which services fail together, what happens to in-flight work, and how can operators diagnose a partition or shared outage? |
| Capacity exhaustion or misconfiguration | Which thresholds or validation checks provide warning? Can an operator stop growth safely or restore a known configuration? |

State redundancy, backup, durability, availability, and recoverability guarantees separately. Identify shared power, network, storage, and administrative dependencies. Qualify only the backup failure domains shown to be independent. Preserve hardware and vendor independence in application contracts and treat hardware telemetry as an optional source of facts. Propose recovery point objectives for tolerable data loss and recovery time objectives for service restoration. Where requirements are open, present achievable alternatives with costs and seek approval. Verify PostgreSQL, blob, and configuration restores as applicable, including recovery integrity and any cross-store coordination. Include service restart behavior, backup ownership, and node replacement. A tested manual recovery procedure can be the initial design. Apply the [human authorization and isolated restoration requirements](../adr/0013-recovery-authority-and-disaster-recoverability.md#d-r10--human-authorized-integrity-restoration) to consequential recovery and authoritative promotion.

## Milestones and acceptance

| Milestone | Deliverables and acceptance |
| --- | --- |
| **1. Infrastructure investigation** | Produce a verified inventory, initial workload characterization, constraints, and preliminary failure-domain analysis. Identify missing hardware, logical design inputs, access and environmental limits, and how to resolve them. Reviewers can distinguish evidence from assumptions and identify which constraints shape the proposal. |
| **2. Architecture proposal** | Deliver topology and placement, network, delivery and orchestration options, security and observability, recovery, and a phased implementation plan. Record alternatives, evidence, and consequential decisions in ADRs. Acceptance requires justified requirements, fit to available resources, compatibility with subsystem boundaries, and the BURC Simplicity, Rigor, and Reliability tests. |
| **3. Minimal reproducible infrastructure** | After approval, prepare the minimum hosts and services needed for the first integrated deployment. Document preparation, artifact selection, endpoints, health checks, and secure access. Another authorized maintainer can reproduce the deployment using the documented procedure. |
| **4. Operational reliability** | Implement approved monitoring, backup, and recovery. Demonstrate detection and restoration for important failures in isolated or explicitly authorized environments. Record observed recovery time and data-loss bounds against approved guarantees and document gaps. |
| **5. Integration and handover** | Coordinate with application, PostgreSQL, and blob owners. Deliver deployment and maintenance instructions, ownership, and recovery runbooks. A maintainer can use them to deploy, diagnose, and recover the system without the original contributor. |

Replication, automatic failover, tiering, advanced scheduling, dynamic allocation, expanded monitoring, additional nodes, and automated fleet administration are subsequent work subject to justification and approval. Application implementation, domain schemas, storage semantics, and changes to shared contracts stay outside this assignment.

## Verification and documentation workflow

Start with the [infrastructure workspace](../infrastructure/README.md). Reuse repository development and smoke instructions for software checks. Record future deployment experiments, connectivity and compatibility checks, resource measurements, health checks, backup and restore tests, node failures, and network interruption tests with their setup, artifact revision, environment, results, and limitations. Label simulations and actual hardware observations separately. Use synthetic data and disposable or explicitly authorized resources for disruptive tests. Keep production data, developer data, and unrelated services outside those tests.

Add automated tests as approved behavior becomes observable. Follow the [repository testing conventions](../architecture.md#engineering-and-testing), including strict, narrowly scoped expected failures for approved unfinished callable behavior. Design investigation supplies evidence and proposed acceptance criteria before it supplies executable contracts.
