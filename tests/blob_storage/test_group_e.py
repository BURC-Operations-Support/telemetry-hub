"""Architect-owned acceptance of the real authorized application boundary."""

import ast
import io
import os
import subprocess
import sys
import traceback
from dataclasses import FrozenInstanceError
from pathlib import Path
from typing import Any, cast
from uuid import UUID

import pytest
from test_support.logging_scope import run_logging_case
from test_support.scope import run_scenario

from telemetryhub import bootstrap
from telemetryhub.authorized_blob_storage import AuthorizedBlobStorage
from telemetryhub.blob_storage import (
    BinaryInput,
    BinaryOutput,
    BlobConflictError,
    BlobIntegrityError,
    BlobMetadata,
    BlobNotFoundError,
    BlobUnavailableError,
)
from telemetryhub.config import AppConfig, PostgresConfig
from telemetryhub.environment import Environment
from telemetryhub.infrastructure.diagnostic_admission import VolatileAdmission
from telemetryhub.infrastructure.operational_logging import OperationalDiagnosticLogger
from telemetryhub.operational_logging import (
    Reliability,
    Severity,
    SubmissionOutcome,
    SubmissionReceipt,
)
from telemetryhub.secrets import AppSecrets, PostgresCredentials
from telemetryhub.security import (
    Action,
    AuthenticationError,
    AuthorizationDeniedError,
    CredentialEvidence,
    NamespaceId,
    Principal,
    SecurityUnavailableError,
)

from .harness import RecordingLogger
from .security_harness import (
    ALPHA,
    BETA,
    DATA,
    KEY,
    OTHER_PRINCIPAL,
    PRINCIPAL,
    SECRET,
    AuthenticationProbe,
    AuthorizationProbe,
    DiagnosticProbe,
    StorageProbe,
)

EVIDENCE = CredentialEvidence(SECRET)


class Rig:
    def __init__(self, logger: RecordingLogger | None = None) -> None:
        self.order: list[str] = []
        self.authentication = AuthenticationProbe(self.order)
        self.authorization = AuthorizationProbe(self.order)
        self.storage = StorageProbe(self.order)
        self.logger = logger if logger is not None else RecordingLogger()

    def boundary(
        self, namespace: NamespaceId = ALPHA, storage: StorageProbe | None = None
    ) -> AuthorizedBlobStorage[str]:
        return AuthorizedBlobStorage(
            namespace=namespace,
            storage=storage if storage is not None else self.storage,
            authentication=self.authentication,
            authorization=self.authorization,
            logger=self.logger,
        )

    def allow(self, *actions: Action, namespace: NamespaceId = ALPHA) -> None:
        self.authorization.permissions.update((PRINCIPAL, namespace, action) for action in actions)

    @property
    def identity(self) -> UUID:
        return self.storage.record.receipt.blob_id


def test_e01_authorized_store() -> None:
    rig = Rig()
    rig.storage = StorageProbe(rig.order, committed=False)
    assert rig.storage.associations == {}
    rig.allow(Action.WRITE)
    source = io.BytesIO(b"prefix" + DATA)
    source.seek(6)
    receipt = rig.boundary().store(EVIDENCE, source, idempotency_key=KEY)
    assert receipt is rig.storage.record.receipt
    assert rig.authentication.requests == [EVIDENCE]
    assert rig.authorization.requests == [(PRINCIPAL, ALPHA, Action.WRITE)]
    assert rig.storage.calls == [("store", KEY)]
    assert rig.storage.inputs == [source]
    assert rig.storage.associations == {KEY: receipt}
    assert not source.closed and source.tell() == 6 + len(DATA)


def test_e02_authorized_retrieve_and_inspect() -> None:
    rig = Rig()
    rig.allow(Action.READ)
    boundary = rig.boundary()
    destination = io.BytesIO(b"prefix" + b"_" * len(DATA) + b"suffix")
    destination.seek(6)
    boundary.retrieve(EVIDENCE, rig.identity, destination)
    assert destination.getvalue() == b"prefix" + DATA + b"suffix"
    assert not destination.closed and destination.tell() == 6 + len(DATA)
    assert boundary.inspect(EVIDENCE, rig.identity) is rig.storage.record.receipt
    assert rig.authorization.requests == [(PRINCIPAL, ALPHA, Action.READ)] * 2
    assert rig.storage.calls == [("retrieve", rig.identity), ("inspect", rig.identity)]
    assert rig.storage.outputs == [destination]


