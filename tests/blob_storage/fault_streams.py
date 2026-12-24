"""Deterministic borrowed streams that exercise genuine public operations."""

import time
from pathlib import Path

from test_support.scope import atomic_json


class StreamFailure(OSError):
    """Synthetic failure with a secret canary for diagnostic assertions."""


CANARY = "synthetic-secret-group-d-9b87"


class FailingInput:
    """Only the approved read capability; no alternate seek/readinto path."""

    def __init__(self, content: bytes, position: int) -> None:
        assert 0 <= position < len(content)
        self.content = content
        self.position = position
        self.offset = 0
        self.failed = False
        self.closed = False

    def read(self, size: int = -1, /) -> bytes:
        assert not self.closed
        if size == 0:
            return b""
        remaining = self.position - self.offset
        if remaining == 0:
            self.failed = True
            raise StreamFailure(f"synthetic input failure password={CANARY}")
        count = min(size, remaining) if size >= 0 else remaining
        result = self.content[self.offset : self.offset + count]
        self.offset += count
        return result

    def close(self) -> None:
        self.closed = True


class FailingOutput:
    """Borrowed write-only destination that accepts a prefix then fails."""

    def __init__(self, position: int) -> None:
        self.position = position
        self.data = bytearray()
        self.failed = False
        self.closed = False

    def write(self, data: bytes, /) -> int:
        assert not self.closed
        if not data:
            return 0
        remaining = self.position - len(self.data)
        if remaining == 0:
            self.failed = True
            raise StreamFailure(f"synthetic output failure token={CANARY}")
        prefix = data[:remaining]
        self.data.extend(prefix)
        return len(prefix)

    def getvalue(self) -> bytes:
        return bytes(self.data)

    def close(self) -> None:
        self.closed = True


class GatedInput:
    """Non-seekable source with observable incomplete or EOF boundary.

    Before EOF, writes a marker immediately before returning empty bytes.
    In incomplete mode, blocks before returning any remaining content until
    explicitly released. The controller may terminate the process at either
    boundary. The marker does not assert that storage committed.
    """

    def __init__(self, data: bytes, directory: Path, mode: str, timeout: float) -> None:
        assert data and mode in ("incomplete", "eof")
        self.data = data
        self.offset = 0
        self.directory = directory
        self.mode = mode
        self.timeout = timeout
        self.marked = False

    def read(self, size: int = -1, /) -> bytes:
        limit = max(1, min(size, 1024)) if size >= 0 else 1024
        if size == 0:
            return b""
        if self.mode == "incomplete" and self.offset >= 1 and not self.marked:
            atomic_json(self.directory / "boundary.json", {"consumed": self.offset, "eof": False})
            self.marked = True
            deadline = time.monotonic() + self.timeout
            while not (self.directory / "continue").exists():
                if time.monotonic() >= deadline:
                    raise TimeoutError("Gated input release deadline")
                time.sleep(0.01)
        if self.offset == len(self.data):
            if not self.marked:
                atomic_json(
                    self.directory / "boundary.json", {"consumed": self.offset, "eof": True}
                )
                self.marked = True
            return b""
        chunk = self.data[self.offset : self.offset + limit]
        if self.mode == "incomplete" and self.offset == 0:
            chunk = chunk[:1]
        self.offset += len(chunk)
        return chunk
