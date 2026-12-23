"""Bounded actual subprocess lifecycles, without backend-specific process assumptions."""

import json
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from .persistence_contract import StorageBinding
from .persistence_harness import (
    Acknowledged,
    Upload,
    check_distinct,
    check_metadata,
    decode_receipt,
    encode_binding,
    encode_receipt,
    encode_upload,
)


@dataclass(frozen=True)
class ProcessAcknowledgements:
    lines: list[str]
    pid: int
    returncode: int


def run_acknowledger(
    command: Sequence[str],
    *,
    count: int,
    stderr_path: Path,
    cwd: Path,
    crash: Callable[[], None] | None,
) -> ProcessAcknowledgements:
    """Read each acknowledgement then immediately finish or abruptly kill the worker.

    If supplied, crash first terminates the actual external persistence boundary.
    The worker receives no graceful shutdown command on either crash path.
    """
    with (
        stderr_path.open("w", encoding="utf-8") as stderr,
        ThreadPoolExecutor(max_workers=1) as reader,
    ):
        with subprocess.Popen(
            command,
            cwd=cwd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=stderr,
            text=True,
            encoding="utf-8",
        ) as process:
            assert process.stdout is not None and process.stdin is not None
            lines: list[str] = []
            deadline = time.monotonic() + 60
            try:
                for _ in range(count):
                    line = reader.submit(process.stdout.readline).result(
                        timeout=max(0, deadline - time.monotonic())
                    )
                    if not line:
                        raise AssertionError(
                            f"Worker ended before all acknowledgements; see {stderr_path}"
                        )
                    lines.append(line)
                if crash is not None:
                    # No receipt validation, inspection, sleep or flush occurs
                    # between observation of the last receipt and interruption.
                    crash()
                    process.kill()
                    expected_returncode = -signal.SIGKILL
                else:
                    process.stdin.write("q")
                    process.stdin.flush()
                    expected_returncode = 0
                returncode = process.wait(timeout=30)
                assert returncode == expected_returncode, (
                    f"Unexpected worker exit; see {stderr_path}"
                )
                return ProcessAcknowledgements(lines, process.pid, returncode)
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait(timeout=30)


def write_in_process(
    binding: StorageBinding,
    uploads: Sequence[Upload],
    work_dir: Path,
    *,
    crash: Callable[[], None] | None = None,
) -> tuple[list[Acknowledged], int]:
    plan = work_dir / "writer-plan.json"
    plan.write_text(
        json.dumps(
            {
                "binding": encode_binding(binding),
                "uploads": [encode_upload(upload) for upload in uploads],
            }
        ),
        encoding="utf-8",
    )
    result = run_acknowledger(
        [sys.executable, "-m", "blob_storage.persistence_worker", "write", str(plan)],
        count=len(uploads),
        stderr_path=work_dir / "writer.stderr",
        cwd=Path(__file__).resolve().parents[1],
        crash=crash,
    )
    acknowledged = []
    for upload, line in zip(uploads, result.lines, strict=True):
        receipt = decode_receipt(json.loads(line))
        check_metadata(receipt, upload)
        acknowledged.append(Acknowledged(upload, receipt))
    check_distinct(acknowledged)
    return acknowledged, result.pid


def verify_in_process(
    binding: StorageBinding, acknowledged: Sequence[Acknowledged], work_dir: Path
) -> None:
    plan = work_dir / "reader-plan.json"
    plan.write_text(
        json.dumps(
            {
                "binding": encode_binding(binding),
                "acknowledged": [
                    {"upload": encode_upload(item.upload), "receipt": encode_receipt(item.receipt)}
                    for item in acknowledged
                ],
            }
        ),
        encoding="utf-8",
    )
    result = subprocess.run(
        [sys.executable, "-m", "blob_storage.persistence_worker", "verify", str(plan)],
        cwd=Path(__file__).resolve().parents[1],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    (work_dir / "reader.stdout").write_text(result.stdout, encoding="utf-8")
    (work_dir / "reader.stderr").write_text(result.stderr, encoding="utf-8")
    assert result.returncode == 0, (
        f"Fresh-process recovery failed; see {work_dir / 'reader.stderr'}"
    )
