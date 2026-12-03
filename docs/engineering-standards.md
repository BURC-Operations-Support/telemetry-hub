# BURC Software Engineering Standards

Version: 1.0

## Mission

BURC software provides useful, reliable capabilities for robotics, engineering projects, research, and club operations. It shall be simple to understand, reliable to operate, easy to maintain, difficult to misuse, explicit about its behavior and responsibilities, and extensible without unnecessary architectural replacement.

Student turnover is an ordinary operating condition. Future club members should be able to understand, operate, and extend a system after its original developers leave.

## Foundational standards

### Architectural Simplicity Standard

**Principle.** Use the simplest design that satisfies justified requirements and protects important invariants.

Ask what can be deleted or consolidated while preserving separation of responsibility. Identify the actual requirement behind each component, framework, and abstraction. Check whether straightforward code or a simpler workflow would suffice. Weigh each dependency against its maintenance and operational costs.

Favor direct implementations, explicit workflows, and mature dependencies that earn their place. Avoid speculative generalization, unneeded plugins or orchestration, and patterns adopted solely for familiarity or sophistication.

**Rule.** If the simplest adequate solution works, choose it.

### Engineering Rigor Standard

**Principle.** Treat significant assumptions as unverified until they have survived appropriate scrutiny.

Ask why a component exists, what breaks if it is removed, and which requirement or invariant it protects. Identify assumptions about inputs, state, timing, infrastructure, and collaborators. Look for hidden coupling. Verify ownership and ask how someone can independently test the important behavior.

Favor explicit responsibilities, traceable behavior, well-defined interfaces, evidence-based decisions, and automated verification. Avoid hidden mutable state, unjustified circular dependencies, ambiguous ownership, unsupported correctness claims, and tests that merely repeat implementation assumptions. A single successful run covers only the conditions it exercised.

**Rule.** Every significant abstraction, assumption, and architectural decision needs a defensible justification.

### Operational Reliability Standard

**Principle.** Design for operators and maintainers who may be tired, unfamiliar with the system, or working with incomplete context.

Consider missing or malformed data, bad configuration, unavailable dependencies, and partial infrastructure failures. Ask how incomplete work is detected, when retries are safe, what information enables diagnosis, and how recovery works without the original author. State data loss and consistency limitations.

Favor defensive validation, meaningful diagnostics, internal auditability where required, explicit failure semantics, deterministic cleanup, reproducible deployment, documented recovery, and safe degradation where appropriate. Reject hidden behavior, false success, and reliance on unwritten procedures.

**Rule.** A failure that future maintainers cannot understand or recover from indicates an incomplete design.

## Architectural principles

| Principle | Standard |
| --- | --- |
| Separation of responsibility | Give each component one coherent primary responsibility and one principal reason to change. Keep unrelated behavior out even when combining it would be convenient locally. |
| Explicit ownership | Assign an identifiable owner to significant responsibilities, shared contracts, and managed resources. Ownership covers correctness, lifecycle, maintenance, and coordination with dependents. Reconsider designs with unclear ownership. |
| Requirements before technology | Start with the robotics, research, operational, or institutional problem. Select technology for how well it serves the requirement and its operating constraints. |
| Platform before individual features | Where reusable infrastructure is an explicit goal, preserve useful boundaries across robots, applications, and use cases. Generalize only from justified platform needs. |
| Explicit dependencies and contracts | Give components only the inputs and capabilities they require. Use interfaces and dependency injection where they protect a meaningful boundary. Justify extra layers and frameworks. Document observable behavior, assumptions, failure semantics, and ownership at shared boundaries. |

## Reliability principles

| Principle | Standard |
| --- | --- |
| Auditability | Make important decisions, operations, and state transitions traceable to the degree required. Enable maintainers to reconstruct what happened, when, why, with which inputs, under which component or revision, and with what result or recovery. Operational logs, structured internal audit records, and externally collected telemetry serve distinct purposes. |
| Recoverability | Design how operators detect partial work, diagnose failures, and recover while preserving valid state. Establish retry safety per operation. Recovery is a feature. |
| Defensive validation | Validate configuration, schemas, required values, data types, external artifacts, and user input at meaningful trust boundaries. Reject invalid input early and explain the failure. |
| Observability | Make operating state accessible through appropriate diagnostics, metrics, health indicators, records, or audit trails. Maintainers should be able to investigate without private knowledge of the implementation. |
| Honest representation of uncertainty | Distinguish confirmed success, confirmed failure, incomplete work, and uncertain outcomes where they matter. Report uncertainty explicitly, including uncertain persistence and unsupported assumptions. |