@pytest.mark.parametrize(
    "evidence",
    [
        None,
        CredentialEvidence(None),
        CredentialEvidence("bad"),
        PRINCIPAL,
        CredentialEvidence(PRINCIPAL),
    ],
)
def test_e03_authentication_failure(evidence: object) -> None:
    rig = Rig()
    rig.allow(Action.READ, Action.WRITE)
    boundary = rig.boundary()
    source = io.BytesIO(DATA)
    destination = io.BytesIO(b"unchanged")
    for action in (
        lambda: boundary.store(cast(Any, evidence), source, idempotency_key=KEY),
        lambda: boundary.retrieve(cast(Any, evidence), rig.identity, destination),
        lambda: boundary.inspect(cast(Any, evidence), rig.identity),
    ):
        with pytest.raises(AuthenticationError):
            action()
    assert rig.authorization.requests == rig.storage.calls == []
    assert (
        not destination.closed
        and destination.tell() == 0
        and destination.getvalue() == b"unchanged"
    )
    assert not source.closed and source.tell() == 0


def test_e04_write_denied_before_ingestion() -> None:
    rig = Rig()
    rig.allow(Action.READ)
    source = io.BytesIO(b"prefix" + DATA)
    source.seek(6)
    with pytest.raises(AuthorizationDeniedError):
        rig.boundary().store(EVIDENCE, source, idempotency_key=KEY)
    assert rig.authorization.requests == [(PRINCIPAL, ALPHA, Action.WRITE)]
    assert rig.storage.calls == []
    assert not source.closed and source.tell() == 6 and source.getvalue() == b"prefix" + DATA


def test_e05_read_denied_before_storage() -> None:
    rig = Rig()
    rig.allow(Action.WRITE)
    boundary = rig.boundary()
    destination = io.BytesIO(b"unchanged")
    destination.seek(2)
    with pytest.raises(AuthorizationDeniedError):
        boundary.retrieve(EVIDENCE, rig.identity, destination)
    with pytest.raises(AuthorizationDeniedError):
        boundary.inspect(EVIDENCE, rig.identity)
    assert rig.authorization.requests == [(PRINCIPAL, ALPHA, Action.READ)] * 2
    assert rig.storage.calls == []
    assert (
        not destination.closed
        and destination.tell() == 2
        and destination.getvalue() == b"unchanged"
    )


def test_e06_namespace_binding() -> None:
    rig = Rig()
    rig.allow(Action.READ, Action.WRITE)
    alpha = rig.boundary()
    other = StorageProbe(rig.order, identity=2)
    beta = rig.boundary(BETA, other)
    assert (
        alpha.store(EVIDENCE, io.BytesIO(DATA), idempotency_key=KEY) is rig.storage.record.receipt
    )
    assert alpha.inspect(EVIDENCE, rig.identity) is rig.storage.record.receipt
    with pytest.raises(AuthorizationDeniedError):
        beta.store(EVIDENCE, io.BytesIO(DATA), idempotency_key=KEY)
    with pytest.raises(AuthorizationDeniedError):
        beta.inspect(EVIDENCE, other.record.receipt.blob_id)
    with pytest.raises(AuthorizationDeniedError):
        beta.retrieve(EVIDENCE, other.record.receipt.blob_id, io.BytesIO())
    assert other.calls == []
    assert rig.authorization.requests == [
        (PRINCIPAL, ALPHA, Action.WRITE),
        (PRINCIPAL, ALPHA, Action.READ),
        (PRINCIPAL, BETA, Action.WRITE),
        (PRINCIPAL, BETA, Action.READ),
        (PRINCIPAL, BETA, Action.READ),
    ]
    with pytest.raises(TypeError):
        beta.inspect(EVIDENCE, other.record.receipt.blob_id, **{"namespace": ALPHA})
    assert other.calls == []


@pytest.mark.parametrize("existing", [True, False])
def test_e07_blob_identifier_does_not_authorize(existing: bool) -> None:
    rig = Rig()
    identity = rig.identity if existing else UUID(int=999)
    boundary = rig.boundary()
    for op in (
        lambda: boundary.retrieve(EVIDENCE, identity, io.BytesIO()),
        lambda: boundary.inspect(EVIDENCE, identity),
    ):
        with pytest.raises(AuthorizationDeniedError, match="Permission denied"):
            op()
    assert rig.storage.calls == []


