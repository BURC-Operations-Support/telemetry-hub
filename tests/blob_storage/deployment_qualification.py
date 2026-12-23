"""Record and verify the external oracle for B04, B16 and B17.

This command never initiates an interruption. Operators supply a verified
binding and an oracle destination outside the affected failure domain.
"""

import argparse
import json
import os
from collections.abc import Sequence
from pathlib import Path
from threading import Event
from typing import TextIO

from .backend import create_persistence_adapter
from .harness import RecordingLogger
from .persistence_contract import StorageBinding
from .persistence_harness import (
    Acknowledged,
    Upload,
    check_distinct,
    check_metadata,
    decode_binding,
    decode_receipt,
    decode_upload,
    encode_binding,
    encode_receipt,
    encode_upload,
    representative_uploads,
    submit,
    verify_recovered,
)


def append_record(stream: TextIO, record: object) -> None:
    stream.write(json.dumps(record) + "\n")
    stream.flush()
    os.fsync(stream.fileno())


def read_oracle(
    path: Path, binding: StorageBinding, expected_uploads: Sequence[Upload]
) -> list[Acknowledged]:
    with path.open(encoding="utf-8") as source:
        header = json.loads(source.readline())
        assert header["version"] == 1
        original_binding = decode_binding(header["binding"])
        # A locator can change after replacement. The independently retained
        # storage identity and logical namespace must still be the intended ones.
        assert original_binding.expected_identity == binding.expected_identity
        assert original_binding.expected_namespace == binding.expected_namespace
        assert binding.target.namespace == binding.expected_namespace
        records = [json.loads(line) for line in source]
    assert len(records) == len(expected_uploads), "Incomplete acknowledgement oracle"
    acknowledged = []
    for record, upload in zip(records, expected_uploads, strict=True):
        assert decode_upload(record["upload"]) == upload, "Original data/request oracle differs"
        receipt = decode_receipt(record["receipt"])
        check_metadata(receipt, upload)
        acknowledged.append(Acknowledged(upload, receipt))
    check_distinct(acknowledged)
    return acknowledged


def record(binding: StorageBinding, path: Path, *, hold_open: bool) -> None:
    adapter = create_persistence_adapter()
    uploads = representative_uploads()
    # Exclusive creation prevents accidental replacement of an existing oracle.
    with (
        path.open("x", encoding="utf-8") as oracle,
        adapter.reopen(binding, RecordingLogger()) as service,
    ):
        append_record(oracle, {"version": 1, "binding": encode_binding(binding)})
        acknowledged = []
        for upload in uploads:
            item = submit(service, upload)
            acknowledged.append(item)
            check_distinct(acknowledged)
            append_record(
                oracle,
                {
                    "upload": encode_upload(upload),
                    "receipt": encode_receipt(item.receipt),
                },
            )
        print(
            f"READY: {len(acknowledged)} acknowledged objects recorded in independent oracle",
            flush=True,
        )
        if hold_open:
            # Only the authorized external operator initiates replacement or
            # power interruption. Do not gracefully close the backend first.
            Event().wait()


def verify(binding: StorageBinding, path: Path) -> None:
    acknowledged = read_oracle(path, binding, representative_uploads())
    adapter = create_persistence_adapter()
    with adapter.reopen(binding, RecordingLogger()) as service:
        verify_recovered(service, acknowledged)
    print(f"Verified {len(acknowledged)} acknowledged objects, metadata and request associations")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=["record", "verify"])
    parser.add_argument(
        "--binding",
        type=Path,
        required=True,
        help="Explicit non-secret resource locator, namespace and independently retained identity",
    )
    parser.add_argument(
        "--oracle",
        type=Path,
        required=True,
        help="Independent oracle outside affected failure domain",
    )
    parser.add_argument(
        "--hold-open",
        action="store_true",
        help="Record and wait for external controlled interruption without closing service",
    )
    args = parser.parse_args()
    binding = decode_binding(json.loads(args.binding.read_text(encoding="utf-8")))
    if args.operation == "record":
        record(binding, args.oracle, hold_open=args.hold_open)
    else:
        if args.hold_open:
            parser.error("--hold-open is only valid with record")
        verify(binding, args.oracle)


if __name__ == "__main__":
    main()
