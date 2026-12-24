# Blob storage Group E — Security contracts and authorization boundary

[ADR 0007](../adr/0007-blob-storage-group-e.md) records D-E1–D-E5. The implementation consists of independent [security protocols](../../src/telemetryhub/security.py) and the concrete [authorized boundary](../../src/telemetryhub/authorized_blob_storage.py). The raw [BlobStorageService](../../src/telemetryhub/blob_storage.py) and accepted Group A–D behavior remain authoritative for storage operations.

## Interfaces and trust

Authentication establishes who the caller is. Authorization determines whether that verified caller may perform a particular action. For example, a robot may successfully authenticate with a rotated credential and retain its principal identifier, while its write permission for a particular experiment has been revoked. A namespace identifies the logical resource and isolates data. A blob UUID identifies an object. An idempotency key identifies an upload request. Anyone who learns one of these identifiers still needs valid credentials and the required permission.

| Contract | Behavior |
| --- | --- |
| CredentialEvidence[T] | Frozen generic wrapper with a value known to the transport adapter and concrete authenticator. Its representation omits that value. Evidence can represent different credential formats without changing the port. Pass it only to the authentication boundary and keep the value out of logs and generic serialization. |
| Principal | Frozen authoritative identity with a non-empty identifier. Its identifier is independent of evidence and remains stable across credential rotation. Constructing a Principal confers no authentication. |
| AuthenticationService[T].authenticate | Return a valid Principal once evidence is verified. Signal rejected evidence with AuthenticationError, or evaluation failure with SecurityUnavailableError. |
| AuthorizationService.require_permission | Evaluate a Principal, NamespaceId and Action. Return None only on grant. Signal denial with AuthorizationDeniedError, or evaluation failure with SecurityUnavailableError. Any other returned value is invalid. |
| NamespaceId, Action | NamespaceId gives the existing authoritative logical namespace string a distinct type at the boundary. Action defines READ and WRITE. Read covers retrieve and inspect. Write covers store. |
| AuthorizedBlobStorage[T] | Explicitly inject namespace, raw storage, authentication, authorization and logger. Each store, retrieve or inspect call accepts credential evidence and normal storage arguments. Every call authenticates anew, checks permission for the bound namespace and delegates only on grant. |

```mermaid
flowchart TD
    Caller["External caller supplies evidence"] --> Protected["Namespace-bound AuthorizedBlobStorage"]
    Protected --> Authn["AuthenticationService protocol"]
    Authn --> Identity["Verified Principal"]
    Identity --> Protected
    Protected --> Authz["AuthorizationService protocol"]
    Protected -->|Only on grant| Storage["Internal BlobStorageService protocol"]
    Protected --> Logger["OperationalLogger protocol"]
    Bootstrap["Future trusted bootstrap composition"] -.-> Protected
    Bootstrap -.->|Pairs actual storage and authoritative namespace| Storage
```

The boundary treats missing evidence or an explicit rejection as AuthenticationError. It classifies a valid identity with inadequate permission as AuthorizationDeniedError. Unavailable, malformed or unexpected dependency results produce SecurityUnavailableError, using boundary-owned public messages. Dependency exception details are discarded at this boundary. The protected methods establish identity through the injected authenticator and use the configured namespace on every call. Each request is checked before the storage service can inspect object existence, consume input, modify output or return a receipt.

Trusted composition must pair the authoritative namespace identifier with the raw dependency configured for that resource. The constructor checks the namespace and required callable capabilities. Raw storage deliberately exposes only object operations, so the future composition root and deployment tests must verify the pairing independently against Group B's binding. Authentication and policy implementations must be qualified separately. An authenticator that treats caller-asserted identity as verification, or a policy implementation that returns None despite denial, violates its contract.

## Storage and diagnostic behavior

After authorization, storage receives the original operation arguments, including caller-owned streams and the unmodified request key. The service-assigned UUID, durable receipt, read results and original storage exceptions pass through unchanged. For example, a write-only caller using a permitted namespace may receive the established receipt on an identical replay even when another writer originally supplied that key. Retrieve and inspect each require a separate read grant. Principal-scoped keys and additional receipt visibility policy require separate architectural decisions.

The boundary uses the injected [OperationalLogger](operational-logging.md) with component `authorized_blob_storage`. It records the configured non-secret namespace, action and failure category. Credential data, provider exception text, policy internals, binary payloads, request keys and resource UUIDs stay outside the event. The initial events omit principal identifiers to avoid recording identity data unnecessarily. Future composition can retain safe correlation information using existing logger conventions. Construction failures happen before an operational boundary exists and expose fixed safe messages.

| Event | Severity | Meaning |
| --- | --- | --- |
| security.authentication_failed | WARNING | Missing, invalid or rejected authentication evidence. |
| security.authorization_denied | WARNING | Policy denied this authenticated principal the required permission. |
| security.dependency_failed | ERROR | Authentication or authorization could not be evaluated or returned an invalid result. |