def test_e08_idempotency_key_does_not_authorize() -> None:
    rig = Rig()
    boundary = rig.boundary()
    with pytest.raises(AuthorizationDeniedError):
        boundary.store(EVIDENCE, io.BytesIO(DATA), idempotency_key=KEY)
    assert rig.storage.calls == []
    rig.allow(Action.WRITE)
    original = boundary.store(EVIDENCE, io.BytesIO(DATA), idempotency_key=KEY)
    rig.authentication.result = OTHER_PRINCIPAL
    rig.authorization.permissions.add((OTHER_PRINCIPAL, ALPHA, Action.WRITE))
    assert boundary.store(EVIDENCE, io.BytesIO(DATA), idempotency_key=KEY) is original
    assert original is rig.storage.record.receipt
    with pytest.raises(AuthorizationDeniedError):
        boundary.inspect(EVIDENCE, original.blob_id)
    with pytest.raises(AuthorizationDeniedError):
        boundary.retrieve(EVIDENCE, original.blob_id, io.BytesIO())
    assert rig.storage.calls == [("store", KEY), ("store", KEY)]
    assert rig.storage.associations == {KEY: original}


def test_e09_order_and_repeat_permission_checks() -> None:
    rig = Rig()
    rig.allow(Action.READ, Action.WRITE)
    boundary = rig.boundary()
    for _ in range(2):
        boundary.store(EVIDENCE, io.BytesIO(DATA), idempotency_key=KEY)
        boundary.retrieve(EVIDENCE, rig.identity, io.BytesIO())
        boundary.inspect(EVIDENCE, rig.identity)
    assert (
        rig.order
        == [
            "authenticate",
            "authorize",
            "store",
            "authenticate",
            "authorize",
            "retrieve",
            "authenticate",
            "authorize",
            "inspect",
        ]
        * 2
    )
    rig.authorization.permissions.clear()
    for operation in (
        lambda: boundary.store(EVIDENCE, io.BytesIO(DATA), idempotency_key=KEY),
        lambda: boundary.retrieve(EVIDENCE, rig.identity, io.BytesIO()),
        lambda: boundary.inspect(EVIDENCE, rig.identity),
    ):
        with pytest.raises(AuthorizationDeniedError):
            operation()
    assert rig.order[-6:] == ["authenticate", "authorize"] * 3
    assert len(rig.storage.calls) == 6


@pytest.mark.parametrize("dependency", ["authentication", "authorization"])
@pytest.mark.parametrize("failure", [RuntimeError(SECRET), SecurityUnavailableError(SECRET)])
def test_e10_unavailable_dependency(dependency: str, failure: Exception) -> None:
    rig = Rig()
    rig.allow(Action.READ, Action.WRITE)
    getattr(rig, dependency).failure = failure
    with pytest.raises(SecurityUnavailableError) as raised:
        rig.boundary().inspect(EVIDENCE, rig.identity)
    assert SECRET not in str(raised.value) and SECRET not in repr(raised.value)
    assert SECRET not in "".join(traceback.format_exception(raised.value))
    assert raised.value.__cause__ is None and raised.value.__context__ is None
    assert rig.storage.calls == []
    if dependency == "authentication":
        assert rig.authorization.requests == []
    assert rig.logger.events[-1].event == "security.dependency_failed"
    assert SECRET not in repr(rig.logger.events)


@pytest.mark.parametrize("result", [None, False, "unverified", object()])
def test_e10_invalid_authentication_result(result: object) -> None:
    rig = Rig()
    rig.allow(Action.READ)
    rig.authentication.result = result
    with pytest.raises(SecurityUnavailableError):
        rig.boundary().inspect(EVIDENCE, rig.identity)
    assert rig.authorization.requests == rig.storage.calls == []


@pytest.mark.parametrize("result", [False, True, "granted", object()])
def test_e10_invalid_authorization_result(result: object) -> None:
    rig = Rig()
    rig.allow(Action.READ)
    rig.authorization.result = result
    with pytest.raises(SecurityUnavailableError):
        rig.boundary().inspect(EVIDENCE, rig.identity)
    assert rig.storage.calls == []


