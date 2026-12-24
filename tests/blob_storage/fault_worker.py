"""Actual Group D writer; markers distinguish ingestion and generated receipt."""

import json
import sys
import time
from pathlib import Path

from test_support.scope import atomic_json, within_scope
from test_support.watchdogs import Watchdogs

from telemetryhub.blob_storage import BlobUnavailableError

from .backend import create_persistence_adapter
from .fault_streams import GatedInput
from .harness import RecordingLogger
from .persistence_harness import decode_binding, decode_upload, encode_receipt


def main() -> None:
    assert within_scope()
    plan_path = Path(sys.argv[1])
    plan = json.loads(plan_path.read_text())
    directory = plan_path.parent
    mode = plan["mode"]
    assert mode in ("incomplete", "eof")
    upload = decode_upload(plan["upload"])
    binding = decode_binding(plan["binding"])
    watchdogs = Watchdogs.from_environment()
    with create_persistence_adapter().reopen(binding, RecordingLogger()) as service:
        source = GatedInput(upload.data, directory, mode, watchdogs.multiprocess)
        try:
            receipt = service.store(source, idempotency_key=upload.key)
        except BlobUnavailableError:
            atomic_json(directory / "outcome.json", {"unavailable": True})
        else:
            atomic_json(directory / "outcome.json", {"receipt": encode_receipt(receipt)})
        # Retain the client and persistence boundary until the controller
        # interrupts it or explicitly permits a graceful exit.
        deadline = time.monotonic() + watchdogs.multiprocess
        while not (directory / "finish").exists():
            if time.monotonic() >= deadline:
                raise TimeoutError("Writer finish deadline")
            time.sleep(0.01)


if __name__ == "__main__":
    main()
