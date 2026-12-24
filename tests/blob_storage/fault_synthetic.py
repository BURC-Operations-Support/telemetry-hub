"""Non-storage process exercising the same gate and writer marker protocol."""

import subprocess
import sys
from pathlib import Path
from threading import Event

from test_support.scope import run_scenario, scope_directory

from .fault_process import wait_marker
from .fault_streams import GatedInput

DATA = b"original bytes"


def child(directory: Path, mode: str) -> None:
    source = GatedInput(DATA, directory, mode, 10)
    while source.read(4):
        pass
    Event().wait()


def scenario(mode: str) -> None:
    directory = scope_directory()
    assert directory is not None
    child_directory = directory / "child"
    child_directory.mkdir()
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "blob_storage.fault_synthetic",
            "child",
            str(child_directory),
            "eof" if mode == "eof" else "incomplete",
        ]
    )
    marker = wait_marker(process, child_directory / "boundary.json")
    assert marker["eof"] is (mode == "eof")
    if mode == "timeout":
        Event().wait()
    process.kill()
    assert process.wait(timeout=3) < 0


if __name__ == "__main__":
    if sys.argv[1] == "child":
        child(Path(sys.argv[2]), sys.argv[3])
    else:
        run_scenario(lambda: scenario(sys.argv[1]))