def test_e11_denials_preserve_state_and_streams() -> None:
    rig = Rig()
    boundary = rig.boundary()
    original = rig.storage.record
    associations = dict(rig.storage.associations)
    source = io.BytesIO(b"unapproved")
    destination = io.BytesIO(b"existing prefix")
    with pytest.raises(AuthorizationDeniedError):
        boundary.store(EVIDENCE, source, idempotency_key=KEY)
    with pytest.raises(AuthorizationDeniedError):
        boundary.retrieve(EVIDENCE, rig.identity, destination)
    with pytest.raises(AuthorizationDeniedError):
        boundary.inspect(EVIDENCE, rig.identity)
    assert rig.storage.record == original and rig.storage.associations == associations
    assert rig.storage.calls == []
    assert source.tell() == destination.tell() == 0
    assert not source.closed and not destination.closed
    assert destination.getvalue() == b"existing prefix"


@pytest.mark.parametrize(
    "outcome",
    [
        SubmissionOutcome.ACCEPTED,
        SubmissionOutcome.REJECTED,
        SubmissionOutcome.FAILED,
    ],
)
def test_e12_safe_diagnostics(outcome: SubmissionOutcome) -> None:
    logger = DiagnosticProbe(outcome)
    rig = Rig(logger)
    boundary = rig.boundary()
    rig.authentication.failure = AuthenticationError(SECRET)
    with pytest.raises(AuthenticationError) as rejected:
        boundary.store(EVIDENCE, io.BytesIO(DATA), idempotency_key=KEY)
    assert SECRET not in str(rejected.value)
    rig.authentication.failure = None
    rig.authorization.failure = AuthorizationDeniedError(SECRET)
    with pytest.raises(AuthorizationDeniedError):
        boundary.retrieve(EVIDENCE, rig.identity, io.BytesIO())
    rig.authorization.failure = SecurityUnavailableError(SECRET)
    with pytest.raises(SecurityUnavailableError):
        boundary.inspect(EVIDENCE, rig.identity)
    assert rig.storage.calls == []
    events = rig.logger.events
    assert [event.event for event in events] == [
        "security.authentication_failed",
        "security.authorization_denied",
        "security.dependency_failed",
    ]
    assert [event.severity for event in events] == [
        Severity.WARNING,
        Severity.WARNING,
        Severity.ERROR,
    ]
    expected = [
        (Action.WRITE, "authentication_failed", "Authentication failed."),
        (Action.READ, "authorization_denied", "Permission denied."),
        (Action.READ, "dependency_failed", "Authorization evaluation unavailable."),
    ]
    for event, (action, category, message) in zip(events, expected, strict=True):
        assert event.component == "authorized_blob_storage" and event.message == message
        assert event.reliability is Reliability.ROUTINE
        assert event.context == {
            "namespace": ALPHA,
            "action": action.value,
            "failure_category": category,
        }
    assert logger.optional == [(None, None, None, False)] * len(expected)
    for canary in (SECRET, KEY, DATA.decode("latin1"), "synthetic-private-payload"):
        assert canary not in repr(events) and canary not in repr(logger.optional)
    rig.authorization.failure = None
    rig.allow(Action.WRITE)
    assert (
        boundary.store(EVIDENCE, io.BytesIO(DATA), idempotency_key=KEY)
        is rig.storage.record.receipt
    )


def test_e12_raising_logger_preserves_denial() -> None:
    class BrokenLogger(RecordingLogger):
        calls = 0

        def submit(self, *args: Any, **kwargs: Any) -> SubmissionReceipt:
            self.calls += 1
            raise RuntimeError(SECRET)

    logger = BrokenLogger()
    rig = Rig(logger)
    with pytest.raises(AuthorizationDeniedError):
        rig.boundary().inspect(EVIDENCE, rig.identity)
    assert rig.storage.calls == [] and logger.calls == 1


def test_e12_group_la_admission_and_full_queue_preserve_denial(tmp_path: Path) -> None:
    run_logging_case(tmp_path, "blob_storage.test_group_e", "full-queue-denial")


