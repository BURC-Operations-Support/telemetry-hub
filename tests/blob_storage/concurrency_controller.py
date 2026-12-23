"""Controller for bounded isolated local or network-launched workers."""

import json
import os
import queue
import subprocess
import sys
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from threading import Thread
from typing import Any

from test_support.scope import remember_failure, set_stage, within_scope

from .concurrency_model import Observation, Operation
from .concurrency_protocol import (
    Watchdogs,
    decode_operation,
    decode_outcome,
    encode_operation,
    encode_outcome,
)
from .persistence_contract import StorageBinding
from .persistence_harness import encode_binding


@dataclass(frozen=True)
class WorkerSpec:
    label: str
    command: tuple[str, ...]
    callers: dict[str, StorageBinding]
    shared: bool = False
    clock_domain: str = "local"


def local_specs(binding: StorageBinding, callers: int, mode: str) -> list[WorkerSpec]:
    command = (sys.executable, "-m", "blob_storage.concurrency_worker")
    bindings = {f"caller-{i}": binding for i in range(callers)}
    if mode == "process":
        return [WorkerSpec(name, command, {name: value}) for name, value in bindings.items()]
    assert mode in ("shared", "instances")
    return [WorkerSpec("local", command, bindings, shared=mode == "shared")]


class BatchTimeout(AssertionError):
    """A watchdog expired; verification has failed."""


