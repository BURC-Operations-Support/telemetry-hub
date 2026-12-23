# Group C networked and independent-host qualification

Status — networked integration and mandatory independent physical-host qualification await a concrete deployed backend. Local process tests and containerized clients are intermediate evidence. Actual independent-host qualification cannot be accepted solely from distinct process IDs, container names or reported hostnames.

## Controller and workers

The [qualification controller](../../tests/blob_storage/concurrency_qualification.py) runs the same test-only persistence composition as the [local worker](../../tests/blob_storage/concurrency_worker.py), via explicitly configured commands with JSON over stdin/stdout. The controller retains all original inputs, acknowledged receipts and operation histories. Worker stdout is reserved for frames and diagnostics use stderr. The worker reopens separately configured service instances with the existing Group B binding (resource locator, namespace, independently expected identity and namespace) and receives an independent OperationalLogger recorder. No actual backend or transport is mandated. For networked integration use independent network clients, such as separate containerized clients connected to the same real service; for the physical tier require two distinct actual client hosts and record the deployed persistent-storage hosts and topology.

Preprovision two disposable logical namespaces (primary and secondary) using the actual approved backend, retain their identity and namespace independently, and provide explicit non-secret resource locators to each client. Both clients must access the same intended persistent namespace for primary and the same other namespace for secondary. Resources and request keys must be isolated from production, developers and other verification runs. Use a fresh plan and output directory for every run. Credentials belong to explicit deployment secret management, never in the JSON plan, command arguments, result, source or handover evidence. The operator must bound any remote service startup and cleanup and arrange for remote owned worker termination even if a controller disconnects. The controller and each client host run independent [test supervision scopes](../verification-infrastructure.md). Launch the host-local supervised worker with a unique artifact directory and finite overall budget. The central supervisor owns local transport processes only; the remote launcher owns its host-local group and detects controller disconnection. Contributor-owned external resources require explicitly recorded ownership and bounded cleanup.

Example plan structure (illustrative nonsensitive configuration, not a production schema):

```json
{
  "revision": "actual-tested-commit",
  "topology": "document actual networked client hosts, storage service hosts and namespace mapping",
  "clients": [
    {
      "label": "client-a",
      "physical_host_id": "verified-physical-a",
      "command": ["ssh", "test-host-a", "cd /checkout/tests && uv run --locked python -m blob_storage.supervised_worker --overall-timeout 300 --artifacts /tmp/unique-group-c-worker-evidence"],
      "primary": {"resource": "explicit-resource-a", "namespace": "primary-test", "expected_identity": "retained-primary-id", "expected_namespace": "primary-test"},
      "secondary": {"resource": "explicit-resource-a", "namespace": "secondary-test", "expected_identity": "retained-secondary-id", "expected_namespace": "secondary-test"}
    },
    {
      "label": "client-b",
      "physical_host_id": "verified-physical-b",
      "command": ["ssh", "test-host-b", "cd /checkout/tests && uv run --locked python -m blob_storage.supervised_worker --overall-timeout 300 --artifacts /tmp/unique-group-c-worker-evidence"],
      "primary": {"resource": "explicit-resource-b", "namespace": "primary-test", "expected_identity": "retained-primary-id", "expected_namespace": "primary-test"},
      "secondary": {"resource": "explicit-resource-b", "namespace": "secondary-test", "expected_identity": "retained-secondary-id", "expected_namespace": "secondary-test"}
    }
  ]
}
```

Use exactly two independently launched client worker commands for this initial suite; each opens two namespace-specific service instances. Locators may differ per client, provided the actual independently retained identity/namespace bindings match. For physical mode the host identifiers must be distinct and independently verified by the operator. A declared label is not proof of physical separation. Record actual network connection and resource identity evidence from the concrete deployment. Plan commands are explicitly supplied by the operator; the controller does not select hardware, deploy or destroy infrastructure.

## Tier 2 — networked integration

From the checkout root, after configuring the actual backend and worker commands:

```bash
cd tests
uv run --locked python -m blob_storage.concurrency_qualification \
  --mode networked --plan /path/to/nonsecret-network-plan.json \
  --overall-timeout 600 --output /path/to/new-network-evidence
```

The controller coordinates prepare/armed/go phases, runs independent writes, identical retries, conflicts, immediate cross-client post-ack retrieval and inspection, unrelated read/write overlap, and cross-namespace negative lookups. It checks a bounded history with controller causal precedence, and checks every recorded acknowledged object and request association during fresh process reopening. Worker clocks are not compared across hosts. The output directory contains supervisor evidence under supervision/ and the behavioral report under qualification/report.json. Collect host-local worker supervision artifacts independently as well. The output contains original operation values and observed outcomes, timestamps and controller observations, identities, configuration namespace labels, and checked prefix precedence. Intermediate planned/observed records are retained on failure. A networked behavioral pass remains subject to actual deployment topology evidence; no infrastructure has been executed here.

## Tier 3 — C18 independent physical hosts

1. On authorized isolated real infrastructure, select two distinct physical client machines and actual deployed storage service hosts. Record tested revision on each, topology, host identity evidence (not just OS hostnames), namespace/resource bindings and how the independent controller retains its oracle. Provision the disposable namespaces with the Group B mechanism. Confirm isolation and independently retained expected bindings.
2. Prepare explicit non-secret plan worker commands launching separate interpreters on the selected machines, use different verified `physical_host_id` values and confirm the real network paths. Ensure each host-local worker uses the supervised launcher, a unique invocation-specific artifact directory and finite overall budget; ensure its owned resources have bounded cleanup and that the controller remains outside the storage backend's state.
3. Run the same controller in physical mode from an independent controller checkout:

```bash
cd tests
uv run --locked python -m blob_storage.concurrency_qualification \
  --mode physical --plan /path/to/nonsecret-physical-plan.json \
  --overall-timeout 600 --output /path/to/new-physical-evidence
```

4. Retain the report and worker diagnostics with actual prepare/go synchronization, original operations/receipts, observed outcomes, causal order and verified recovery after fresh worker reopening. The report records behavioral success pending review of independent physical-host evidence. Retain topology/revision, physical client and storage identities, actual namespace/resource configuration (redacted), exact commands, timing, failures and limitations. Confirm independent machines rather than containers on one machine. Record actual pass status only after reviewing all required evidence.
5. Stop and clean up only the explicitly owned disposable resources. Repeat appropriate failed tests after diagnosis, without automatic retries that conceal failures.

The physical deployment qualification is mandatory. This specification work package cannot mark it passed. Container replacement, power-loss and comprehensive in-flight crash qualification remain separate. No physical or network infrastructure is assumed available here.