## Extensibility principles

**Generalize from evidence.** On the first occurrence, implement. On the second, observe. On the third, consider abstraction. This heuristic leaves room for an abstraction justified by an existing boundary, independent implementation, or established variability.

**Design for addition.** Keep boundaries clear and use extension points justified by requirements. Avoid unused configuration, speculative capabilities, and empty framework layers.

## Operational and development principles

- **Write for the next maintainer.** Prioritize readability, clarity, traceability, and ease of handoff.
- **Treat documentation as part of the product.** Explain purpose, structure, ownership, development, tests, deployment, operation, diagnosis, recovery, and guarantees and limitations at the appropriate level.
- **Prioritize operational success.** Favor a reliable, understandable design that satisfies the engineering requirements and can be maintained.
- **Verify reproducible development and delivery.** Use appropriate dependency locking, automated checks, documented commands, and deployment artifacts. Verify source behavior, packaging, and deployed runtime behavior at their respective boundaries.
- **Protect security and trust boundaries.** Use explicit configuration, secret management, appropriate permissions, and safe external interfaces. Keep production credentials out of tracked artifacts and images, keep sensitive values out of diagnostics, and grant only necessary access.
- **Account for distributed failures.** Define behavior under independent failures, delays, partial completion, and uncertain results. Establish atomicity, ordering, and availability guarantees explicitly for networked operations.

## Automated verification and test-driven development

**Executable contracts.** Automate important approved requirements where practical. Test observable behavior, invariants, and meaningful failures. Preserve tests that expose incorrect implementations and avoid unnecessary constraints on implementation details.

**Red-green-refactor.** Define the behavior, write an informative failing test, confirm that it fails for the intended reason, implement the capability, confirm that it passes, and refactor under the tests. Feature branches may be red during development. Protected integration branches must pass required gates.

**Pending contracts.** Use the project's expected-failure mechanism for approved callable behavior that remains unfinished on a shared branch. Record the specific capability and expected failure. Scope the allowance to the unfinished behavior so unrelated failures remain visible. Treat unexpected success as a verification failure where supported, and remove the marker when the behavior is delivered. Keep unresolved interfaces in design documentation. Existing regressions remain ordinary failures.

**Integration testing.** Exercise infrastructure-dependent behavior against appropriate real infrastructure where practical. Use synthetic data, isolated resources, and owned cleanup. Protect production, shared environments, and unrelated developer resources. Make the relevant checks required when the corresponding capabilities are delivered.

**Human and agent-generated code.** Apply the same engineering requirements to both. Preserve approved contracts, verify significant claims with evidence, and disclose verification limits and open decisions.

## Engineering decision framework

Evaluate significant decisions with three tests:

| Test | Review question |
| --- | --- |
| Simplicity | Can this be made simpler while protecting the justified requirements? |
| Rigor | Can the design, abstraction, and assumptions be justified and verified? |
| Reliability | Can this fail safely, be diagnosed, and recover appropriately? |

Reconsider decisions that cannot satisfy these tests. Scale review to consequences and risk. Record cross-subsystem decisions and substantial infrastructure selections through the project's architecture decision record (ADR) process. Routine implementation details need only proportionate review.

## BURC engineering manifesto

BURC software shall be:

- Simple rather than clever.
- Explicit rather than magical.
- Reliable rather than elegant.
- Observable rather than hidden.
- Maintainable rather than impressive.
- Useful rather than sophisticated.

Future club members should be able to understand, operate, and extend BURC software independently. Measure success by the value it continues to create after its original developers leave.

## Definition of done

A substantive capability is ready for integration when the applicable checks below are satisfied.

- [ ] Approved requirements and shared contracts are met.
- [ ] Meaningful automated tests verify behavior, including important failure and recovery cases.
- [ ] Completed capabilities pass as ordinary tests, and required quality gates pass.
- [ ] Configuration and secret-management rules are respected.
- [ ] Dependencies, ownership, and resource lifecycles are explicit.
- [ ] Relevant auditability and observability requirements are addressed.
- [ ] Public interfaces, operating procedures, and limitations are documented.
- [ ] Cross-subsystem architectural changes have approval.
- [ ] The implementation passes the Simplicity, Rigor, and Reliability tests.

Apply the checks relevant to the work. Review and documentation should be proportionate to the risk and scope of the change.
