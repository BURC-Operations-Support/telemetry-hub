"""Architect-owned Group A functional acceptance cases A01–A24."""

import hashlib
import io
import random
import struct
import zlib
from pathlib import Path
from uuid import UUID

import pytest

from telemetryhub.blob_storage import (
    BlobConflictError,
    BlobMetadata,
    BlobNotFoundError,
    BlobStorageService,
)
from telemetryhub.operational_logging import Severity, SubmissionOutcome

from .harness import BackendFactory, RecordingLogger
from .pending import pending_backend

pytestmark = pending_backend

UNKNOWN_ID = UUID("8f5a1d61-8cb3-4d74-9c16-50fe2048c571")


def store(storage: BlobStorageService, key: str, data: bytes) -> BlobMetadata:
    with io.BytesIO(data) as source:
        receipt = storage.store(source, idempotency_key=key)
        assert source.read() == b"", "Successful store must consume the remaining input"
        return receipt


def read(storage: BlobStorageService, blob_id: UUID) -> bytes:
    with io.BytesIO() as destination:
        storage.retrieve(blob_id, destination)
        return destination.getvalue()


def assert_metadata(metadata: BlobMetadata, data: bytes) -> None:
    assert isinstance(metadata, BlobMetadata)
    assert isinstance(metadata.blob_id, UUID)
    assert type(metadata.size_bytes) is int
    assert metadata.size_bytes == len(data)
    assert metadata.sha256 == hashlib.sha256(data).hexdigest()


def assert_empty_warning(logger: RecordingLogger, blob_id: UUID) -> None:
    warnings = [record for record in logger.events if record.event == "blob_storage.empty_object"]
    assert warnings, "Expected empty-object operational warning"
    for warning in warnings:
        assert warning.severity is Severity.WARNING
        assert warning.component == "blob_storage"
        assert warning.message.strip()
        assert warning.context is not None
        assert warning.context.get("blob_id") == str(blob_id)
        assert type(warning.context.get("size_bytes")) is int
        assert warning.context.get("size_bytes") == 0


def test_a01_basic_round_trip(storage: BlobStorageService) -> None:
    data = b"Telemetry Hub synthetic observation"
    prefix, suffix = b"prefix:", b":suffix"
    existing = prefix + b"?" * len(data) + suffix
    with io.BytesIO(b"skip:" + data) as source, io.BytesIO(existing) as destination:
        source.seek(5)
        destination.seek(len(prefix))
        receipt = storage.store(source, idempotency_key="basic")
        assert source.read() == b""
        storage.retrieve(receipt.blob_id, destination)
        assert destination.getvalue() == prefix + data + suffix
        assert destination.tell() == len(prefix) + len(data)
        assert_metadata(receipt, data)


@pytest.mark.parametrize(
    "data",
    [
        b"\x00" * 64,
        bytes(range(256)),
        b"\xff\x00\x80" * 400,
        random.Random(921).randbytes(8193),
        b"\xff\xfe\x00\x81\xc0\xaf\xf5\x80",
    ],
    ids=["nulls", "all-byte-values", "repetitive", "random-seed-921", "non-text"],
)
def test_a02_binary_transparency(storage: BlobStorageService, data: bytes) -> None:
    receipt = store(storage, "binary", data)
    assert read(storage, receipt.blob_id) == data


def png_chunk(kind: bytes, contents: bytes) -> bytes:
    return (
        struct.pack(">I", len(contents))
        + kind
        + contents
        + struct.pack(">I", zlib.crc32(kind + contents))
    )


def synthetic_png() -> bytes:
    # Valid RGB PNG, 2 x 1, unfiltered scanline with red and green pixels.
    return (
        b"\x89PNG\r\n\x1a\n"
        + png_chunk(b"IHDR", struct.pack(">IIBBBBB", 2, 1, 8, 2, 0, 0, 0))
        + png_chunk(b"IDAT", zlib.compress(b"\x00\xff\x00\x00\x00\xff\x00"))
        + png_chunk(b"IEND", b"")
    )


def synthetic_bmp() -> bytes:
    # Valid 24-bit BMP, 2 x 1, BGR pixels and a two-byte row pad.
    pixels = b"\x00\x00\xff\x00\xff\x00\x00\x00"
    return (
        struct.pack("<2sIHHI", b"BM", 54 + len(pixels), 0, 0, 54)
        + struct.pack("<IiiHHIIiiII", 40, 2, 1, 1, 24, 0, len(pixels), 0, 0, 0, 0)
        + pixels
    )


