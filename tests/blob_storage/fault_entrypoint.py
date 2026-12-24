"""Fixed Group D scenario registry, including a synthetic suppression regression."""

import json
import sys
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from test_support.scope import run_scenario

from . import fault_cases as cases
from .fault_contract import PendingFaultInjection
from .persistence_pending import PendingPersistence


def suppressed_assertion(directory: Path) -> None:
    """Synthetic resource context suppresses the original Group C assertion."""

    @contextmanager
    def resource(work_dir):
        try:
            yield str(work_dir)
        except AssertionError:
            pass

    @contextmanager
    def provision(target, logger):
        yield SimpleNamespace(identity="synthetic-only")

    # This exercises the integration boundary without a storage implementation.
    synthetic = SimpleNamespace(resource=resource, provision=provision)
    with patch(
        "blob_storage.concurrency_scenarios.create_persistence_adapter", return_value=synthetic
    ):
        with cases.configured(directory / "resource"):
            raise AssertionError("synthetic genuine behavioural assertion")


SCENARIOS = {
    "d01": cases.d01,
    "d02": cases.d02,
    "d03": cases.d03,
    "d04": cases.d04,
    "d05": cases.d05,
    "d06": cases.d06,
    "d07": cases.d07,
    "d08": cases.d08,
    "d09": cases.d09,
    "d10": cases.d10,
    "d11": cases.d11,
    "d12": cases.d12,
    "d13": cases.d13,
    "d14": cases.d14,
    "d15": cases.d15,
    "d16": cases.d16,
    "d17": cases.d17,
    "d18": cases.d18,
    "d19": cases.d19,
    "d20": cases.d20,
    "d22": suppressed_assertion,
}
PARAMETERS = {
    "d02": ("position", (1, 1023, 4096)),
    "d07": ("known", (True, False)),
    "d08": (
        "kind",
        ("empty", "multichunk", "large", "image", "deduplicable", "single", "compressible", "bmp"),
    ),
    "d13": ("fault", ("length", "digest", "identity", "association")),
    "d14": ("delivery", ("delivered", "failed")),
    "d15": ("delivery", ("delivered", "failed")),
    "d19": ("delivery", ("delivered", "failed")),
    "d20": ("seed", (721, 20261223)),
}


def dispatch(plan: dict) -> None:
    case = plan["case"]
    args = plan["parameters"]
    if case in PARAMETERS:
        name, allowed = PARAMETERS[case]
        assert (
            set(args) == {name} and type(args[name]) is type(allowed[0]) and args[name] in allowed
        )
    else:
        assert args == {}
    directory = Path(plan["directory"])
    directory.mkdir()
    SCENARIOS[case](directory, **args)


if __name__ == "__main__":
    plan = json.loads(Path(sys.argv[1]).read_text())
    run_scenario(lambda: dispatch(plan), pending=(PendingPersistence, PendingFaultInjection))