def _full_queue_denial_case() -> None:
    rig = Rig()
    admission = VolatileAdmission(capacity=2, important_reserve=1)
    boundary = AuthorizedBlobStorage(
        namespace=ALPHA,
        storage=rig.storage,
        authentication=rig.authentication,
        authorization=rig.authorization,
        logger=OperationalDiagnosticLogger(admission=admission),
    )
    for _ in range(2):
        with pytest.raises(AuthorizationDeniedError, match="Permission denied"):
            boundary.inspect(EVIDENCE, rig.identity)
    assert rig.storage.calls == [] and admission.snapshot().capacity_rejections == 1
    entry = admission.take()
    assert entry is not None and admission.take() is None
    assert entry.record.event == "security.authorization_denied"
    assert entry.record.context == {
        "namespace": ALPHA,
        "action": "read",
        "failure_category": "authorization_denied",
    }
    assert entry.record.exception is entry.record.correlation_id is entry.acknowledgements is None
    assert SECRET not in repr(entry.record)


@pytest.mark.parametrize(
    "error",
    [
        BlobConflictError("conflict"),
        BlobNotFoundError("missing"),
        BlobIntegrityError("corrupt"),
        BlobUnavailableError("unavailable"),
    ],
)
def test_e02_legitimate_storage_failure_unchanged(error: Exception) -> None:
    rig = Rig()
    rig.allow(Action.READ, Action.WRITE)
    rig.storage.failure = error
    boundary = rig.boundary()
    for act in (
        lambda: boundary.store(EVIDENCE, io.BytesIO(DATA), idempotency_key=KEY),
        lambda: boundary.retrieve(EVIDENCE, rig.identity, io.BytesIO()),
        lambda: boundary.inspect(EVIDENCE, rig.identity),
    ):
        with pytest.raises(type(error)) as raised:
            act()
        assert raised.value is error


def test_e13_independent_substitution_and_no_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    class BinaryAuthentication:
        def authenticate(self, credentials: CredentialEvidence[bytes]) -> Principal:
            assert credentials.value in (b"synthetic-old", b"synthetic-new")
            return PRINCIPAL

    class ReadPolicy:
        def require_permission(
            self, principal: Principal, namespace: NamespaceId, action: Action
        ) -> None:
            assert (principal, namespace) == (PRINCIPAL, BETA)
            if action != Action.READ:
                raise AuthorizationDeniedError("Synthetic read-only policy")

    class InspectionOnlyStorage:
        receipt = BlobMetadata(
            UUID(int=200), 0, "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
        )

        def store(self, source: BinaryInput, *, idempotency_key: str) -> BlobMetadata:
            pytest.fail("Denied store reached substitute storage")

        def retrieve(self, blob_id: UUID, destination: BinaryOutput) -> None:
            assert blob_id == self.receipt.blob_id

        def inspect(self, blob_id: UUID) -> BlobMetadata:
            assert blob_id == self.receipt.blob_id
            return self.receipt

    class AlternateLogger:
        def __init__(self) -> None:
            self.events: list[str] = []

        def submit(self, severity: Severity, **kwargs: Any) -> SubmissionReceipt:
            self.events.append(kwargs["event"])
            return SubmissionReceipt(SubmissionOutcome.FAILED)

    class NoEnvironment:
        def __getattr__(self, name: str) -> Any:
            raise AssertionError("Unexpected environment lookup")

        def __getitem__(self, name: str) -> Any:
            raise AssertionError("Unexpected environment lookup")

    storage = InspectionOnlyStorage()
    logger = AlternateLogger()
    with monkeypatch.context() as patch:
        patch.setattr(os, "environ", NoEnvironment())
        patch.setattr(
            os, "getenv", lambda *args, **kwargs: pytest.fail("Unexpected environment lookup")
        )
        boundary = AuthorizedBlobStorage(
            namespace=BETA,
            storage=storage,
            authentication=BinaryAuthentication(),
            authorization=ReadPolicy(),
            logger=logger,
        )
        for evidence in (
            CredentialEvidence(b"synthetic-old"),
            CredentialEvidence(b"synthetic-new"),
        ):
            assert boundary.inspect(evidence, storage.receipt.blob_id) is storage.receipt
        with pytest.raises(AuthorizationDeniedError):
            boundary.store(
                CredentialEvidence(b"synthetic-new"), io.BytesIO(DATA), idempotency_key=KEY
            )
    assert logger.events == ["security.authorization_denied"]
    assert SECRET not in repr(EVIDENCE) and SECRET not in str(EVIDENCE)
    with pytest.raises(FrozenInstanceError):
        setattr(PRINCIPAL, "identifier", "changed")


