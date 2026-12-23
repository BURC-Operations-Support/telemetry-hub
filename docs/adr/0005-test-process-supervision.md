# ADR 0005 — Test process supervision

Status — D-S1–D-S7 are architect-approved. The Group C review identified two defects: provisioning and resource cleanup lay outside the worker watchdog, and a descendant could survive WorkerPool.abort() when its original parent had already exited. The [verification infrastructure guide](../verification-infrastructure.md) specifies the implemented lifecycle and verification traceability.

## Accepted decisions

| Decision | Requirement and rationale |
| --- | --- |
| D-S1 | Reusable architect-owned test-only supervisor. PostgreSQL, blob storage and future suites can reuse the lifecycle mechanism without introducing test dependencies into production contracts. |
| D-S2 | An independent supervisor bounds the entire scenario, including acquisition, provisioning, operations, verification and cleanup. Operation watchdogs remain necessary for precise batch diagnostics; they cannot bound a callback executed outside their controller. |
| D-S3 | Create a dedicated POSIX session and process group for each invocation, with pytest outside it. All ordinary local workers inherit membership. The outer supervisor alone owns group termination. |
| D-S4 | Obtain ownership through process creation and hold an unreaped anchor until group termination and verification finish. Explicit scenario results are separate from scope cleanup; an exited original worker cannot establish that its descendants are gone. |
| D-S5 | Separate local process ownership, disposable resource ownership by the adapter, and shared deployed infrastructure ownership. Every remote client host requires independent local supervision, including on controller disconnection. |
| D-S6 | Independent monotonic overall deadlines supplement bounded operation, startup and cleanup watchdogs. A timeout or unverifiable scope cleanup fails and stops the affected tier. CI retains a separate 30-minute job limit. |
| D-S7 | Architect-owned synthetic process self-tests establish supervisor behavior before a real backend exists. Real remote/deployed infrastructure remains separately qualified. |

## Alternatives and trade-offs

Thread cancellation cannot reliably interrupt arbitrary blocking native code or backend callbacks. Per-worker process teardown misses lifecycle callbacks and descendants after parent exit. Retrospective process-tree discovery loses the ancestry of orphans; executable-name matching could kill unrelated infrastructure. A created POSIX session has inherited membership and a well-defined signal target. Retaining the unreaped group leader prevents its identifier being reused before final signalling. A separate controller process and result file allow normal completion to be observed without releasing that anchor.

A container-specific supervisor or transport-specific remote launcher would restrict reusable verification unnecessarily. POSIX groups work on the supported macOS and Linux hosts; an explicit ownership protocol is still needed for remote or separately managed resources. A process group is not a security sandbox. The implementation uses group-scoped process-state observations to distinguish terminated zombies from live processes, with Linux procfs and macOS ps. If cleanup cannot be established, it reports failure and retains the ownership anchor.

## Consequences

Group C routine, extended and qualification controllers use the generic test-only supervisor. No production interfaces change. Group A, Group B and PostgreSQL tests retain their existing lifecycle arrangements; future migration requires separate work. Contributor-owned adapters must keep ordinary local descendants contained and explicitly record/bound any externally managed disposable resources. Shared infrastructure is never owned merely through a connection. Synthetic relay checks establish local protocol mechanics; networked and independent physical-host qualification remain outstanding, as do backend-specific external cleanup and concrete storage behavior. The [Group C requirements](../work-packages/blob-storage-group-c.md) and [qualification procedure](../work-packages/blob-storage-group-c-qualification.md) retain D-C1–D-C8 and C01–C18.
