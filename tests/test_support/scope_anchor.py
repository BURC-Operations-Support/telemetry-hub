"""Ownership anchor: session leader kept alive until final group termination.

The outer supervisor establishes and retains ownership of this process before
sending the start gate. A separate controller child runs the scenario. Its exit
is reported by file, never by reaping the anchor. If the supervising parent
disappears, the control pipe closes and the anchor terminates its own scope.
"""

import os
import select
import signal
import subprocess
import sys
from pathlib import Path

from .scope import SCOPE_DIRECTORY, SCOPE_GROUP, atomic_json


def main() -> None:
    directory = Path(sys.argv[1])
    input_fd, output_fd = (int(value) for value in sys.argv[2:4])
    command = sys.argv[4:]
    assert os.getpid() == os.getpgrp() == os.getsid(0)
    if os.read(0, 1) != b"G":
        return
    env = dict(os.environ, **{SCOPE_DIRECTORY: str(directory), SCOPE_GROUP: str(os.getpgrp())})
    try:
        controller = subprocess.Popen(
            command,
            stdin=input_fd if input_fd >= 0 else subprocess.DEVNULL,
            stdout=output_fd if output_fd >= 0 else None,
            env=env,
        )
        atomic_json(directory / "controller.json", {"pid": controller.pid})
    finally:
        for fd in (input_fd, output_fd):
            if fd >= 0:
                os.close(fd)
    while True:
        if controller.poll() is not None:
            atomic_json(directory / "controller-exit.json", {"returncode": controller.returncode})
            # Only the outer owner may finalize a normal scope. Do not exit
            # and allow its process-group identifier to be reused prematurely.
            break
        if select.select([0], [], [], 0.02)[0] and not os.read(0, 1):
            os.killpg(os.getpgrp(), signal.SIGKILL)
    # Parent disappearance is a fail-safe, not the normal termination path.
    if not os.read(0, 1):
        os.killpg(os.getpgrp(), signal.SIGKILL)


if __name__ == "__main__":
    main()
