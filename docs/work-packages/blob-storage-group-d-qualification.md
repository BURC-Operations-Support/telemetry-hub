# Group D distributed interruption qualification

Status — D21 awaits authorized real networked infrastructure and independent physical hosts. Synthetic local workers verify orchestration mechanics only. No development-host reboot, physical power interruption or real distributed infrastructure modification is authorized for specification work.

## Preparation

1. Use two distinct physical client hosts and the actual deployed persistent storage infrastructure. Record independently verified client and storage host identities, topology, repository revision, configuration and logical namespaces. Provision isolated disposable resources and independently retain their expected identity. A connection does not authorize destruction of the service.
2. Arrange an independent controller outside the affected failure domains retaining original input bytes, request keys, expected length/digest and generated/received receipts, plus ordered fault and response observations. Use synthetic data and redacted resource identities. Distinguish an observed generated receipt withheld from an external caller from a write whose commitment is genuinely unknown.
3. Use the host-local [test supervision architecture](../verification-infrastructure.md). Each client has an explicit finite independent watchdog, including disconnect handling. Bound external provisioning, network isolation, interruption and disposal. Record exact target ownership and targeted remediation before changes. Do not detach unmanaged test workers or interrupt shared production infrastructure.
4. Establish the baseline by executing the existing [Group C networked and physical procedure](blob-storage-group-c-qualification.md) with explicitly configured clients and the [Group B independent oracle](blob-storage-group-b-qualification.md). These are prerequisites for meaningful deployment evidence, not proof of fault recovery.

## Controlled trials

For each independent trial use a fresh disposable namespace or independently controlled request keys. Retain a baseline corpus and its original receipts outside the affected boundary. Use the real contributor fault adapter and Group D scenario tests on the configured networked backend, including D04–D09, D15–D18 and D20. The exact transport and external interruption command are contributor-owned, so record the actual commands and before/after observations in each qualification run.

| Trial | Actual interruption | Required recovery evidence |
| --- | --- | --- |
| Incomplete upload | Start a gated upload, observe partial input before EOF, abruptly kill the writer or designated persistence boundary | Previously acknowledged objects intact, complete original retry succeeds, replay/conflict association valid |
| Lost response | Commit a real request, retain generated receipt independently, withhold acknowledgment from logical caller and interrupt its channel | Replaying original key on a distinct physical client returns the original receipt |
| Uncertain response | Interrupt actual client connectivity or writer after input delivery near commitment without an observed receipt | Original replay resolves one commitment; competing content cannot acquire another successful identity |
| Backend interruption | Abruptly stop the owned persistent service or isolate its actual network access during a new upload or retrieval | No success for incomplete/corrupt content, every acknowledged object recovers, uncertain write resolved; a client-only termination cannot qualify server durability |
| Concurrent competing requests | Coordinate independent physical clients during controlled network disruption, including identical retries and conflicting values | Every observed receipt remains valid, no conflicting commitments; use Group C model for completed histories and preserve explicit uncertainty until replay |
| Namespace isolation | Target one namespace's disposable resource or logical representation | Both namespaces recover their own prior objects and associations, regardless of shared outage duration |

After restoring connectivity reopen the same independently identified storage without provisioning. Verify original bytes, UUID, size, checksum, identical replay and conflict for each acknowledged object from the independent oracle. Reconcile every uncertain request using original inputs. Record actual causal observations across hosts; independent monotonic clocks cannot establish ordering. Capture supervisor results on each host and separately confirm remote resource disposal. Run the normal and extended Group D commands in the [work package](blob-storage-group-d.md#commands-and-evidence) against the real backend, with explicit bounded environment-specific configuration.

Retain topology, tested revision, ownership, affected boundary, timing, fault mechanism, original inputs and receipts, causal sequence, actual results and cleanup evidence. A controller losing transport does not prove that a remote worker or external service terminated. Networked container tests are useful intermediate evidence and cannot qualify independent physical hosts. Genuine power-loss, reboot and applicable container replacement remain separate outstanding [Group B qualifications](blob-storage-group-b-qualification.md). Mark D21 passed only after actual reviewed physical deployment evidence. No destructive fault injection is performed by this document.
