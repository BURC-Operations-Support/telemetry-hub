"""Fresh-process writer and verifier for B02 and B03.

Stdout carries only acknowledgement frames. Diagnostics belong on stderr.
"""

import io
import json
import sys
from pathlib import Path

from .backend import create_persistence_adapter
from .harness import RecordingLogger
from .persistence_harness import (
    Acknowledged,
    decode_binding,
    decode_receipt,
    decode_upload,
    encode_receipt,
    verify_recovered,
)
from .test_group_a import NonSeekableInput


def main() -> None:
    operation, plan_path = sys.argv[1:]
    plan = json.loads(Path(plan_path).read_text(encoding="utf-8"))
    binding = decode_binding(plan["binding"])
    adapter = create_persistence_adapter()
    with adapter.reopen(binding, RecordingLogger()) as service:
        if operation == "write":
            for value in plan["uploads"]:
                upload = decode_upload(value)
                if upload.max_chunk is None:
                    with io.BytesIO(upload.data) as source:
                        receipt = service.store(source, idempotency_key=upload.key)
                        print(json.dumps(encode_receipt(receipt)), flush=True)
                else:
                    source = NonSeekableInput(upload.data, max_chunk=upload.max_chunk)
                    receipt = service.store(source, idempotency_key=upload.key)
                    print(json.dumps(encode_receipt(receipt)), flush=True)
            # The final acknowledgement has been sent. Do not close the service
            # until the parent requests graceful completion or kills this process.
            if sys.stdin.buffer.read(1) != b"q":
                raise RuntimeError("Writer lost its parent control channel")
        elif operation == "verify":
            expected = [
                Acknowledged(decode_upload(item["upload"]), decode_receipt(item["receipt"]))
                for item in plan["acknowledged"]
            ]
            verify_recovered(service, expected)
        else:
            raise ValueError("Unknown worker operation")


if __name__ == "__main__":
    main()
