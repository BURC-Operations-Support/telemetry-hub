from contextlib import ExitStack

import pytest

from telemetryhub import bootstrap
from telemetryhub.application import Application
from telemetryhub.config import AppConfig, PostgresConfig
from telemetryhub.environment import Environment
from telemetryhub.secrets import AppSecrets, PostgresCredentials


class RecordingBoundary:
    def __init__(self, events: list[str], *, failure: BaseException | None = None) -> None:
        self.events = events
        self.failure = failure

    def run(self) -> None:
        self.events.append("run")
        if self.failure is not None:
            raise self.failure


@pytest.fixture
def settings() -> tuple[AppConfig, AppSecrets]:
    return AppConfig(PostgresConfig("db.example", "telemetry")), AppSecrets(
        PostgresCredentials("synthetic-user", "synthetic-password")
    )


@pytest.mark.parametrize(
    "failure",
    [None, RuntimeError("boundary failed"), KeyboardInterrupt()],
    ids=["normal", "runtime-error", "interruption"],
)
def test_bootstrap_delegates_and_closes_resources(
    monkeypatch: pytest.MonkeyPatch,
    settings: tuple[AppConfig, AppSecrets],
    failure: BaseException | None,
) -> None:
    events: list[str] = []
    expected_config, expected_secrets = settings

    def compose(
        resources: ExitStack, *, environment: Environment, config: AppConfig, secrets: AppSecrets
    ) -> Application:
        assert environment is Environment.TEST
        assert config is expected_config
        assert secrets is expected_secrets
        resources.callback(events.append, "close database")
        resources.callback(events.append, "close API")
        return Application(boundary=RecordingBoundary(events, failure=failure))

    monkeypatch.setattr(bootstrap, "_compose", compose)
    context = bootstrap.bootstrap(
        environment=Environment.TEST, config=expected_config, secrets=expected_secrets
    )
    if failure is not None:
        with pytest.raises(type(failure)) as error, context as application:
            application.run()
        assert error.value is failure
    else:
        with context as application:
            application.run()
            assert events == ["run"]
    assert events == ["run", "close API", "close database"]


def test_bootstrap_cleans_up_after_partial_startup(
    monkeypatch: pytest.MonkeyPatch, settings: tuple[AppConfig, AppSecrets]
) -> None:
    events: list[str] = []

    def compose(
        resources: ExitStack, *, environment: Environment, config: AppConfig, secrets: AppSecrets
    ) -> Application:
        events.append("acquire database")
        resources.callback(events.append, "close database")
        raise RuntimeError("API construction failed")

    monkeypatch.setattr(bootstrap, "_compose", compose)
    with (
        pytest.raises(RuntimeError, match="API construction failed"),
        bootstrap.bootstrap(environment=Environment.TEST, config=settings[0], secrets=settings[1]),
    ):
        pytest.fail("Application should not be yielded on construction failure.")
    assert events == ["acquire database", "close database"]
