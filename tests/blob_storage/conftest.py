"""Isolate each acceptance-test backend and inject diagnostics explicitly."""

from collections.abc import Iterator
from contextlib import AbstractContextManager
from pathlib import Path
from uuid import uuid4

import pytest

from telemetryhub.blob_storage import BlobStorageService
from telemetryhub.operational_logging import OperationalLogger

from .backend import create_backend, create_persistence_adapter
from .harness import BackendFactory, RecordingLogger
from .persistence_contract import PersistenceAdapter, ResourceFactory


@pytest.fixture
def backend_factory(tmp_path: Path) -> BackendFactory:
    def create(logger: OperationalLogger) -> AbstractContextManager[BlobStorageService]:
        # Separate factory calls must be able to coexist without sharing state.
        work_dir = tmp_path / uuid4().hex
        work_dir.mkdir()
        return create_backend(work_dir, logger)

    return create


@pytest.fixture
def recording_logger() -> RecordingLogger:
    return RecordingLogger()


@pytest.fixture
def storage(
    backend_factory: BackendFactory, recording_logger: RecordingLogger
) -> Iterator[BlobStorageService]:
    with backend_factory(recording_logger) as service:
        yield service


@pytest.fixture
def persistence_adapter() -> PersistenceAdapter:
    return create_persistence_adapter()


@pytest.fixture
def resource_factory(tmp_path: Path, persistence_adapter: PersistenceAdapter) -> ResourceFactory:
    def create() -> AbstractContextManager[str]:
        work_dir = tmp_path / uuid4().hex
        work_dir.mkdir()
        return persistence_adapter.resource(work_dir)

    return create
