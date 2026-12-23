"""Independent POSIX test lifecycle supervisor.

Ownership comes from creating a session leader, not from discovering descendants.
The leader remains unreaped until group-wide termination and live-membership
verification are complete, even when the scenario controller has already exited.
"""

import json
import os
import signal
import subprocess
import sys
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from threading import Event, Thread
from typing import Any

from .scope import atomic_json, within_scope
from .watchdogs import validate_overall

_POLL = 0.02
# On unverified cleanup retain the unreaped ownership anchor. In particular,
# never let Popen's destructor reap it and subsequently signal its old PGID.
_unresolved_anchors: list[subprocess.Popen[bytes]] = []


@dataclass(frozen=True)
class SupervisionResult:
    identity: str
    outcome: str
    detail: dict[str, Any]
    stage: dict[str, Any]
    elapsed: float
    deadline: float
    pgid: int
    cleanup_ok: bool
    cleanup_error: str | None
    artifacts: str


def _read_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    with path.open("rb") as stream:
        raw = stream.read(2_000_001)
    if len(raw) > 2_000_000:
        raise ValueError(f"Oversized protocol file: {path.name}")
    result = json.loads(raw)
    if not isinstance(result, dict):
        raise ValueError(f"Invalid protocol file: {path.name}")
    return result