@pytest.mark.parametrize(
    ("filename", "data"),
    [
        ("observation.png", synthetic_png()),
        ("observation.bmp", synthetic_bmp()),
        ("observation.bin", b"\xfa\x00opaque\xff"),
    ],
    ids=["png", "bmp", "arbitrary-binary"],
)
def test_a03_format_independence(
    storage: BlobStorageService, tmp_path: Path, filename: str, data: bytes
) -> None:
    original = tmp_path / filename
    restored = tmp_path / f"restored-{filename}"
    original.write_bytes(data)
    with original.open("rb") as source:
        receipt = storage.store(source, idempotency_key="format")
        assert source.read() == b""
    with restored.open("wb") as destination:
        storage.retrieve(receipt.blob_id, destination)
        assert not destination.closed
    assert restored.read_bytes() == original.read_bytes() == data
    assert_metadata(receipt, data)


@pytest.mark.parametrize("size", [0, 1, 255, 256, 257, 4095, 4096, 4097, 2**20, 10 * 2**20])
def test_a04_size_variation(storage: BlobStorageService, size: int) -> None:
    data = random.Random(405).randbytes(size)
    receipt = store(storage, "size", data)
    assert read(storage, receipt.blob_id) == data
    assert_metadata(receipt, data)


def test_a05_independent_identities(storage: BlobStorageService) -> None:
    payloads = [b"first", b"second", b"third", b"fourth"]
    receipts = [store(storage, f"request-{i}", data) for i, data in enumerate(payloads)]
    assert len({receipt.blob_id for receipt in receipts}) == len(payloads)
    for i in (2, 0, 3, 1):
        assert read(storage, receipts[i].blob_id) == payloads[i]


def test_a06_identical_bytes_distinct_requests(storage: BlobStorageService) -> None:
    data = b"identical content"
    first = store(storage, "request-a", data)
    second = store(storage, "request-b", data)
    assert first.blob_id != second.blob_id
    assert read(storage, first.blob_id) == read(storage, second.blob_id) == data


def test_a07_one_byte_difference(storage: BlobStorageService) -> None:
    left, right = b"\x01\x02\x03", b"\x01\x02\x04"
    first = store(storage, "one-byte-a", left)
    second = store(storage, "one-byte-b", right)
    assert first.blob_id != second.blob_id
    assert read(storage, first.blob_id) == left
    assert read(storage, second.blob_id) == right
    assert_metadata(first, left)
    assert_metadata(second, right)
    assert first.sha256 != second.sha256


def test_a08_missing_retrieval(storage: BlobStorageService) -> None:
    with io.BytesIO() as destination, pytest.raises(BlobNotFoundError):
        storage.retrieve(UNKNOWN_ID, destination)


@pytest.mark.parametrize(
    "data", [b"", b"\x00\xff", bytes(range(256))], ids=["empty", "two-bytes", "all-byte-values"]
)
def test_a09_original_length(storage: BlobStorageService, data: bytes) -> None:
    receipt = store(storage, "length", data)
    assert type(receipt.size_bytes) is int
    assert receipt.size_bytes == len(data)
    inspected = storage.inspect(receipt.blob_id)
    assert type(inspected.size_bytes) is int
    assert inspected.size_bytes == len(data)


@pytest.mark.parametrize(
    "data", [b"", b"abc", bytes(range(256))], ids=["empty", "abc", "all-byte-values"]
)
def test_a10_sha256_oracle(storage: BlobStorageService, data: bytes) -> None:
    expected = hashlib.sha256(data).hexdigest()
    receipt = store(storage, "checksum", data)
    assert receipt.sha256 == expected
    assert storage.inspect(receipt.blob_id).sha256 == expected


def test_a11_receipt_matches_inspection(storage: BlobStorageService) -> None:
    data = b"receipt\x00facts"
    receipt = store(storage, "receipt", data)
    assert_metadata(receipt, data)
    inspected = storage.inspect(receipt.blob_id)
    assert_metadata(inspected, data)
    assert inspected == receipt


def test_a12_missing_inspection(storage: BlobStorageService) -> None:
    with pytest.raises(BlobNotFoundError):
        storage.inspect(UNKNOWN_ID)


def test_a13_nondestructive_reads(storage: BlobStorageService) -> None:
    data = bytes(range(256)) * 8
    receipt = store(storage, "repeat-read", data)
    for _ in range(5):
        assert read(storage, receipt.blob_id) == data
        assert storage.inspect(receipt.blob_id) == receipt