def test_e13_contract_dependencies_and_import_safety() -> None:
    root = Path(__file__).resolve().parents[2] / "src" / "telemetryhub"
    permitted = {
        "security.py": {"dataclasses", "enum", "typing"},
        "authorized_blob_storage.py": {
            "uuid",
            "typing",
            "telemetryhub.security",
            "telemetryhub.blob_storage",
            "telemetryhub.operational_logging",
        },
        "blob_storage.py": {"dataclasses", "typing", "uuid"},
    }
    for filename, imports in permitted.items():
        for node in ast.walk(ast.parse((root / filename).read_text())):
            if isinstance(node, ast.ImportFrom):
                assert node.module in imports
            elif isinstance(node, ast.Import):
                assert all(alias.name in imports for alias in node.names)
    subprocess.run(
        [
            sys.executable,
            "-c",
            """
import builtins, importlib.abc, io, os, pathlib, socket, subprocess, sys
sys.dont_write_bytecode = True
def forbidden(*args, **kwargs):
    raise AssertionError("Unexpected resource access")
builtins.open = io.open = os.open = pathlib.Path.open = forbidden
os.mkdir = os.makedirs = socket.socket = socket.create_connection = subprocess.Popen = forbidden
class Guard(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname.startswith(("telemetryhub.infrastructure", "psycopg", "telemetryhub.config", "telemetryhub.secrets")):
            raise AssertionError(fullname)
sys.meta_path.insert(0, Guard())
import telemetryhub.security
import telemetryhub.authorized_blob_storage
""",
        ],
        check=True,
        timeout=20,
    )


@pytest.mark.parametrize(
    "dependency", ["authentication", "authorization", "storage", "logger", "namespace"]
)
@pytest.mark.parametrize("invalid", [None, object()])
def test_e14_malformed_composition(dependency: str, invalid: object) -> None:
    rig = Rig()
    kwargs: dict[str, Any] = dict(
        namespace=ALPHA,
        storage=rig.storage,
        authentication=rig.authentication,
        authorization=rig.authorization,
        logger=rig.logger,
    )
    kwargs[dependency] = invalid
    with pytest.raises(SecurityUnavailableError):
        AuthorizedBlobStorage(**kwargs)
    assert rig.order == []


@pytest.mark.parametrize("namespace", ["", "  ", "bad\x00namespace"])
def test_e14_invalid_namespace(namespace: str) -> None:
    rig = Rig()
    with pytest.raises(SecurityUnavailableError):
        rig.boundary(NamespaceId(namespace))
    assert rig.order == []


def test_e14_no_production_fallback() -> None:
    rig = Rig()
    with pytest.raises(TypeError):
        AuthorizedBlobStorage(
            **cast(Any, {"namespace": ALPHA, "storage": rig.storage, "logger": rig.logger})
        )
    rig.authentication.failure = SecurityUnavailableError("unavailable")
    with pytest.raises(SecurityUnavailableError):
        rig.boundary().inspect(EVIDENCE, rig.identity)
    assert rig.storage.calls == []
    with (
        pytest.raises(bootstrap.ServiceUnavailableError),
        bootstrap.bootstrap(
            environment=Environment.PRODUCTION,
            config=AppConfig(PostgresConfig("db.example", "telemetry")),
            secrets=AppSecrets(PostgresCredentials("synthetic-user", "synthetic-password")),
        ),
    ):
        pytest.fail("Unfinished production composition must remain unavailable.")


def test_e14_dependency_lookup_failure_is_redacted() -> None:
    class BrokenAuthentication:
        @property
        def authenticate(self) -> Any:
            raise RuntimeError(SECRET)

    rig = Rig()
    with pytest.raises(SecurityUnavailableError) as raised:
        AuthorizedBlobStorage(
            namespace=ALPHA,
            storage=rig.storage,
            authentication=cast(Any, BrokenAuthentication()),
            authorization=rig.authorization,
            logger=rig.logger,
        )
    assert SECRET not in "".join(traceback.format_exception(raised.value))
    assert rig.order == []


if __name__ == "__main__" and sys.argv[1:] == ["full-queue-denial"]:
    run_scenario(_full_queue_denial_case)