def _exited_unreaped(pid: int) -> bool:
    result = os.waitid(os.P_PID, pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
    return result is not None and result.si_pid != 0


def live_group_members(pgid: int, deadline: float) -> list[int]:
    """Read-only confirmation of live members of an already-owned group.

    This query never chooses termination targets. Linux procfs and macOS ps
    supply state because signal 0 alone cannot distinguish zombies from live
    processes. The unreaped anchor prevents group-ID reuse during the query.
    """
    members = []
    if sys.platform == "linux":
        for entry in Path("/proc").iterdir():
            if time.monotonic() >= deadline:
                raise TimeoutError("Process-state verification deadline")
            if not entry.name.isdecimal():
                continue
            try:
                fields = (entry / "stat").read_text().rsplit(")", 1)[1].split()
            except FileNotFoundError, ProcessLookupError:
                continue
            if int(fields[2]) == pgid and fields[0] not in ("Z", "X"):
                members.append(int(entry.name))
    elif sys.platform == "darwin":
        result = subprocess.run(
            ["/bin/ps", "-g", str(pgid), "-o", "pid=,pgid=,stat="],
            capture_output=True,
            text=True,
            timeout=max(0.001, deadline - time.monotonic()),
        )
        if result.returncode not in (0, 1) or result.stderr:
            raise RuntimeError(f"Cannot verify owned group state: {result.stderr.strip()}")
        for line in result.stdout.splitlines():
            pid, group, state = line.split()
            if int(group) == pgid and not state.startswith(("Z", "X")):
                members.append(int(pid))
    else:
        raise RuntimeError("Process supervision supports Linux and macOS")
    return members


class _Relay:
    """Transport-transparent byte relay; blocking IO cannot block supervisor.

    Only the dedicated launcher process uses this relay. Daemon threads use
    unbuffered file-descriptor IO, so an absent peer cannot hold a Python
    buffered-stream lock during interpreter shutdown.
    """

    def __init__(self) -> None:
        self.child_input, self.input = os.pipe()
        self.output, self.child_output = os.pipe()
        self.disconnected = Event()
        self.output_done = Event()

    def close_child_ends(self) -> None:
        os.close(self.child_input)
        os.close(self.child_output)

    def start(self) -> None:
        def copy(source: int, destination: int, *, incoming: bool) -> None:
            try:
                while True:
                    data = os.read(source, 65536)
                    if not data:
                        if incoming:
                            self.disconnected.set()
                        return
                    while data:
                        count = os.write(destination, data)
                        data = data[count:]
            except OSError:
                self.disconnected.set()
            finally:
                os.close(destination if incoming else source)
                if not incoming:
                    self.output_done.set()

        Thread(target=copy, args=(0, self.input), kwargs={"incoming": True}, daemon=True).start()
        Thread(target=copy, args=(self.output, 1), kwargs={"incoming": False}, daemon=True).start()


class TestProcessSupervisor:
    """Own one dedicated execution scope per invocation, outside all backend code."""

    __test__ = False

    def __init__(self, *, timeout: float, cleanup: float = 5) -> None:
        self.timeout = validate_overall(timeout)
        if not 0 < cleanup <= 120:
            raise ValueError("Cleanup deadline must be in (0, 120] seconds")
        self.cleanup = cleanup

    def run(
        self, command: list[str], directory: Path, *, identity: str, relay: bool = False
    ) -> SupervisionResult:
        if within_scope():
            raise RuntimeError("Nested local supervisor would escape the owned process group")
        directory.mkdir(parents=True, exist_ok=False)
        directory = directory.resolve()
        started = time.monotonic()
        deadline = started + self.timeout
        channel = _Relay() if relay else None
        fds = (channel.child_input, channel.child_output) if channel else ()
        with (
            (directory / "stdout.log").open("wb") as stdout,
            (directory / "stderr.log").open("wb") as stderr,
        ):
            anchor = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "test_support.scope_anchor",
                    str(directory),
                    str(fds[0] if fds else -1),
                    str(fds[1] if fds else -1),
                    *command,
                ],
                cwd=Path(__file__).resolve().parents[1],
                stdin=subprocess.PIPE,
                stdout=stdout,
                stderr=stderr,
                start_new_session=True,
                pass_fds=fds,
            )
            if channel:
                channel.close_child_ends()
            assert anchor.stdin is not None
            pgid = anchor.pid
            outcome = "abnormal"
            detail: dict[str, Any] = {}
            cleanup_ok = False
            cleanup_error = None
            owned = False
            try:
                # Popen completed setsid before returning. Verify actual
                # ownership before allowing the scenario to execute.
                if os.getpgid(pgid) != pgid or os.getsid(pgid) != pgid:
                    raise RuntimeError("Could not establish dedicated scope ownership")
                owned = True
                atomic_json(
                    directory / "ownership.json",
                    {
                        "leader": pgid,
                        "pgid": pgid,
                        "supervisor": os.getpid(),
                        "supervisor_group": os.getpgrp(),
                        "deadline": self.timeout,
                        "identity": identity,
                    },
                )
                anchor.stdin.write(b"G")
                anchor.stdin.flush()
                if channel:
                    channel.start()
                while True:
                    exit_status = _read_json(directory / "controller-exit.json")
                    if exit_status:
                        if exit_status["returncode"] != 0:
                            detail = {"returncode": exit_status["returncode"]}
                        elif relay:
                            outcome = "success"
                        else:
                            detail = _read_json(directory / "scenario-result.json")
                            value = detail.get("outcome")
                            if value in (
                                "success",
                                "pending",
                                "assertion_failure",
                                "unexpected_failure",
                            ):
                                outcome = value
                            else:
                                detail = {
                                    "message": "Controller exited without a valid scenario outcome"
                                }
                        break
                    if channel and channel.disconnected.is_set():
                        outcome = "disconnected"
                        detail = {"message": "Controller transport disconnected"}
                        break
                    if _exited_unreaped(pgid):
                        detail = {"message": "Ownership anchor exited abnormally"}
                        break
                    if time.monotonic() >= deadline:
                        outcome = "timeout"
                        detail = {"message": "Entire test lifecycle deadline exceeded"}
                        break
                    time.sleep(min(_POLL, max(0, deadline - time.monotonic())))
            except Exception as exc:
                detail = {"message": str(exc), "exception": type(exc).__name__}
            finally:
                cleanup_deadline = time.monotonic() + self.cleanup
                try:
                    if owned:
                        # Group termination is unconditional, independent of
                        # controller/worker exit. Never poll or reap the anchor
                        # before the final group-wide signal and verification.
                        try:
                            os.killpg(pgid, signal.SIGKILL)
                        except ProcessLookupError:
                            pass
                        while True:
                            live = live_group_members(pgid, cleanup_deadline)
                            if not live and _exited_unreaped(pgid):
                                break
                            if time.monotonic() >= cleanup_deadline:
                                raise TimeoutError(f"Owned group still live: {live}")
                            time.sleep(min(_POLL, max(0, cleanup_deadline - time.monotonic())))
                        atomic_json(
                            directory / "cleanup.json",
                            {
                                "group_signal": "SIGKILL",
                                "verified_live_members": [],
                                "anchor_exited_unreaped": True,
                                "group": pgid,
                            },
                        )
                        anchor.wait(timeout=max(0, cleanup_deadline - time.monotonic()))
                    else:
                        # No group authority was established. Only the directly
                        # created child may be terminated, before its start gate.
                        anchor.kill()
                        anchor.wait(timeout=max(0, cleanup_deadline - time.monotonic()))
                        raise RuntimeError("Scope ownership could not be verified")
                    if channel and not channel.output_done.wait(
                        max(0, cleanup_deadline - time.monotonic())
                    ):
                        raise TimeoutError("Transport output collection exceeded cleanup deadline")
                    cleanup_ok = True
                except Exception as exc:
                    cleanup_error = f"{type(exc).__name__}: {exc}"
                    if anchor.returncode is None:
                        _unresolved_anchors.append(anchor)
                finally:
                    anchor.stdin.close()
            stage = _read_json(directory / "stage.json")
            original = _read_json(directory / "original-failure.json")
            if original:
                detail["original_failure"] = original
            result = SupervisionResult(
                identity,
                outcome,
                detail,
                stage,
                time.monotonic() - started,
                self.timeout,
                pgid,
                cleanup_ok,
                cleanup_error,
                str(directory),
            )
            atomic_json(directory / "supervisor-result.json", asdict(result))
            return result
