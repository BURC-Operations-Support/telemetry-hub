"""Application-facing blob storage contract.

See docs/work-packages/blob-storage.md for Group A semantics and ownership
and blob-storage-group-b.md for durability and recovery requirements.
See blob-storage-group-c.md for concurrent linearizability and atomic publication.
"""

from dataclasses import dataclass
from typing import Protocol
from uuid import UUID


class BinaryInput(Protocol):
    """Borrowed blocking binary input at the caller's current position.

    Read through EOF, indicated by empty bytes. Positive short reads are
    content. Length, seeking and rewinding need not be available.
    """

    def read(self, size: int = -1, /) -> bytes: ...


class BinaryOutput(Protocol):
    """Borrowed blocking binary output at the caller's current position.

    A write returns the count of bytes accepted from the offered prefix.
    Retrieval must account for short writes. Seeking is not required.
    """

    def write(self, data: bytes, /) -> int: ...


@dataclass(frozen=True)
class BlobMetadata:
    """Immutable receipt and inspection facts about original content.

    The service assigns the logical UUID. Size is the original byte count
    and sha256 is the lowercase hexadecimal SHA-256 digest of those bytes.
    These facts are independent of the physical storage representation.
    """

    blob_id: UUID
    size_bytes: int
    sha256: str


class BlobStorageError(Exception):
    """Blob storage operation failed."""


class BlobNotFoundError(BlobStorageError):
    """The requested logical object is absent from this storage namespace."""


class BlobConflictError(BlobStorageError):
    """An idempotency key is already associated with different content."""


class BlobIntegrityError(BlobStorageError):
    """Known committed content or its authoritative metadata failed integrity checks."""


class BlobUnavailableError(BlobStorageError):
    """Storage is inaccessible or an operational failure prevents completion."""


class BlobStorageService(Protocol):
    """Store immutable opaque binary objects using service-assigned UUIDs.

    Logical identity is independent of placement and content equality.
    Idempotency keys identify logical upload requests within a namespace.
    Individual public operations are linearizable across concurrent callers.
    """

    def store(self, source: BinaryInput, *, idempotency_key: str) -> BlobMetadata:
        """Consume remaining input through EOF and return the authoritative receipt.

        A distinct request key creates a distinct UUID. Identical replay of a
        successful key returns its original receipt. Conflicting content raises
        BlobConflictError and leaves the original object intact. Empty creation
        is valid and emits the specified operational warning. Ordinary logging
        delivery failure preserves successful storage. The input remains
        caller-owned and open, and its position after failure is unspecified.
        Successful return acknowledges durability of the complete content,
        identity, metadata and request association under Group B. Loss of
        an acknowledgement leaves the outcome uncertain; replay the original key
        and bytes to resolve it. Failed input ingestion cannot commit incomplete
        content. Detected integrity failure and backend unavailability raise
        BlobIntegrityError and BlobUnavailableError respectively. Under concurrent
        access, acknowledgement includes complete logical publication so a
        subsequent correctly configured caller observes the committed object.
        """
        ...

    def retrieve(self, blob_id: UUID, destination: BinaryOutput) -> None:
        """Write complete original bytes at the destination's current position.

        Success preserves bytes outside the overwritten region and advances
        the position by the content length when a position is available.
        Account for short writes without seeking or truncating. The caller owns
        flushing and closure. Failure may leave a partial output modification.
        An unknown identity raises BlobNotFoundError. Successful retrieval
        verifies original length and SHA-256; detected corruption raises
        BlobIntegrityError, even after partial destination output. Treat that
        destination as invalid. Backend unavailability raises BlobUnavailableError.
        """
        ...

    def inspect(self, blob_id: UUID) -> BlobMetadata:
        """Return the original storage facts without returning binary contents.

        An unknown identity raises BlobNotFoundError. Detected malformed or
        inconsistent metadata raises BlobIntegrityError; unavailable storage
        raises BlobUnavailableError. Inspection need not hash the payload.
        """
        ...
