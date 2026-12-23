"""Lifecycle observations and explicit subordinate scenario outcome protocol.

Only the supervisor-created anchor installs this environment marker. Inner
controllers use it to avoid creating detached groups; they never signal a group
based on the marker.
"""

import json
import os
import time
import traceback
from collections.abc import Callable
from pathlib import Path
from typing import Any
from uuid import uuid4

SCOPE_DIRECTORY = "TELEMETRY_TEST_SCOPE_DIRECTORY"
SCOPE_GROUP = "TELEMETRY_TEST_SCOPE_GROUP"


def within_scope() -> bool:
    group = os.environ.get(SCOPE_GROUP)
    return group is not None and int(group) == os.getpgrp() == os.getsid(0)


def atomic_json(path: Path, value: object) -> None:
    temporary = path.with_suffix(f".{os.getpid()}.tmp")
    temporary.write_text(json.dumps(value, indent=2), encoding="utf-8")
    temporary.replace(path)


def scope_directory() -> Path | None:
    value = os.environ.get(SCOPE_DIRECTORY)
    return Path(value) if value and within_scope() else None


def set_stage(stage: str, **details: Any) -> None:
    directory = scope_directory()
    if directory is not None:
        atomic_json(
            directory / "stage.json",
            {"stage": stage, "pid": os.getpid(), "time": time.monotonic(), "details": details},
        )


def remember_failure(exc: BaseException) -> None:
    """Preserve a failure before potentially blocking cleanup begins."""
    directory = scope_directory()
    if directory is not None:
        path = directory / "original-failure.json"
        if not path.exists():
            stage_path = directory / "stage.json"
            stage = json.loads(stage_path.read_text()) if stage_path.exists() else {}
            atomic_json(
                path,
                {
                    "stage": stage,
                    "exception": type(exc).__name__,
                    "message": str(exc),
                    "traceback": traceback.format_exc(),
                },
            )


def run_scenario(action: Callable[[], None], *, pending: tuple[type[Exception], ...] = ()) -> None:
    """Write an explicit result only after the callable's complete lifecycle exits.

    Integration code declares exact pending exception types. The wire never
    selects arbitrary exception classes or dynamically imports a scenario.
    """
    directory = scope_directory()
    if directory is None:
        raise RuntimeError("Scenario must execute inside an owned scope")
    set_stage("scenario")
    try:
        action()
    except pending as exc:
        result = {
            "outcome": "pending",
            "message": str(exc),
            "exception": type(exc).__name__,
            "traceback": traceback.format_exc(),
        }
    except AssertionError as exc:
        result = {
            "outcome": "assertion_failure",
            "message": str(exc),
            "exception": type(exc).__name__,
            "traceback": traceback.format_exc(),
        }
    except Exception as exc:
        result = {
            "outcome": "unexpected_failure",
            "message": str(exc),
            "exception": type(exc).__name__,
            "traceback": traceback.format_exc(),
        }
    else:
        result = {"outcome": "success", "message": ""}
    atomic_json(directory / "scenario-result.json", result)


def record_external_resource(*, kind: str, identity: str, remediation: str) -> None:
    """Record non-secret ownership evidence before acquiring a disposable external resource.

    The contributor owns bounded creation and disposal. The supervisor never
    interprets this record as authority to terminate an external service.
    """
    directory = scope_directory()
    if directory is None:
        raise RuntimeError("External resource record requires a supervised scope")
    records = directory / "external-resources"
    records.mkdir(exist_ok=True)
    atomic_json(
        records / f"{uuid4().hex}.json",
        {
            "kind": kind,
            "identity": identity,
            "remediation": remediation,
        },
    )
