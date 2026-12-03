# Physical infrastructure workspace

The [distributed infrastructure work package](../work-packages/distributed-infrastructure.md) defines the assignment, approvals, and acceptance criteria. Physical topology, deployment tooling, and operating procedures are pending investigation. Begin with the [hardware and resource inventory](inventory.md). The application boundary is described in the [architecture guide](../architecture.md#physical-deployment).

| Artifact | Where to put it when available |
| --- | --- |
| Verified equipment, access constraints, and open questions | Record sanitized findings using the inventory template. |
| Proposed and approved physical topology, service placement, and network design | Add dated design documents here and link status and consequential decisions to the relevant ADRs. |
| Deployment procedures, maintenance, and recovery runbooks | Add only after the procedure has an owner, known prerequisites and limits, and appropriate verification. |
| Workload measurements, deployment experiments, and failure evidence | Record repeatable methods, artifact revisions, and results here. Distinguish hardware observations from simulation. |
| Infrastructure ADRs | Use the existing [ADR convention](../architecture.md#todos-and-architecture-decisions), including the decision status and approval record. |

Keep credentials, private keys, sensitive addresses, and access instructions in approved restricted systems. Use non-sensitive asset and endpoint labels in tracked documentation. The contributor owns physical deployment documentation and may propose a separate implementation workspace after the design is approved.
