# Group B deployment qualification

Status — B04, B16 and B17 are outstanding. No concrete deployment exists in the specification work package. A software process crash and a container replacement have different failure boundaries from host reboot and physical power loss. The tests must identify the actual affected persistence service and resource. Killing a remote storage client is not a crash of its storage server.

## Independent oracle automation

The backend-neutral [deployment verifier](../../tests/blob_storage/deployment_qualification.py) records deterministic synthetic uploads (including equal bytes under distinct request keys), their original content, and each acknowledged receipt to an independently located JSON-lines oracle. It flushes and synchronizes each acknowledgement record and announces READY only after the complete collection is acknowledged and recorded. The verifier checks the original fixture bytes, SHA-256 and size independently, original UUID, retrieval, inspection, identical replay and conflict behavior. An incomplete oracle or incompatible expected identity/namespace is rejected.

Use only a contributor-supplied actual backend using the shared Group B adapter. Run from the repository root (or from an equivalent explicit deployment-verifier environment). Before recording, intentionally provision an isolated test namespace and retain its expected storage identity and logical namespace independently of the accessed resource. The contributor supplies an explicit, non-secret binding descriptor outside the affected resource. The test-side JSON transport fields are illustrative adapter inputs and do not define production configuration:

```json
{
  "resource": "test-resource-config-reference",
  "namespace": "qualification-experiment",
  "expected_identity": "independently-retained-provisioning-identity",
  "expected_namespace": "qualification-experiment"
}
```

The resource locator can refer to explicitly configured runtime configuration outside the affected storage. Do not embed credentials in a descriptor, oracle, log or command. Backend-specific credentials come from appropriate explicit secret management. Choose a fresh oracle location on an independent verifier host or other independently durable storage outside the affected failure domain, and confirm that condition before recording.

```bash
cd tests
uv run --locked python -m blob_storage.deployment_qualification record \
  --binding /path/to/independent/binding.json \
  --oracle /path/to/independent/new-oracle.jsonl
uv run --locked python -m blob_storage.deployment_qualification verify \
  --binding /path/to/independent/binding.json \
  --oracle /path/to/independent/new-oracle.jsonl
```

Use **`--hold-open`** with the record command when the qualification requires the acknowledged service to remain active without graceful cleanup. The command waits after READY; it does not trigger any interruption. The authorized operator initiates the intended interruption externally. Do not stop the recorder gracefully before an abrupt qualification. If a resource locator changes after recovery (for example an endpoint or mount attachment), the independently retained expected identity and logical namespace must remain the same; the actual startup must verify them against the accessed resource. Preserve oracle and binding evidence before interruption and retain the exact successful verification output afterward. Use a new isolated namespace and oracle for each independent trial.

## B04 — Container replacement

Applicable where the concrete persistent storage deployment is containerized. Identify the relevant storage service container, its persistent resource attachment and the independent verifier. A client-container replacement alone cannot establish replacement survival for a remotely hosted persistent service.

1. Record the deployment topology, runtime resource configuration, expected identity, namespace, container identifier and persistent-resource attachment. Establish the disposable namespace intentionally.
2. Execute the oracle record command and retain READY, acknowledgement count, original data/receipt records and independent hashes outside the replaced container's failure domain.
3. Replace the relevant container, including its writable container-local layer, while retaining the configured persistent resource. Use the contributor's actual deployment replacement command. Do not copy data out of the container-local layer to manufacture persistence.
4. Show the old and replacement container identities and the explicit persistent resource attachment. Reopen using the independently retained expected resource identity and logical namespace without provisioning.
5. Execute the oracle verify command and retain its result for every acknowledged object and replay/conflict association. If no container deployment is used, document the architecture and why B04 is inapplicable; otherwise a failed test remains a failure.

## B16 — Host reboot

1. Identify the host whose operating system provides the relevant persistence boundary, its storage architecture and OS/software configuration. Provision appropriately isolated test storage. Retain the binding and oracle outside that host's failure domain.
2. Run the record command, capture READY and the exact acknowledged count, and hash or otherwise independently preserve the oracle.
3. On authorized test infrastructure, perform the documented host operating-system reboot. Record the interruption method, time, pre/post boot identity or uptime evidence, and affected service. Do not reboot the development host during this work package.
4. Reestablish the actual configured service with the same persistent resource and expected identity/namespace. Use ordinary reopening. Record restart/reconnection evidence.
5. Run the verifier from the independent oracle and record exact result, every acknowledged record's verification, and any failures or limitations.

## B17 — Physical power loss

This is a separate controlled hardware qualification and is prohibited on the development host or unapproved infrastructure. Coordinate with the physical infrastructure owner, using only authorized disposable or appropriately isolated test resources. The guarantee assumes that the underlying storage media remain operational and the storage stack correctly honors its durability commitments.

1. Record the actual hardware and relevant persistent storage tiers, controller/cache and media durability commitments, OS/software versions, service topology, configured persistent resource, expected identity and namespace. Identify which host or storage-service power domain must be interrupted to exercise the intended durability boundary. Use an external verifier and oracle outside that entire affected domain.
2. Provision deliberately. Run the recorder with `--hold-open`. Record READY, acknowledged operation count and the independent oracle before interrupting power. Do not gracefully stop the affected service or wait to permit post-acknowledgment flushing.
3. The authorized hardware operator applies a sudden power interruption to the selected test boundary without graceful OS/service shutdown. Record the physical mechanism, timing, affected components and evidence that power was actually lost. Process signals, software shutdown and a container restart cannot substitute for this physical event.
4. Restore power, reboot as necessary and establish that the underlying durable media remain operational. Record hardware/stack observations and recover the same configured resource via ordinary reopening using the previously retained independent identity and namespace.
5. Execute the verifier against the independent oracle. Retain complete acknowledged-object results, exact bytes/digest/length and original ID/replay/conflict verification, service recovery output, interruption evidence and limitations. A failed verification is a failed qualification. Do not report a pass before performing this actual hardware trial.

## Evidence and separate infrastructure qualification

For each applicable procedure retain a signed or attributable run record with tested revision/configuration (sensitive values excluded), contributor/environment, dates, actual interruption boundary, exact commands and logs, original and recovered resource/namespace identity evidence, oracle location outside the failure domain, oracle SHA-256 and count, actual interruption evidence, final verification result and unresolved limitations. For physical power loss include hardware models, storage architecture and storage stack durability assumptions, power interruption mechanism and observations. Acknowledgements missing from the independent record make that trial incomplete. No host reboot or power interruption is performed by the automation itself.

## Separate infrastructure qualification

Physical redundancy, hardware selection, replication topology, backup and recovery after destruction of storage media are separate [distributed infrastructure qualification](distributed-infrastructure.md) responsibilities. No specific RAID, replication factor, consensus, filesystem, product, backup destination or node placement is mandated by Group B.
