"""Validated, explicitly allowlisted subordinate Group C scenario dispatch."""

import json
import sys
from pathlib import Path
from typing import Any

from test_support.scope import run_scenario
from test_support.watchdogs import Watchdogs

from . import concurrency_cases as cases
from . import concurrency_harness_cases as harness
from .persistence_pending import PendingPersistence

SCENARIOS = {
    "test_c01_shared_instance": cases.test_c01_shared_instance,
    "test_c02_independent_instances": cases.test_c02_independent_instances,
    "test_c03_independent_processes": cases.test_c03_independent_processes,
    "test_c04_same_content_distinct_keys": cases.test_c04_same_content_distinct_keys,
    "test_c05_simultaneous_identical": cases.test_c05_simultaneous_identical,
    "test_c06_high_contention": cases.test_c06_high_contention,
    "test_c06_extended_contention": cases.test_c06_extended_contention,
    "test_c07_conflicting_unused_key": cases.test_c07_conflicting_unused_key,
    "test_c08_mixed_identical_conflicting": cases.test_c08_mixed_identical_conflicting,
    "test_c09_precommitted_priority": cases.test_c09_precommitted_priority,
    "test_c10_concurrent_retrieve_inspect": cases.test_c10_concurrent_retrieve_inspect,
    "test_c11_immediate_visibility": cases.test_c11_immediate_visibility,
    "test_c12_atomic_publication": cases.test_c12_atomic_publication,
    "test_c13_reads_during_writes": cases.test_c13_reads_during_writes,
    "test_c14_concurrent_namespace_isolation": cases.test_c14_concurrent_namespace_isolation,
    "test_c15_recovery_after_concurrency": cases.test_c15_recovery_after_concurrency,
    "test_c16_seeded_linearizability": cases.test_c16_seeded_linearizability,
    "test_c16_extended_histories": cases.test_c16_extended_histories,
    "test_c17_finite_workload_progress": cases.test_c17_finite_workload_progress,
    "test_worker_timeout_kills_disposable_child": harness.test_worker_timeout_kills_disposable_child,
    "test_worker_prepare_shutdown_protocol": harness.test_worker_prepare_shutdown_protocol,
    "test_worker_history_wire_roundtrip": harness.test_worker_history_wire_roundtrip,
}
PARAMETERS = {
    "test_c06_high_contention": ("count", [12]),
    "test_c06_extended_contention": ("count", [32, 64]),
    "test_c11_immediate_visibility": ("mode", ["instances", "process"]),
    "test_c16_seeded_linearizability": ("seed", [602, 20261223]),
    "test_c16_extended_histories": ("seed", [7, 31, 629, 9001]),
}


def dispatch(plan: dict[str, Any]) -> None:
    case = plan["case"]
    if case == "qualification":
        from .concurrency_qualification import qualify

        assert plan["mode"] in ("networked", "physical")
        qualify(plan["plan"], Path(plan["directory"]), plan["mode"], Watchdogs(**plan["watchdogs"]))
        return
    action = SCENARIOS[case]
    args = plan["parameters"]
    if case in PARAMETERS:
        name, allowed = PARAMETERS[case]
        assert (
            set(args) == {name} and type(args[name]) is type(allowed[0]) and args[name] in allowed
        )
    else:
        assert args == {}
    directory = Path(plan["directory"])
    directory.mkdir(parents=True, exist_ok=False)
    action(directory, **args)


if __name__ == "__main__":
    plan = json.loads(Path(sys.argv[1]).read_text())
    run_scenario(lambda: dispatch(plan), pending=(PendingPersistence,))
