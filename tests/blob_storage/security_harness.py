"""Independent Group E probes; no production security or storage implementation."""

from collections.abc import Mapping
from dataclasses import dataclass
from hashlib import sha256
from typing import cast, override
from uuid import UUID

from telemetryhub.blob_storage import (
    BinaryInput,
    BinaryOutput,
    BlobConflictError,
    BlobMetadata,
    BlobNotFoundError,
)
from telemetryhub.operational_logging import (
    JSONValue,
    Reliability,
    Severity,
    SubmissionOutcome,
    SubmissionReceipt,
)
from telemetryhub.security import (
    Action,
    AuthenticationError,
    AuthorizationDeniedError,
    CredentialEvidence,
    NamespaceId,
    Principal,
)

from .harness import RecordingLogger

DATA = b"\x00synthetic-private-payload\xff"
KEY = "synthetic-request-key"
SECRET = "synthetic-credential-canary-6e73"
PRINCIPAL = Principal("principal-test-1")
OTHER_PRINCIPAL = Principal("principal-test-2")
ALPHA = NamespaceId("experiment-alpha")
BETA = NamespaceId("experiment-beta")


class AuthenticationProbe:
    def __init__(self, order: list[str]) -> None:
        self.order = order
        self.requests: list[CredentialEvidence[str]] = []
        self.result: object = PRINCIPAL
        self.failure: Exception | None = None

    def authenticate(self, credentials: CredentialEvidence[str]) -> Principal:
        self.order.append("authenticate")
        self.requests.append(credentials)
        if self.failure is not None:
            raise self.failure
        if credentials.value != SECRET:
            raise AuthenticationError("Synthetic evidence rejected")
        # Tests deliberately inject malformed dependency responses.
        return cast(Principal, self.result)


class AuthorizationProbe:
    def __init__(self, order: list[str]) -> None:
        self.order = order
        self.requests: list[tuple[Principal, NamespaceId, Action]] = []
        self.permissions: set[tuple[Principal, NamespaceId, Action]] = set()
        self.failure: Exception | None = None
        self.result: object = None

    def require_permission(
        self, principal: Principal, namespace: NamespaceId, action: Action
    ) -> None:
        self.order.append("authorize")
        request = (principal, namespace, action)
        self.requests.append(request)
        if self.failure is not None:
            raise self.failure
        if request not in self.permissions:
            raise AuthorizationDeniedError("Synthetic policy detail")
        return cast(None, self.result)


@dataclass(frozen=True)
class Stored:
    key: str
    data: bytes
    receipt: BlobMetadata


class StorageProbe:
    """Scripted storage responses and call recording, not backend qualification.

    Instances can start with one established synthetic association. The
    predefined receipt represents the authoritative result of the raw port.
    """

    def __init__(self, order: list[str], identity: int = 1, *, committed: bool = True) -> None:
        self.order = order
        self.calls: list[tuple[str, object]] = []
        self.record = Stored(
            KEY, DATA, BlobMetadata(UUID(int=identity), len(DATA), sha256(DATA).hexdigest())
        )
        self.associations = {KEY: self.record.receipt} if committed else {}
        self.inputs: list[BinaryInput] = []
        self.outputs: list[BinaryOutput] = []
        self.failure: Exception | None = None

    def store(self, source: BinaryInput, *, idempotency_key: str) -> BlobMetadata:
        self.order.append("store")
        self.calls.append(("store", idempotency_key))
        self.inputs.append(source)
        if self.failure is not None:
            raise self.failure
        content = source.read()
        if idempotency_key != self.record.key or content != self.record.data:
            raise BlobConflictError("Synthetic conflicting request")
        self.associations[idempotency_key] = self.record.receipt
        return self.record.receipt

    def retrieve(self, blob_id: UUID, destination: BinaryOutput) -> None:
        self.order.append("retrieve")
        self.calls.append(("retrieve", blob_id))
        self.outputs.append(destination)
        if self.failure is not None:
            raise self.failure
        if blob_id != self.record.receipt.blob_id or KEY not in self.associations:
            raise BlobNotFoundError("Synthetic missing object")
        destination.write(self.record.data)

    def inspect(self, blob_id: UUID) -> BlobMetadata:
        self.order.append("inspect")
        self.calls.append(("inspect", blob_id))
        if self.failure is not None:
            raise self.failure
        if blob_id != self.record.receipt.blob_id or KEY not in self.associations:
            raise BlobNotFoundError("Synthetic missing object")
        return self.record.receipt


class DiagnosticProbe(RecordingLogger):
    """Observe every logger argument, including optional exception details."""

    def __init__(self, outcome: SubmissionOutcome) -> None:
        super().__init__(outcome)
        self.optional: list[tuple[str | None, str | None, str | None, bool]] = []

    @override
    def submit(
        self,
        severity: Severity,
        *,
        reliability: Reliability,
        event: str,
        component: str,
        message: str,
        correlation_id: str | None = None,
        context: Mapping[str, JSONValue] | None = None,
        exception: Exception | None = None,
        exception_details: str | None = None,
        request_confirmation: bool = False,
    ) -> SubmissionReceipt:
        self.optional.append(
            (
                correlation_id,
                repr(exception) if exception is not None else None,
                exception_details,
                request_confirmation,
            )
        )
        return super().submit(
            severity,
            reliability=reliability,
            event=event,
            component=component,
            message=message,
            correlation_id=correlation_id,
            context=context,
            exception=exception,
            exception_details=exception_details,
            request_confirmation=request_confirmation,
        )
