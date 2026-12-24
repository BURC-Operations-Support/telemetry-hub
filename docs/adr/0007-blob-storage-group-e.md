# ADR 0007 — Security dependency contracts and authorized blob boundary

Status — D-E1–D-E5 are architect-approved. Groups A–D and the test supervisor remain the accepted storage and verification baseline. Group E delivers application-facing interfaces and enforcement. Concrete security, storage and deployment qualification remain outstanding.

## Context

Telemetry Hub must be able to develop blob storage independently of future authentication and policy infrastructure. [Group B](0003-blob-storage-group-b.md) establishes authoritative logical namespaces and structural isolation. Namespace isolation prevents a key or identity in one namespace from being resolved in another. Each namespace still needs a decision about which callers can access it.

## Decisions and rationale

| Decision | Accepted commitment |
| --- | --- |
| D-E1 | Authentication and authorization are independent application-wide dependencies. Authentication establishes the caller's identity. Authorization evaluates whether a particular principal may perform an action in the intended namespace. Centralizing the policy avoids competing persistence-specific rules. Each protected application boundary must enforce the result before invoking a protected operation. |
| D-E2 | Use a minimal immutable Principal and a generic CredentialEvidence wrapper. The principal identifier remains stable across credential changes. Credentials prove an identity through a trusted authenticator. The wrapper's representation excludes its value. An externally supplied identifier or Principal cannot act as a verified identity. |
| D-E3 | Authorize by authenticated principal, authoritative namespace and read or write action. Retrieve and inspect both require read permission. Store requires write permission. A successful write may return the underlying receipt to a write-only caller. Request keys retain namespace scope. |
| D-E4 | Keep the accepted BlobStorageService unchanged as a trusted internal resource. Construct a separate AuthorizedBlobStorage tied to one authoritative namespace and its configured raw storage dependency. The boundary authenticates and authorizes every public operation, then delegates while preserving stream ownership, results and storage failures. |
| D-E5 | Fail closed on rejected or missing evidence, denial, malformed outcomes, unavailable dependencies and absent or invalid namespace binding. Only a normal authorization return of None grants permission. Configuration and protocol errors cannot turn into access. Bootstrap stays unavailable until real application and security composition is implemented. |

## Alternatives and consequences

Embedding policy in blob persistence would couple an engine to application identities and duplicate rules. Treating a namespace, blob UUID or request key as a credential would grant access to a caller who learned an identifier. Trusting a supplied Principal would let callers assert their own identities. Caching boundary permission across requests would bypass fresh evaluation. An allow-all fallback would silently grant access when policy could not be evaluated.

Trusted composition owns the correspondence between the injected authoritative namespace and the raw storage configured for it. The boundary verifies the namespace's basic shape and obtains identity through the authenticator on each request. Production qualification must verify the actual resource binding and ensure external callers cannot directly reach storage or PostgreSQL. Application authentication and authorization govern external requests. Separate infrastructure credentials establish the application's identity to its dependencies.

Group E follows existing explicit runtime configuration, credential separation and constructor injection conventions. The protocols are candidates for reuse in BURC applications. Adoption of club-wide identity infrastructure and any changes to Launchpad require separate decisions. Provider selection, credential technology, permission models, registries, administrative APIs, transport, TLS, network topology, audit persistence and production storage remain deferred. Multi-producer receipt visibility and principal-scoped request keys remain separate architect-led decisions.

The canonical [Group E work package](../work-packages/blob-storage-group-e.md) covers public contracts, diagnostics, ownership and executable traceability. Operational security events assist troubleshooting. Future security audit records require their own durable completeness and provenance guarantees.
