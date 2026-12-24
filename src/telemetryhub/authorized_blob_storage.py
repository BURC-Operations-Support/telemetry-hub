"""Namespace-bound authorization enforcement for the internal blob storage port."""

from typing import Never
from uuid import UUID

from telemetryhub.blob_storage import BinaryInput, BinaryOutput, BlobMetadata, BlobStorageService
from telemetryhub.operational_logging import OperationalLogger, Reliability, Severity
from telemetryhub.security import (
    Action,
    AuthenticationError,
    AuthenticationService,
    AuthorizationDeniedError,
    AuthorizationService,
    CredentialEvidence,
    NamespaceId,
    Principal,
    SecurityError,
    SecurityUnavailableError,
)


class AuthorizedBlobStorage[T]:
    """Authenticate and require permission before delegating to the bound storage.

    The trusted composition root pairs the authoritative namespace with the
    corresponding raw storage dependency. Callers supply evidence, never a
    preconstructed principal or a namespace selector. All dependencies are
    borrowed and remain owned by the composition root.
    """

    def __init__(
        self,
        *,
        namespace: NamespaceId,
        storage: BlobStorageService,
        authentication: AuthenticationService[T],
        authorization: AuthorizationService,
        logger: OperationalLogger,
    ) -> None:
        if type(namespace) is not str or not namespace.strip() or "\x00" in namespace:
            raise SecurityUnavailableError("Invalid configured storage namespace.")

        # Validate the required structural capabilities without invoking any
        # dependency or acquiring resources. A callable can still fail at use.
        try:
            valid = all(
                callable(getattr(dependency, method, None))
                for dependency, method in (
                    (authentication, "authenticate"),
                    (authorization, "require_permission"),
                    (storage, "store"),
                    (storage, "retrieve"),
                    (storage, "inspect"),
                    (logger, "submit"),
                )
            )
        except Exception:
            valid = False
        if not valid:
            raise SecurityUnavailableError("Required application dependencies are unavailable.")

        self._namespace = namespace
        self._storage = storage
        self._authentication = authentication
        self._authorization = authorization
        self._logger = logger

    def _reject(self, action: Action, error: SecurityError) -> Never:
        """Report only boundary-owned safe diagnostic text and preserve denial."""
        if isinstance(error, AuthenticationError):
            category, severity = "authentication_failed", Severity.WARNING
        elif isinstance(error, AuthorizationDeniedError):
            category, severity = "authorization_denied", Severity.WARNING
        else:
            category, severity = "dependency_failed", Severity.ERROR
        try:
            self._logger.submit(
                severity,
                reliability=Reliability.ROUTINE,
                event=f"security.{category}",
                component="authorized_blob_storage",
                message=str(error),
                context={
                    "namespace": self._namespace,
                    "action": action.value,
                    "failure_category": category,
                },
            )
        except Exception:
            # Operational diagnostics are best effort. A broken logger cannot
            # replace the security failure or convert it into permission.
            pass
        raise error

    def _require_permission(self, credentials: CredentialEvidence[T], action: Action) -> None:
        # A caller-created Principal is not evidence of authentication. Only
        # the injected authentication boundary can establish this operation's
        # identity. Missing evidence is denied before policy evaluation.
        if (
            type(credentials) is not CredentialEvidence
            or getattr(credentials, "value", None) is None
        ):
            self._reject(action, AuthenticationError("Authentication failed."))

        principal = None
        failure: SecurityError | None = None
        try:
            principal = self._authentication.authenticate(credentials)
        except AuthenticationError:
            failure = AuthenticationError("Authentication failed.")
        except Exception:
            failure = SecurityUnavailableError("Authentication evaluation unavailable.")
        if failure is not None:
            self._reject(action, failure)

        # Validate the dependency's result at runtime; annotations alone do
        # not constrain a misconfigured or unfinished implementation.
        identifier = (
            getattr(principal, "identifier", None) if type(principal) is Principal else None
        )
        if (
            type(principal) is not Principal
            or type(identifier) is not str
            or not identifier.strip()
            or "\x00" in identifier
        ):
            self._reject(action, SecurityUnavailableError("Invalid authentication result."))

        try:
            decision = self._authorization.require_permission(principal, self._namespace, action)
        except AuthorizationDeniedError:
            failure = AuthorizationDeniedError("Permission denied.")
        except Exception:
            failure = SecurityUnavailableError("Authorization evaluation unavailable.")
        else:
            # Only normal return of None grants permission. Boolean and other
            # unexpected results must fail closed, regardless of truthiness.
            if decision is not None:
                failure = SecurityUnavailableError("Invalid authorization result.")
        if failure is not None:
            self._reject(action, failure)

    def store(
        self, credentials: CredentialEvidence[T], source: BinaryInput, *, idempotency_key: str
    ) -> BlobMetadata:
        """Require write permission, then preserve the underlying receipt."""
        self._require_permission(credentials, Action.WRITE)
        return self._storage.store(source, idempotency_key=idempotency_key)

    def retrieve(
        self, credentials: CredentialEvidence[T], blob_id: UUID, destination: BinaryOutput
    ) -> None:
        """Require read permission before looking up the object or writing output."""
        self._require_permission(credentials, Action.READ)
        self._storage.retrieve(blob_id, destination)

    def inspect(self, credentials: CredentialEvidence[T], blob_id: UUID) -> BlobMetadata:
        """Require read permission before revealing any object metadata."""
        self._require_permission(credentials, Action.READ)
        return self._storage.inspect(blob_id)
