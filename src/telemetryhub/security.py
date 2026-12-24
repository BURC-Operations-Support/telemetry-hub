"""Application-facing security dependencies, independent of mechanisms and storage."""

from dataclasses import dataclass, field
from enum import StrEnum
from typing import NewType, Protocol

NamespaceId = NewType("NamespaceId", str)


@dataclass(frozen=True)
class CredentialEvidence[T]:
    """Opaque evidence supplied to the trusted authentication boundary.

    The concrete authenticator and transport adapter agree on T. No credential
    format is selected here. Representations exclude the contained value.
    """

    value: T = field(repr=False)


@dataclass(frozen=True)
class Principal:
    """Authoritative identity established by successful authentication.

    The identifier is independent of credentials and their rotation. Constructing
    this value does not authenticate anyone; protected callers cannot supply it
    in place of evidence.
    """

    identifier: str

    def __post_init__(self) -> None:
        if (
            type(self.identifier) is not str
            or not self.identifier.strip()
            or "\x00" in self.identifier
        ):
            raise ValueError(
                "Principal identifier must be a non-empty string without NUL characters."
            )


class Action(StrEnum):
    READ = "read"
    WRITE = "write"


class SecurityError(Exception):
    """Application security evaluation failed."""


class AuthenticationError(SecurityError):
    """Authentication evidence is absent, invalid or rejected."""


class AuthorizationDeniedError(SecurityError):
    """The authenticated principal lacks the required permission."""


class SecurityUnavailableError(SecurityError):
    """Security evaluation or required dependency configuration is invalid or unavailable."""


class AuthenticationService[T](Protocol):
    """Authenticate evidence and return an authoritative principal.

    Raise AuthenticationError for rejected evidence and
    SecurityUnavailableError if evaluation cannot be performed.
    """

    def authenticate(self, credentials: CredentialEvidence[T]) -> Principal: ...


class AuthorizationService(Protocol):
    """Evaluate centralized policy against the principal, namespace and action.

    Return None only when permission is granted. Raise
    AuthorizationDeniedError for denial or SecurityUnavailableError if
    evaluation cannot be performed.
    """

    def require_permission(
        self, principal: Principal, namespace: NamespaceId, action: Action
    ) -> None: ...
