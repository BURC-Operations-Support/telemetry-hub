"""Group A architecture checks independent of the chosen storage technology."""

import ast
import io
import logging
import logging.config
import subprocess
import sys
from pathlib import Path

import pytest

from telemetryhub.blob_storage import BlobNotFoundError
from telemetryhub.infrastructure.operational_logging import StructuredLogger

from .harness import BackendFactory, RecordingLogger
from .pending import pending_backend
from .test_group_a import assert_empty_warning, read, store


def test_arch01_backend_independent_acceptance_bodies() -> None:
    tree = ast.parse(Path(__file__).with_name("test_group_a.py").read_text(encoding="utf-8"))
    permitted = {
        "hashlib",
        "io",
        "pathlib",
        "random",
        "struct",
        "zlib",
        "uuid",
        "pytest",
        "telemetryhub.blob_storage",
        "telemetryhub.operational_logging",
        "harness",
        "pending",
    }
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            assert all(alias.name in permitted for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert node.module in permitted


def test_arch02_contract_dependency_direction() -> None:
    subprocess.run(
        [
            sys.executable,
            "-c",
            """
import importlib.abc
import sys

class ForbiddenInfrastructure(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname.startswith(("telemetryhub.infrastructure", "telemetryhub.postgres_adapter", "psycopg")):
            raise AssertionError(f"Application contract depends on infrastructure: {fullname}")

sys.meta_path.insert(0, ForbiddenInfrastructure())
from telemetryhub.blob_storage import BlobStorageService, BlobMetadata
assert not any(name.startswith("telemetryhub.infrastructure") for name in sys.modules)
""",
        ],
        check=True,
        timeout=20,
    )


def test_arch03_import_safety() -> None:
    tests_root = Path(__file__).resolve().parents[1]
    subprocess.run(
        [
            sys.executable,
            "-c",
            """
import builtins
import importlib.abc
import io
import logging
import os
import pathlib
import socket
import subprocess
import sys
import pytest

sys.path.insert(0, sys.argv[1])
sys.dont_write_bytecode = True
root = logging.getLogger()
before = (list(root.handlers), root.level, dict(logging.Logger.manager.loggerDict))

def forbidden(*args, **kwargs):
    raise AssertionError("Unexpected resource acquisition or global logging configuration during import")

builtins.open = io.open = os.open = pathlib.Path.open = forbidden
os.mkdir = os.makedirs = os.unlink = os.remove = os.rename = forbidden
socket.socket = socket.create_connection = socket.getaddrinfo = forbidden
subprocess.Popen = forbidden
logging.basicConfig = forbidden

class ForbiddenBackendDependency(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname.startswith(("telemetryhub.infrastructure.operational_logging",
                                "telemetryhub.infrastructure.postgres",
                                "telemetryhub.postgres_adapter")):
            raise AssertionError(f"Blob storage depends on unrelated concrete infrastructure: {fullname}")

sys.meta_path.insert(0, ForbiddenBackendDependency())
import telemetryhub.blob_storage
import telemetryhub.infrastructure.blob_storage
# The composition module imports the contributor's concrete implementation at
# module scope when supplied, without invoking the factory or constructing it.
import blob_storage.backend
assert before == (list(root.handlers), root.level, dict(logging.Logger.manager.loggerDict))
""",
            str(tests_root),
        ],
        check=True,
        timeout=20,
    )


@pending_backend
def test_arch04_instance_namespace_isolation(backend_factory: BackendFactory) -> None:
    with backend_factory(RecordingLogger()) as first, backend_factory(RecordingLogger()) as second:
        a = store(first, "same-key", b"first namespace")
        b = store(second, "same-key", b"second namespace")
        assert a.blob_id != b.blob_id
        assert read(first, a.blob_id) == b"first namespace"
        assert read(second, b.blob_id) == b"second namespace"
        assert first.inspect(a.blob_id) == a
        assert second.inspect(b.blob_id) == b
        for service, foreign in [(first, b.blob_id), (second, a.blob_id)]:
            with pytest.raises(BlobNotFoundError):
                service.inspect(foreign)
            with io.BytesIO() as destination, pytest.raises(BlobNotFoundError):
                service.retrieve(foreign, destination)
        assert store(first, "same-key", b"first namespace") == a
        assert store(second, "same-key", b"second namespace") == b


@pending_backend
def test_arch05_injected_loggers(
    backend_factory: BackendFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    def forbidden(*args: object, **kwargs: object) -> None:
        pytest.fail("Storage must use the injected application-facing logger")

    monkeypatch.setattr(StructuredLogger, "__init__", forbidden)
    monkeypatch.setattr(logging, "basicConfig", forbidden)
    monkeypatch.setattr(logging.config, "dictConfig", forbidden)
    monkeypatch.setattr(logging.config, "fileConfig", forbidden)
    root = logging.getLogger()
    original_configuration = (list(root.handlers), root.level)
    first_logger, second_logger = RecordingLogger(), RecordingLogger()
    with backend_factory(first_logger) as first, backend_factory(second_logger) as second:
        a = store(first, "empty-first", b"")
        assert_empty_warning(first_logger, a.blob_id)
        assert not any(event.event == "blob_storage.empty_object" for event in second_logger.events)
        b = store(second, "empty-second", b"")
        assert_empty_warning(second_logger, b.blob_id)
        assert_empty_warning(first_logger, a.blob_id)
    assert (list(root.handlers), root.level) == original_configuration
