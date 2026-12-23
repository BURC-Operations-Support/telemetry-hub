"""Synthetic oracle, fault-stream and orchestration verification, no storage backend."""

import ast
import json
import sys
from pathlib import Path
from uuid import UUID

import pytest
from test_support.supervisor import TestProcessSupervisor

from telemetryhub.blob_storage import BlobIntegrityError, BlobStorageError, BlobUnavailableError

from .concurrency_model import Object, metadata
from .fault_model import RecoveryModel
from .fault_streams import FailingInput, FailingOutput, StreamFailure

ID = UUID(int=1)
OTHER = UUID(int=2)
DATA = b"original bytes"


def test_failure_classes() -> None:
    assert issubclass(BlobIntegrityError, BlobStorageError)
    assert issubclass(BlobUnavailableError, BlobStorageError)
    assert not issubclass(BlobIntegrityError, BlobUnavailableError)


def test_stream_fault_positions() -> None:
    source = FailingInput(DATA, 3)
    assert source.read(1) == DATA[:1]
    assert source.read(100) == DATA[1:3]
    with pytest.raises(StreamFailure):
        source.read()
    assert source.failed and not source.closed
    target = FailingOutput(4)
    assert target.write(DATA) == 4
    with pytest.raises(StreamFailure):
        target.write(DATA[4:])
    assert target.getvalue() == DATA[:4] and target.failed and not target.closed


def test_oracle_acknowledged_and_uncertain_resolution() -> None:
    model = RecoveryModel("test")
    model.acknowledge("prior", DATA, metadata(ID, DATA))
    model.interrupted("uncertain", b"complete")
    model.acknowledge("uncertain", b"complete", metadata(OTHER, b"complete"))
    model.acknowledge("uncertain", b"complete", metadata(OTHER, b"complete"))
    model.require_complete(
        [
            Object("test", "prior", DATA, metadata(ID, DATA)),
            Object("test", "uncertain", b"complete", metadata(OTHER, b"complete")),
        ]
    )


@pytest.mark.parametrize("committed", [True, False])
def test_uncertain_competing_request_either_legal_winner(committed: bool) -> None:
    model = RecoveryModel("test")
    model.interrupted("key", DATA)
    if committed:
        model.resolve_conflict("key", b"competitor", DATA, metadata(ID, DATA))
    else:
        model.acknowledge("key", b"competitor", metadata(ID, b"competitor"))
    assert not model.uncertain


def test_oracle_rejects_lost_acknowledged_data() -> None:
    model = RecoveryModel("test")
    model.acknowledge("key", DATA, metadata(ID, DATA))
    with pytest.raises(AssertionError):
        model.require_complete([])


def test_oracle_rejects_corrupted_committed_content() -> None:
    model = RecoveryModel("test")
    receipt = metadata(ID, DATA)
    model.acknowledge("key", DATA, receipt)
    with pytest.raises(AssertionError):
        model.observe(model.committed[0], b"corrupted", receipt)


@pytest.mark.parametrize(
    "kind", ["new_id", "duplicate_id", "wrong_metadata", "conflicting_success"]
)
def test_oracle_rejects_inconsistent_commitment(kind: str) -> None:
    model = RecoveryModel("test")
    model.acknowledge("key", DATA, metadata(ID, DATA))
    key, value, receipt = {
        "new_id": ("key", DATA, metadata(OTHER, DATA)),
        "duplicate_id": ("other", DATA, metadata(ID, DATA)),
        "wrong_metadata": ("other", DATA, metadata(OTHER, b"bad")),
        "conflicting_success": ("key", b"other", metadata(OTHER, b"other")),
    }[kind]
    with pytest.raises(AssertionError):
        model.acknowledge(key, value, receipt)


def test_oracle_does_not_assume_rollback_or_commitment() -> None:
    model = RecoveryModel("test")
    model.interrupted("key", DATA)
    with pytest.raises(AssertionError, match="inconclusive"):
        model.require_complete([])
    with pytest.raises(AssertionError, match="no possible"):
        model.resolve_conflict("key", b"competitor", b"invented", metadata(ID, b"invented"))
    model.resolve_conflict("key", b"competitor", DATA, metadata(ID, DATA))


def test_oracle_rejects_known_incomplete_publication() -> None:
    model = RecoveryModel("test")
    model.interrupted("key", DATA, incomplete=True)
    with pytest.raises(AssertionError, match="partial"):
        model.acknowledge("key", DATA[:3], metadata(ID, DATA[:3]))
    with pytest.raises(AssertionError, match="no possible"):
        model.resolve_conflict("key", b"competitor", DATA, metadata(ID, DATA))
    model.acknowledge("key", DATA, metadata(ID, DATA))


@pytest.mark.parametrize("mode", ["incomplete", "eof", "timeout"])
def test_fault_process_orchestration(tmp_path: Path, mode: str) -> None:
    result = TestProcessSupervisor(timeout=1.5 if mode == "timeout" else 5, cleanup=3).run(
        [sys.executable, "-m", "blob_storage.fault_synthetic", mode],
        tmp_path / "scope",
        identity=f"synthetic-{mode}",
    )
    assert result.cleanup_ok
    assert result.outcome == ("timeout" if mode == "timeout" else "success")
    scope = Path(result.artifacts)
    marker = json.loads((scope / "child" / "boundary.json").read_text())
    assert marker["eof"] is (mode == "eof")
    assert marker["consumed"] == (len(DATA) if mode == "eof" else 1)
    cleanup = json.loads((scope / "cleanup.json").read_text())
    assert cleanup["verified_live_members"] == []


def test_group_d_dependency_boundaries() -> None:
    root = Path(__file__).resolve().parents[2]
    for path in (root / "src" / "telemetryhub").rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.ImportFrom):
                assert not (node.module or "").startswith(("blob_storage.fault", "test_support"))
            if isinstance(node, ast.Import):
                assert not any(
                    alias.name.startswith(("blob_storage.fault", "test_support"))
                    for alias in node.names
                )
    for name in ("fault_contract.py", "fault_cases.py", "test_group_d.py"):
        tree = ast.parse(Path(__file__).with_name(name).read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                assert not (node.module or "").startswith(
                    ("telemetryhub.infrastructure", "psycopg")
                )
    assert not list(
        (root / "src" / "telemetryhub" / "infrastructure" / "blob_storage").glob("fault*.py")
    )
