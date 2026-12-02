"""Compose the application and own its infrastructure resources."""

from collections.abc import Iterator
from contextlib import ExitStack, contextmanager

from telemetryhub.application import Application
from telemetryhub.config import AppConfig
from telemetryhub.environment import Environment
from telemetryhub.secrets import AppSecrets


class ServiceUnavailableError(RuntimeError):
    """Required service implementations are unavailable."""


@contextmanager
def bootstrap(
    *, environment: Environment, config: AppConfig, secrets: AppSecrets
) -> Iterator[Application]:
    """Yield an application built from validated inputs and release its resources."""
    with ExitStack() as resources:
        yield _compose(resources, environment=environment, config=config, secrets=secrets)


def _compose(
    resources: ExitStack, *, environment: Environment, config: AppConfig, secrets: AppSecrets
) -> Application:
    # TODO(application composition): Construct and register approved resources as
    # they are acquired, then inject services into the API boundary. Integrate
    # architect-approved audit dependencies with explicit shutdown ownership.
    # See docs/architecture.md for ownership and acceptance criteria.
    raise ServiceUnavailableError("The API and application services are not implemented.")
