"""Bounded actual writer-process interruption inside the owned test scope."""

import json
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from test_support.scope import atomic_json, set_stage, within_scope
from test_support.watchdogs import Watchdogs

from .persistence_contract import CrashBoundary, CrashKind, PersistenceAdapter, StorageBinding
from .persistence_harness import Upload, encode_binding, encode_upload


def wait_marker(process: subprocess.Popen[bytes], path: Path) -> dict:
    deadline = time.monotonic() + Watchdogs.from_environment().multiprocess
    while not path.exists():
        if process.poll() is not None:
            raise AssertionError(f"Writer exited {process.returncode} before {path.name}")
        if time.monotonic() >= deadline:
            raise TimeoutError(f"Writer did not reach {path.name}")
        time.sleep(0.01)
    return json.loads(path.read_text())


@contextmanager
def writer(
    binding: StorageBinding, upload: Upload, directory: Path, mode: str
) -> Iterator[subprocess.Popen[bytes]]:
    assert within_scope()
    directory.mkdir()
    plan = directory / "plan.json"
    atomic_json(
        plan, {"binding": encode_binding(binding), "upload": encode_upload(upload), "mode": mode}
    )
    set_stage("writer-startup", mode=mode, directory=str(directory))
    with (directory / "writer.stderr").open("wb") as stderr:
        process = subprocess.Popen(
            [sys.executable, "-m", "blob_storage.fault_worker", str(plan)],
            stdout=stderr,
            stderr=stderr,
        )
        try:
            yield process
        finally:
            if process.poll() is None:
                process.kill()
            process.wait(timeout=Watchdogs.from_environment().cleanup)


def crash(
    adapter: PersistenceAdapter,
    binding: StorageBinding,
    process: subprocess.Popen[bytes],
    boundary: CrashBoundary,
) -> None:
    assert boundary.description.strip()
    assert process.poll() is None, "Writer exited before controlled interruption"
    set_stage("interrupt-storage", boundary=boundary.description, kind=boundary.kind.value)
    if boundary.kind is CrashKind.EXTERNAL_STORAGE_SERVICE:
        adapter.crash_external_storage(binding)
    else:
        assert boundary.kind is CrashKind.WORKER_PROCESS
    if process.poll() is None:
        process.kill()
    process.wait(timeout=Watchdogs.from_environment().cleanup)