@pytest.mark.parametrize("data", [b"", b"replayed\x00bytes"], ids=["empty", "binary"])
def test_a14_identical_replay(storage: BlobStorageService, data: bytes) -> None:
    original = store(storage, "replay-key", data)
    for _ in range(3):
        replay = store(storage, "replay-key", data)
        assert replay == original
        assert_metadata(replay, data)
        assert storage.inspect(original.blob_id) == original
        assert read(storage, original.blob_id) == data


def test_a15_conflicting_request(storage: BlobStorageService) -> None:
    store(storage, "conflict-key", b"original")
    with io.BytesIO(b"conflict") as source, pytest.raises(BlobConflictError):
        # Separate input instance identifies the same logical request.
        storage.store(source, idempotency_key="conflict-key")


def test_a16_conflict_preserves_original(storage: BlobStorageService) -> None:
    data = b"original\x00content"
    original = store(storage, "immutable", data)
    with io.BytesIO(b"changed\x00content") as source, pytest.raises(BlobConflictError):
        storage.store(source, idempotency_key="immutable")
    assert read(storage, original.blob_id) == data
    assert storage.inspect(original.blob_id) == original
    assert store(storage, "immutable", data) == original


@pytest.mark.parametrize("seed", [20261222, 77123])
def test_a17_stateful_sequences(storage: BlobStorageService, seed: int) -> None:
    rng = random.Random(seed)
    # Maintain expected contents and request associations independently of the
    # backend. Its receipts supply identities, never the expected content facts.
    contents: dict[UUID, bytes] = {}
    requests: dict[str, UUID] = {}
    trace: list[str] = []
    # Every operation class occurs even if the random suffix happens to omit one.
    operations = ["create", "retrieve", "inspect", "replay", "conflict", "unknown"]
    operations += [rng.choice(operations) for _ in range(100)]
    try:
        for index, operation in enumerate(operations):
            if operation == "create":
                key = f"request-{index}"
                data = rng.randbytes(rng.choice([0, 1, 17, 256, 4097]))
                trace.append(
                    f"{index}: create key={key} size={len(data)} sha256={hashlib.sha256(data).hexdigest()}"
                )
                receipt = store(storage, key, data)
                assert_metadata(receipt, data)
                assert receipt.blob_id not in contents
                requests[key] = receipt.blob_id
                contents[receipt.blob_id] = data
                trace.append(f"  returned {receipt.blob_id}")
            elif operation == "unknown":
                missing = UUID(int=rng.getrandbits(128), version=4)
                while missing in contents:
                    missing = UUID(int=rng.getrandbits(128), version=4)
                trace.append(f"{index}: unknown id={missing}")
                with io.BytesIO() as destination, pytest.raises(BlobNotFoundError):
                    storage.retrieve(missing, destination)
                with pytest.raises(BlobNotFoundError):
                    storage.inspect(missing)
            else:
                key = rng.choice(list(requests))
                blob_id = requests[key]
                data = contents[blob_id]
                trace.append(f"{index}: {operation} key={key} id={blob_id}")
                if operation == "retrieve":
                    assert read(storage, blob_id) == data
                elif operation == "inspect":
                    metadata = storage.inspect(blob_id)
                    assert metadata.blob_id == blob_id
                    assert_metadata(metadata, data)
                elif operation == "replay":
                    receipt = store(storage, key, data)
                    assert receipt.blob_id == blob_id
                    assert_metadata(receipt, data)
                elif operation == "conflict":
                    with io.BytesIO(data + b"\x01") as source, pytest.raises(BlobConflictError):
                        storage.store(source, idempotency_key=key)
                    assert read(storage, blob_id) == data
                    metadata = storage.inspect(blob_id)
                    assert metadata.blob_id == blob_id
                    assert_metadata(metadata, data)
        for blob_id, expected in contents.items():
            trace.append(f"final verification id={blob_id}")
            assert read(storage, blob_id) == expected
            metadata = storage.inspect(blob_id)
            assert metadata.blob_id == blob_id
            assert_metadata(metadata, expected)
        for key, blob_id in requests.items():
            trace.append(f"final replay key={key} id={blob_id}")
            receipt = store(storage, key, contents[blob_id])
            assert receipt.blob_id == blob_id
            assert_metadata(receipt, contents[blob_id])
    except (Exception, pytest.fail.Exception) as exc:
        exc.add_note(f"Group A stateful seed={seed}\n" + "\n".join(trace))
        raise