A logging delivery failure or ordinary logger exception leaves the original security outcome authoritative. These operational events assist troubleshooting. Credential issuance, changes to authorization policy, revocation and durable security audit provenance remain separate work.

## Responsibilities and later qualification

| Owner | Responsibilities |
| --- | --- |
| Lead software architect | Own shared security contracts, authorization semantics, namespace binding rules, qualification criteria and durable audit design. Decide policy scope, identity model, and any later request-key or receipt-visibility changes. |
| Authentication and authorization implementers | Supply genuine independent implementations. Validate concrete evidence and return an authoritative stable identity. Evaluate policy for the configured namespace and action, fail closed on dependency errors and protect credentials and policy data. Qualify issuance, rotation, revocation and permissions separately. |
| Blob storage contributor | Implement the unchanged raw port against Groups A–D and future performance criteria. Compose each raw storage adapter with its actual namespace and keep it internal. Storage infrastructure authentication, where required, uses explicit service credentials for the application to access infrastructure. |
| Distributed infrastructure contributor | Qualify least-privilege service accounts, network transport, deployment isolation and protection against direct access to storage, PostgreSQL and other infrastructure. Verify production resource and namespace bindings with isolated test resources. |

Bootstrap will construct the real adapters from validated runtime inputs, keep non-sensitive configuration separate from secrets, and own resource lifetimes. Production startup still fails closed. Mechanism, registry, role hierarchy, permission administration, TLS, network segmentation and persistence choices remain deferred. The separation may be reusable across BURC applications and Launchpad-derived projects. Each project retains authority over its own identity deployment.

## Acceptance and traceability

All cases exercise the real application boundary with independently injected probes. Tests verify enforcement and dependency contracts, while credential verification, policy persistence and deployed access controls require actual implementations and infrastructure. The tests are in [test_group_e.py](../../tests/blob_storage/test_group_e.py) and fixtures live in [security_harness.py](../../tests/blob_storage/security_harness.py). Routine verification includes them without special markers or a real backend. Deterministic enforcement cases need no test supervisor. The existing supervisor continues to contain applicable storage verification scenarios.

| Case | Executable test prefix | Decisions |
| --- | --- | --- |
| E01 | test_e01_authorized_store | D-E1, D-E3, D-E4 |
| E02 | test_e02_authorized_retrieve_and_inspect, test_e02_legitimate_storage_failure_unchanged | D-E3, D-E4 |
| E03 | test_e03_authentication_failure | D-E1, D-E2, D-E5 |
| E04 | test_e04_write_denied_before_ingestion | D-E3, D-E4, D-E5 |
| E05 | test_e05_read_denied_before_storage | D-E3, D-E4, D-E5 |
| E06 | test_e06_namespace_binding | D-E3, D-E4, D-E5 |
| E07 | test_e07_blob_identifier_does_not_authorize | D-E3, D-E4, D-E5 |
| E08 | test_e08_idempotency_key_does_not_authorize | D-E3, D-E4, D-E5 |
| E09 | test_e09_order_and_repeat_permission_checks | D-E1, D-E3, D-E4, D-E5 |
| E10 | test_e10_unavailable_dependency, test_e10_invalid_authentication_result, test_e10_invalid_authorization_result | D-E1, D-E2, D-E5 |
| E11 | test_e11_denials_preserve_state_and_streams | D-E4, D-E5 |
| E12 | test_e12_safe_diagnostics, test_e12_raising_logger_preserves_denial | D-E5 |
| E13 | test_e13_independent_substitution_and_no_environment, test_e13_contract_dependencies_and_import_safety | D-E1, D-E2, D-E4 |
| E14 | test_e14_malformed_composition, test_e14_invalid_namespace, test_e14_no_production_fallback, test_e14_dependency_lookup_failure_is_redacted | D-E1, D-E4, D-E5 |

| Decision | Reverse coverage |
| --- | --- |
| D-E1 | E01, E03, E09, E10, E13, E14 |
| D-E2 | E03, E10, E13 |
| D-E3 | E01, E02, E04–E09 |
| D-E4 | E01, E02, E04–E09, E11, E13, E14 |
| D-E5 | E03–E12, E14 |

Run the Group E and repository quality gates from the repository root.

```bash
uv run --locked pytest -vv tests/blob_storage/test_group_e.py
uv run --locked pytest --collect-only -q tests/blob_storage/test_group_e.py
make check
make test-postgres
```

Concrete authentication, authorization, credential management and blob storage remain unqualified. Future deployment qualification must prove that unauthorized callers cannot access raw services directly. Credential authenticity, real network controls, persistence, revocation propagation and durable audit require separate evidence.
