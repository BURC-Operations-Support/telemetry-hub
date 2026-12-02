from typing import Protocol


class ServiceBoundary(Protocol):
    """Drive the external service until shutdown, or raise if it fails.

    The boundary owns the activity it starts and must stop that activity
    before returning or raising. Its implementation can drive an async server.
    """

    def run(self) -> None: ...


class Application:
    """Orchestrate the service lifecycle using dependencies owned by bootstrap."""

    def __init__(self, *, boundary: ServiceBoundary) -> None:
        self._boundary = boundary

    def run(self) -> None:
        """Run the injected boundary for the lifetime of the service."""
        self._boundary.run()
