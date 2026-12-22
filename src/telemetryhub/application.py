from typing import Protocol

from telemetryhub.operational_logging import OperationalLogger, Severity


class ServiceBoundary(Protocol):
    """Drive the external service until shutdown, or raise if it fails.

    The boundary owns the activity it starts and must stop that activity
    before returning or raising. Its implementation can drive an async server.
    """

    def run(self) -> None: ...


class Application:
    """Orchestrate the service lifecycle using dependencies owned by bootstrap."""

    def __init__(
        self, *, boundary: ServiceBoundary, logger: OperationalLogger | None = None
    ) -> None:
        self._boundary = boundary
        self._logger = logger

    def run(self) -> None:
        """Run the injected boundary for the lifetime of the service."""
        if self._logger is not None:
            self._logger.emit(
                Severity.INFO,
                event="application.run.started",
                component="application",
                message="Service boundary starting.",
            )
        self._boundary.run()
