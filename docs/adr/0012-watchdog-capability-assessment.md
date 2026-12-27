# ADR 0012 — Watchdog capability assessment

Status — D-W1–D-W8 approved by the Lead Software Architect. The [watchdog work package](../work-packages/watchdog.md) tracks implementation and qualification.

## Context

Maintenance is infrequent, workloads are bursty, and infrastructure is finite. Future maintainers and callers may know little about internal dependencies. Infrastructure that repeatedly blocks safe work risks being bypassed. Failure of an internal dependency should reduce the capabilities of Telemetry Hub only to the extent necessitated by that failure. Independently safe functionality should remain available, and recoverable work should be retained for subsequent completion wherever configured resources permit.

## Decision

| Decision | Approved commitment |
| --- | --- |
| D-W1 | One logical watchdog per application instance owns health interpretation. Subsystems own their resources and factual observations. Distributed aggregation and physical topology are separate. |
| D-W2 | Pull factual observations through narrow injected interfaces. Subsystems can record ordinary operational facts locally. They neither publish health classifications nor push observations through a health event bus. |
| D-W3 | Assess declared capabilities as AVAILABLE, DEGRADED, UNAVAILABLE or UNKNOWN. Keep lifecycle separate. Weighted scores and aggregate health algorithms are outside W-A. |
| D-W4 | Derive evidence requirements from decisions about safe continuation, adaptation, containment, authorized recovery, escalation and restoration. Interpret typed facts deterministically. Statistical diagnosis and general-purpose rule engines are outside scope. |
| D-W5 | W-B will use one dedicated periodic evaluation thread, an injected monotonic clock and explicit lifecycle management. W-A construction is inert and evaluation is synchronous. |
| D-W6 | Evaluate integrity, required progress, functional availability, capacity and evidence validity and freshness where they affect the capability. Distinguish idle and retry conditions from stalls and require relevant recovery evidence. |
| D-W7 | Assessments remain independently accessible during diagnostic failure. W-A defines immutable results. W-B will publish latest state and make meaningful changes observable. Optional transition diagnostics are secondary. The watchdog component has no separate journal or persisted history. Future [relational health history](../architecture.md#internal-health-history) is an independent downstream responsibility. |
| D-W8 | The watchdog has no corrective execution authority. Resource owners preserve their admission, integrity and local recovery responsibilities. Future authorized recovery may consume assessments. |

## Alternatives and consequences

Persisted logs alone can disappear during the same failure the watchdog needs to observe. Owner-maintained in-memory facts preserve independent access where applicable. A single subsystem score would hide usable paths and the restrictions important to callers. Pull and capability-specific rules make the observation and authority boundaries explicit. Results can lag underlying conditions. Consumers must handle actual operation failures and uncertain commitment independently, as described for [telemetry ingress](../architecture.md#external-telemetry-ingress-and-client-sdk).

W-A establishes the accepted synchronous boundary. W-B implements periodic evaluation, independent publication, bounded notification and secondary transition diagnostics within D-W1–D-W8. It addresses the W-A review findings at the autonomous boundary. Current assessment and unresolved consequential failure evidence are separate. An unusable clock terminates autonomous execution and remains observable without further use of that clock. [W-C](../work-packages/watchdog-logger-integration.md) is accepted at component level and integrates passive observations from the accepted logger components and adds a normal-use helper that considers source age, current assessment and retained consequential evidence. The logger retains its existing corrective authority and permanent failure boundaries. Production deadlines, capacity thresholds, active probe isolation and deployment choices require further evidence and approval.
