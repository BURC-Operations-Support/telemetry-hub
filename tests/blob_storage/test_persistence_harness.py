"""Executable checks of architect-owned verification machinery, not storage qualification."""

import ast
import hashlib
import json
import signal
import sys
from pathlib import Path
from uuid import UUID

import pytest

from telemetryhub.blob_storage import BlobMetadata

from .deployment_qualification import append_record, read_oracle
from .persistence_contract import StorageBinding, StorageTarget
from .persistence_harness import (
    Acknowledged,
    Upload,
    check_distinct,
    encode_binding,
    encode_receipt,
    encode_upload,
)
from .persistence_process import run_acknowledger


def test_group_b_acceptance_import_boundary() -> None:
    tree = ast.parse(Path(__file__).with_name("test_group_b.py").read_text(encoding="utf-8"))
    allowed = {
        "io",
        "random",
        "collections.abc",
        "contextlib",
        "dataclasses",
        "pathlib",
        "pytest",
        "telemetryhub.blob_storage",
        "harness",
        "persistence_contract",
        "persistence_harness",
        "persistence_pending",
        "persistence_process",
    }
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            assert all(alias.name in allowed for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert node.module in allowed


@pytest.mark.parametrize("crash", [False, True], ids=["graceful", "sigkill"])
def test_process_control_harness(tmp_path: Path, crash: bool) -> None:
    # A disposable Python child with no storage implementation: verify actual
    # IPC and interruption bypass its finally block, without claiming durability.
    marker = tmp_path / "graceful-cleanup"
    command = [
        sys.executable,
        "-c",
        """
import pathlib, sys
try:
    print('ack', flush=True)
    sys.stdin.read(1)
finally:
    pathlib.Path(sys.argv[1]).write_text('closed')
""",
        str(marker),
    ]
    result = run_acknowledger(
        command,
        count=1,
        stderr_path=tmp_path / "stderr",
        cwd=tmp_path,
        crash=(lambda: None) if crash else None,
    )
    assert result.lines == ["ack\n"]
    assert result.returncode == (-signal.SIGKILL if crash else 0)
    assert marker.exists() is (not crash)


def test_deployment_oracle_rejects_incomplete_or_changed_records(tmp_path: Path) -> None:
    original = Upload("synthetic-request", b"original")
    receipt = BlobMetadata(
        UUID(int=1), len(original.data), hashlib.sha256(original.data).hexdigest()
    )
    binding = StorageBinding(StorageTarget("synthetic-resource", "test"), "independent-id", "test")
    path = tmp_path / "oracle.jsonl"
    with path.open("x", encoding="utf-8") as stream:
        append_record(stream, {"version": 1, "binding": encode_binding(binding)})
        append_record(
            stream, {"upload": encode_upload(original), "receipt": encode_receipt(receipt)}
        )
    assert read_oracle(path, binding, [original]) == [Acknowledged(original, receipt)]
    with pytest.raises(AssertionError, match="Incomplete"):
        read_oracle(path, binding, [original, Upload("missing", b"more")])
    wrong_binding = StorageBinding(binding.target, "wrong-id", "test")
    with pytest.raises(AssertionError):
        read_oracle(path, wrong_binding, [original])
    lines = path.read_text().splitlines()
    changed = json.loads(lines[1])
    changed["receipt"]["sha256"] = "0" * 64
    path.write_text(lines[0] + "\n" + json.dumps(changed) + "\n")
    with pytest.raises(AssertionError):
        read_oracle(path, binding, [original])


def test_oracle_rejects_shared_logical_identity() -> None:
    data = b"equal"
    receipt = BlobMetadata(UUID(int=7), len(data), hashlib.sha256(data).hexdigest())
    with pytest.raises(AssertionError):
        check_distinct(
            [
                Acknowledged(Upload("request-a", data), receipt),
                Acknowledged(Upload("request-b", data), receipt),
            ]
        )