class WorkerPool:
    """Dedicated interpreters with a common phase deadline and bounded cleanup."""

    def __init__(
        self, specs: list[WorkerSpec], directory: Path, watchdogs: Watchdogs | None = None
    ) -> None:
        assert specs and len({spec.label for spec in specs}) == len(specs)
        self.specs = specs
        self.directory = directory
        self.watchdogs = watchdogs or Watchdogs.from_environment()
        self.processes: list[subprocess.Popen[str]] = []
        self.diagnostics: list[Any] = []
        self.io_threads: list[Thread] = []
        self.observations: list[Observation] = []
        self.identities: list[dict[str, Any]] = []
        self.counter = 0

    def _tick(self) -> int:
        self.counter += 1
        return self.counter

    def __enter__(self) -> "WorkerPool":
        if not within_scope():
            raise RuntimeError("WorkerPool must run inside a supervised execution scope")
        self.directory.mkdir(parents=True, exist_ok=True)
        set_stage("worker-startup", workers=[spec.label for spec in self.specs])
        try:
            for i, spec in enumerate(self.specs):
                stderr = (self.directory / f"worker-{i}.stderr").open("w", encoding="utf-8")
                self.diagnostics.append(stderr)
                self.processes.append(
                    subprocess.Popen(
                        spec.command,
                        cwd=Path(__file__).resolve().parents[1],
                        stdin=subprocess.PIPE,
                        stdout=subprocess.PIPE,
                        stderr=stderr,
                        text=True,
                        encoding="utf-8",
                        # Local workers inherit the outer supervisor-owned group.
                        start_new_session=False,
                    )
                )
                assert os.getpgid(self.processes[-1].pid) == os.getpgrp()
            responses = self.exchange(
                [
                    {
                        "callers": {
                            name: encode_binding(binding) for name, binding in spec.callers.items()
                        },
                        "shared": spec.shared,
                        "watchdogs": asdict(self.watchdogs),
                    }
                    for spec in self.specs
                ],
                self.watchdogs.startup,
            )
            for response, _, _ in responses:
                assert response["ready"] is True
                self.identities.append(response)
            return self
        except BaseException as exc:
            remember_failure(exc)
            set_stage("worker-cleanup", workers=[spec.label for spec in self.specs])
            self.abort()
            raise

    def exchange(
        self, commands: list[dict[str, Any]], timeout: float
    ) -> list[tuple[dict[str, Any], int, int]]:
        command_name = commands[0].get("command", "startup")
        stage = (
            "worker-startup"
            if command_name == "startup"
            else "worker-cleanup"
            if command_name == "close"
            else "operation-batch"
        )
        set_stage(
            stage,
            commands=[command.get("command", "startup") for command in commands],
            callers=[command.get("callers", []) for command in commands],
            timeout=timeout,
        )
        results: queue.Queue[tuple[int, Any]] = queue.Queue()
        dispatched = []
        deadline = time.monotonic() + timeout

        def communicate(index: int, command: dict[str, Any]) -> None:
            try:
                process = self.processes[index]
                assert process.stdin is not None and process.stdout is not None
                process.stdin.write(json.dumps(command) + "\n")
                process.stdin.flush()
                line = process.stdout.readline()
                if not line:
                    raise RuntimeError(
                        f"Worker {index} exited; see {self.directory / f'worker-{index}.stderr'}"
                    )
                results.put((index, json.loads(line)))
            except Exception as exc:
                results.put((index, exc))

        for index, command in enumerate(commands):
            dispatched.append(self._tick())
            thread = Thread(target=communicate, args=(index, command), daemon=True)
            self.io_threads = [item for item in self.io_threads if item.is_alive()]
            self.io_threads.append(thread)
            thread.start()
        pending = set(range(len(commands)))
        received: dict[int, tuple[dict[str, Any], int, int]] = {}
        try:
            while pending:
                try:
                    index, result = results.get(timeout=max(0, deadline - time.monotonic()))
                except queue.Empty:
                    raise BatchTimeout(
                        f"Deadline {timeout}s exceeded; outstanding workers "
                        f"{[self.specs[i].label for i in sorted(pending)]}; "
                        f"outstanding callers {[[op['caller'] for op in commands[i].get('operations', [])] or commands[i].get('callers', []) for i in sorted(pending)]}; "
                        f"completed prior history {self.observations}; received {received}; diagnostics {self.directory}"
                    ) from None
                if isinstance(result, Exception):
                    raise AssertionError(
                        f"Worker {self.specs[index].label} failed; outstanding workers {sorted(pending)}; commands {commands}; completed history {self.observations}; diagnostics {self.directory}"
                    ) from result
                received[index] = (result, dispatched[index], self._tick())
                pending.remove(index)
            return [received[i] for i in range(len(commands))]
        except BaseException as exc:
            remember_failure(exc)
            set_stage("worker-cleanup", workers=[spec.label for spec in self.specs])
            self.abort()
            raise

    def batch(self, operations: list[Operation], timeout: float) -> list[Observation]:
        assert len({op.identity for op in operations}) == len(operations)
        assert len({op.caller for op in operations}) == len(operations)
        assert all(sum(op.caller in spec.callers for spec in self.specs) == 1 for op in operations)
        batches = [[op for op in operations if op.caller in spec.callers] for spec in self.specs]
        prepared = self.exchange(
            [
                {
                    "command": "prepare",
                    "timeout": timeout,
                    "operations": [encode_operation(op) for op in batch],
                }
                for batch in batches
            ],
            self.watchdogs.barrier,
        )
        assert all(response["armed"] for response, _, _ in prepared)
        responses = self.exchange(
            [{"command": "go", "callers": [op.caller for op in batch]} for batch in batches],
            timeout,
        )
        observations = []
        for spec, batch, (response, dispatched, received) in zip(
            self.specs, batches, responses, strict=True
        ):
            expected = {op.identity: op for op in batch}
            actual = set()
            for record in response["records"]:
                op = decode_operation(record["operation"])
                if op.identity in expected:
                    assert op == expected[op.identity]
                    assert op.identity not in actual
                    actual.add(op.identity)
                else:
                    base, separator, kind = op.identity.rpartition(":")
                    assert separator and base in expected and expected[base].probe
                    assert kind in ("inspect", "retrieve") and op.kind == kind
                    assert (
                        op.caller == expected[base].caller
                        and op.namespace == expected[base].namespace
                    )
                observations.append(
                    Observation(
                        op,
                        decode_outcome(record["outcome"]),
                        record["invoked"],
                        record["completed"],
                        spec.clock_domain,
                        dispatched,
                        received,
                    )
                )
            assert actual == set(expected)
        self.observations.extend(observations)
        return observations

    def abort(self) -> None:
        # Inner controller owns only direct worker handles. The outer supervisor
        # owns the containing group, including descendants of exited workers.
        # Never signal that group here.
        for process in self.processes:
            if process.poll() is None:
                try:
                    process.kill()
                except ProcessLookupError:
                    pass
        deadline = time.monotonic() + self.watchdogs.cleanup
        for process in self.processes:
            process.wait(timeout=max(0, deadline - time.monotonic()))
        for thread in self.io_threads:
            thread.join(timeout=max(0, deadline - time.monotonic()))
        live = any(thread.is_alive() for thread in self.io_threads)
        if not live:
            for process in self.processes:
                if process.stdin is not None:
                    process.stdin.close()
                if process.stdout is not None:
                    process.stdout.close()
        for diagnostic in self.diagnostics:
            diagnostic.close()
        self.processes.clear()
        self.diagnostics.clear()
        assert not live, "Worker pipe cleanup exceeded the shared deadline"

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        try:
            # Persist observations only after the workload, not between an
            # acknowledgement and its immediate visibility probe.
            self.directory.joinpath("history.json").write_text(
                json.dumps(
                    [
                        {
                            "operation": encode_operation(item.operation),
                            "outcome": encode_outcome(item.outcome),
                            "invoked": item.invoked,
                            "completed": item.completed,
                            "clock_domain": item.clock_domain,
                            "dispatched": item.dispatched,
                            "received": item.received,
                        }
                        for item in self.observations
                    ],
                    indent=2,
                ),
                encoding="utf-8",
            )
            if self.processes and exc_type is None:
                responses = self.exchange(
                    [{"command": "close"} for _ in self.specs], self.watchdogs.cleanup
                )
                assert all(response["closed"] for response, _, _ in responses)
                deadline = time.monotonic() + self.watchdogs.cleanup
                for process in self.processes:
                    assert process.wait(timeout=max(0, deadline - time.monotonic())) == 0
        finally:
            if exc is not None:
                remember_failure(exc)
            set_stage("worker-cleanup", workers=[spec.label for spec in self.specs])
            self.abort()
