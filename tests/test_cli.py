from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

from telemetryhub import cli
from telemetryhub.application import Application
from telemetryhub.config import AppConfig, PostgresConfig
from telemetryhub.environment import Environment
from telemetryhub.secrets import AppSecrets, PostgresCredentials


@pytest.fixture
def service_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("TELEMETRY_ENV", "test")
    monkeypatch.setenv("POSTGRES_USER", "synthetic-user")
    monkeypatch.setenv("POSTGRES_PASSWORD", "synthetic-password")
    monkeypatch.setenv("POSTGRES_HOST", "override.example")
    for variable in ("POSTGRES_PORT", "POSTGRES_DB", "POSTGRES_CONNECT_TIMEOUT"):
        monkeypatch.delenv(variable, raising=False)
    path = tmp_path / "settings.yaml"
    path.write_text("postgres: {host: yaml.example, database: telemetry}", encoding="utf-8")
    return path


@pytest.mark.parametrize("args", [[], ["smoke"]])
def test_smoke_does_not_resolve_service_inputs(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], args: list[str]
) -> None:
    def unexpected(*args: object, **kwargs: object) -> None:
        pytest.fail("Smoke accessed service startup.")

    for name in ("resolve_environment", "load_config", "load_secrets", "bootstrap"):
        monkeypatch.setattr(cli, name, unexpected)

    assert cli.main(args) == 0
    assert capsys.readouterr() == ("Hello from telemetry-hub!\n", "")


def test_serve_requires_config_option() -> None:
    with pytest.raises(SystemExit) as error:
        cli.main(["serve"])
    assert error.value.code == 2


@pytest.mark.parametrize(
    ("problem", "message"),
    [
        ("environment", "TELEMETRY_ENV"),
        ("missing file", "Configuration file does not exist"),
        ("invalid file", "Malformed YAML"),
        ("credentials", "POSTGRES_PASSWORD"),
    ],
)
def test_serve_reports_invalid_inputs(
    service_config: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    problem: str,
    message: str,
) -> None:
    if problem == "environment":
        monkeypatch.delenv("TELEMETRY_ENV")
    elif problem == "missing file":
        service_config = service_config.with_name("missing.yaml")
    elif problem == "invalid file":
        service_config.write_text("postgres: [", encoding="utf-8")
    else:
        monkeypatch.delenv("POSTGRES_PASSWORD")

    def unexpected(**kwargs: object) -> None:
        pytest.fail("Bootstrap was called with invalid inputs.")

    monkeypatch.setattr(cli, "bootstrap", unexpected)
    assert cli.main(["serve", "--config", str(service_config)]) == 1
    output = capsys.readouterr()
    assert output.out == ""
    assert message in output.err
    assert "synthetic-user" not in output.err
    assert "synthetic-password" not in output.err


def test_serve_reports_unavailable_service(
    service_config: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["serve", "--config", str(service_config)]) == 1
    output = capsys.readouterr()
    assert output.out == ""
    assert "service is unavailable" in output.err


@pytest.mark.parametrize(
    ("failure", "status"), [(None, 0), ("construction", 1), ("run", 1), ("interrupt", 130)]
)
def test_serve_injects_settings_and_protects_sensitive_diagnostics(
    service_config: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    failure: str | None,
    status: int,
) -> None:
    events: list[str] = []

    class Boundary:
        def run(self) -> None:
            events.append("run")
            if failure == "run":
                raise RuntimeError("synthetic-password")
            if failure == "interrupt":
                raise KeyboardInterrupt

    @contextmanager
    def compose(
        *, environment: Environment, config: AppConfig, secrets: AppSecrets
    ) -> Iterator[Application]:
        assert environment is Environment.TEST
        assert config.postgres == PostgresConfig("override.example", "telemetry")
        assert secrets.postgres == PostgresCredentials("synthetic-user", "synthetic-password")
        if failure == "construction":
            raise RuntimeError("synthetic-password")
        try:
            yield Application(boundary=Boundary())
        finally:
            events.append("close")

    monkeypatch.setattr(cli, "bootstrap", compose)
    assert cli.main(["serve", "--config", str(service_config)]) == status
    assert events == ([] if failure == "construction" else ["run", "close"])
    output = capsys.readouterr()
    assert output.out == ""
    assert "synthetic-password" not in output.err
    assert ("could not start" in output.err) == (status == 1)
