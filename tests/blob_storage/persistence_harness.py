"""Backend-neutral Group B lifecycle adaptation and independent recovery oracle."""

import base64
import hashlib
import io
import random
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from uuid import UUID

from telemetryhub.blob_storage import BlobConflictError, BlobMetadata, BlobStorageService

from .persistence_contract import StorageBinding, StorageTarget
from .test_group_a import NonSeekableInput, synthetic_bmp, synthetic_png


@dataclass(frozen=True)
class Upload:
    key: str
    data: bytes
    max_chunk: int | None = None


@dataclass(frozen=True)
class Acknowledged:
    upload: Upload
    receipt: BlobMetadata


def representative_uploads() -> list[Upload]:
    """Deterministic original data, held by the verifier independently of storage."""
    return [
        Upload("empty", b""),
        Upload("single", b"\x00"),
        Upload("binary", bytes(range(256)) * 3),
        Upload("png", synthetic_png()),
        Upload("bmp", synthetic_bmp()),
        Upload("compressible", b"xyz" * 32_768),
        Upload("random-602", random.Random(602).randbytes(65_537), max_chunk=1021),
        Upload("same-bytes-other-key", bytes(range(256)) * 3),
    ]


def check_metadata(metadata: BlobMetadata, upload: Upload) -> None:
    assert isinstance(metadata, BlobMetadata)
    assert isinstance(metadata.blob_id, UUID)
    assert type(metadata.size_bytes) is int
    assert metadata.size_bytes == len(upload.data)
    assert metadata.sha256 == hashlib.sha256(upload.data).hexdigest()


def submit(service: BlobStorageService, upload: Upload) -> Acknowledged:
    if upload.max_chunk is None:
        with io.BytesIO(upload.data) as source:
            receipt = service.store(source, idempotency_key=upload.key)
            assert source.read() == b""
    else:
        source = NonSeekableInput(upload.data, max_chunk=upload.max_chunk)
        receipt = service.store(source, idempotency_key=upload.key)
        assert sum(size > 0 for size in source.read_sizes) > 1
        assert source.read_sizes[-1] == 0
    check_metadata(receipt, upload)
    return Acknowledged(upload, receipt)


def collect_acknowledged(
    service: BlobStorageService, uploads: Sequence[Upload]
) -> list[Acknowledged]:
    acknowledged = [submit(service, upload) for upload in uploads]
    check_distinct(acknowledged)
    return acknowledged


def check_distinct(acknowledged: Sequence[Acknowledged]) -> None:
    assert len({item.upload.key for item in acknowledged}) == len(acknowledged)
    assert len({item.receipt.blob_id for item in acknowledged}) == len(acknowledged)


def verify_content(service: BlobStorageService, item: Acknowledged) -> None:
    with io.BytesIO() as destination:
        service.retrieve(item.receipt.blob_id, destination)
        assert destination.getvalue() == item.upload.data
        assert not destination.closed


def verify_metadata(service: BlobStorageService, item: Acknowledged) -> None:
    inspected = service.inspect(item.receipt.blob_id)
    check_metadata(inspected, item.upload)
    assert inspected == item.receipt


def verify_replay(service: BlobStorageService, item: Acknowledged) -> None:
    replay = submit(service, item.upload)
    assert replay.receipt == item.receipt
    verify_content(service, item)
    verify_metadata(service, item)


def verify_conflict(service: BlobStorageService, item: Acknowledged) -> None:
    # Append one byte, including for an empty original, guaranteeing conflict.
    with io.BytesIO(item.upload.data + b"\xff") as source:
        try:
            service.store(source, idempotency_key=item.upload.key)
        except BlobConflictError:
            assert not source.closed
        else:
            raise AssertionError(f"Conflicting request accepted: {item.upload.key}")
    verify_content(service, item)
    verify_metadata(service, item)


def verify_recovered(service: BlobStorageService, acknowledged: Sequence[Acknowledged]) -> None:
    check_distinct(acknowledged)
    for item in acknowledged:
        verify_content(service, item)
        verify_metadata(service, item)
        verify_replay(service, item)
        verify_conflict(service, item)


def encode_binding(binding: StorageBinding) -> dict[str, str]:
    return {
        "resource": binding.target.resource,
        "namespace": binding.target.namespace,
        "expected_identity": binding.expected_identity,
        "expected_namespace": binding.expected_namespace,
    }


def decode_binding(value: Mapping[str, str]) -> StorageBinding:
    assert all(
        isinstance(value[field], str) and value[field]
        for field in ("resource", "namespace", "expected_identity", "expected_namespace")
    )
    return StorageBinding(
        StorageTarget(value["resource"], value["namespace"]),
        value["expected_identity"],
        value["expected_namespace"],
    )


def encode_upload(upload: Upload) -> dict[str, str | int | None]:
    return {
        "key": upload.key,
        "data": base64.b64encode(upload.data).decode("ascii"),
        "max_chunk": upload.max_chunk,
    }


def decode_upload(value: Mapping[str, str | int | None]) -> Upload:
    key, data, max_chunk = value["key"], value["data"], value["max_chunk"]
    assert isinstance(key, str) and isinstance(data, str)
    assert max_chunk is None or (type(max_chunk) is int and max_chunk > 0)
    return Upload(key, base64.b64decode(data, validate=True), max_chunk)


def encode_receipt(receipt: BlobMetadata) -> dict[str, str | int]:
    assert isinstance(receipt, BlobMetadata)
    assert isinstance(receipt.blob_id, UUID)
    assert type(receipt.size_bytes) is int
    assert isinstance(receipt.sha256, str)
    return {
        "blob_id": str(receipt.blob_id),
        "size_bytes": receipt.size_bytes,
        "sha256": receipt.sha256,
    }


def decode_receipt(value: Mapping[str, str | int]) -> BlobMetadata:
    blob_id, size, sha256 = value["blob_id"], value["size_bytes"], value["sha256"]
    assert isinstance(blob_id, str) and type(size) is int and isinstance(sha256, str)
    return BlobMetadata(UUID(blob_id), size, sha256)