class NonSeekableInput:
    """Minimal blocking stream that can split reads into positive short chunks."""

    def __init__(self, data: bytes, max_chunk: int | None = None) -> None:
        self._data = data
        self._position = 0
        self._max_chunk = max_chunk
        self.read_sizes: list[int] = []

    def read(self, size: int = -1, /) -> bytes:
        available = len(self._data) - self._position
        count = available if size < 0 else min(size, available)
        if self._max_chunk is not None:
            count = min(count, self._max_chunk)
        chunk = self._data[self._position : self._position + count]
        self._position += len(chunk)
        self.read_sizes.append(len(chunk))
        return chunk

    def seekable(self) -> bool:
        return False

    def seek(self, offset: int, whence: int = 0) -> int:
        raise io.UnsupportedOperation("Input cannot seek")

    def tell(self) -> int:
        raise io.UnsupportedOperation("Input has no exposed position")


def test_a18_non_seekable_input(storage: BlobStorageService) -> None:
    data = b"non-seekable\x00content"
    source = NonSeekableInput(b"prefix:" + data)
    assert source.read(7) == b"prefix:"
    receipt = storage.store(source, idempotency_key="nonseekable")
    assert source.read() == b""
    assert read(storage, receipt.blob_id) == data
    assert_metadata(receipt, data)


def test_a19_short_reads(storage: BlobStorageService) -> None:
    data = bytes(range(256)) * 17
    source = NonSeekableInput(data, max_chunk=7)
    receipt = storage.store(source, idempotency_key="short-reads")
    assert sum(size > 0 for size in source.read_sizes) > 1
    assert source.read_sizes[-1] == 0
    assert read(storage, receipt.blob_id) == data
    assert_metadata(receipt, data)


def test_a20_caller_owned_streams_success(storage: BlobStorageService) -> None:
    with io.BytesIO(b"borrowed") as source, io.BytesIO() as destination:
        receipt = storage.store(source, idempotency_key="owned")
        assert not source.closed
        storage.retrieve(receipt.blob_id, destination)
        assert not destination.closed
        assert destination.getvalue() == b"borrowed"


def test_a20_caller_owned_streams_conflict(storage: BlobStorageService) -> None:
    store(storage, "owned-conflict", b"original")
    with io.BytesIO(b"changed") as source:
        with pytest.raises(BlobConflictError):
            storage.store(source, idempotency_key="owned-conflict")
        assert not source.closed


def test_a20_caller_owned_streams_missing(storage: BlobStorageService) -> None:
    with io.BytesIO() as destination:
        with pytest.raises(BlobNotFoundError):
            storage.retrieve(UNKNOWN_ID, destination)
        assert not destination.closed


def test_a21_service_generated_uuids(storage: BlobStorageService) -> None:
    receipts = [store(storage, f"opaque-request-{i}", b"same") for i in range(8)]
    assert all(isinstance(receipt.blob_id, UUID) for receipt in receipts)
    assert len({receipt.blob_id for receipt in receipts}) == len(receipts)


def test_a22_empty_object_warning(
    storage: BlobStorageService, recording_logger: RecordingLogger
) -> None:
    receipt = store(storage, "empty", b"")
    assert_metadata(receipt, b"")
    assert storage.inspect(receipt.blob_id) == receipt
    assert read(storage, receipt.blob_id) == b""
    assert_empty_warning(recording_logger, receipt.blob_id)


def test_a23_failed_logging_does_not_invalidate_storage(backend_factory: BackendFactory) -> None:
    logger = RecordingLogger(SubmissionOutcome.FAILED)
    with backend_factory(logger) as storage:
        receipt = store(storage, "empty-logger-failed", b"")
        assert_metadata(receipt, b"")
        assert storage.inspect(receipt.blob_id) == receipt
        assert read(storage, receipt.blob_id) == b""
        assert_empty_warning(logger, receipt.blob_id)


class ShortWriteDestination:
    """Write-only destination that accepts at most one byte per invocation."""

    def __init__(self) -> None:
        self.contents = bytearray()
        self.accepted_sizes: list[int] = []
        self.closed = False

    def write(self, data: bytes, /) -> int:
        if self.closed:
            raise ValueError("Destination is closed")
        accepted = min(len(data), 1)
        self.contents.extend(data[:accepted])
        self.accepted_sizes.append(accepted)
        return accepted

    def close(self) -> None:
        self.closed = True


def test_a24_short_output_writes(storage: BlobStorageService) -> None:
    data = bytes(range(256))
    receipt = store(storage, "short-output-writes", data)
    destination = ShortWriteDestination()
    storage.retrieve(receipt.blob_id, destination)

    # A backend may already offer small chunks. Require complete ordered delivery
    # through multiple bounded writes without prescribing its chosen chunk size.
    assert bytes(destination.contents) == data
    assert sum(size > 0 for size in destination.accepted_sizes) > 1
    assert sum(destination.accepted_sizes) == len(data)
    assert not destination.closed
