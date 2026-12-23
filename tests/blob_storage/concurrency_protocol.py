"""Non-secret test wire protocol and provisional watchdog configuration."""

import base64
from typing import Any
from uuid import UUID

from test_support.watchdogs import Watchdogs as Watchdogs

from .concurrency_model import Operation, Outcome
from .persistence_harness import decode_receipt, encode_receipt


def encode_operation(op: Operation) -> dict[str, Any]:
    return {
        "identity": op.identity,
        "caller": op.caller,
        "namespace": op.namespace,
        "kind": op.kind,
        "key": op.key,
        "data": None if op.data is None else base64.b64encode(op.data).decode("ascii"),
        "blob_id": None if op.blob_id is None else str(op.blob_id),
        "probe": op.probe,
    }


def decode_operation(value: dict[str, Any]) -> Operation:
    assert value["kind"] in ("store", "retrieve", "inspect")
    return Operation(
        value["identity"],
        value["caller"],
        value["namespace"],
        value["kind"],
        value["key"],
        None if value["data"] is None else base64.b64decode(value["data"], validate=True),
        None if value["blob_id"] is None else UUID(value["blob_id"]),
        value["probe"],
    )


def encode_outcome(outcome: Outcome) -> dict[str, Any]:
    return {
        "receipt": None if outcome.receipt is None else encode_receipt(outcome.receipt),
        "data": None if outcome.data is None else base64.b64encode(outcome.data).decode("ascii"),
        "error": outcome.error,
    }


def decode_outcome(value: dict[str, Any]) -> Outcome:
    assert value["error"] in (None, "conflict", "missing")
    return Outcome(
        None if value["receipt"] is None else decode_receipt(value["receipt"]),
        None if value["data"] is None else base64.b64decode(value["data"], validate=True),
        value["error"],
    )
