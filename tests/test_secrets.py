import traceback

import pytest

from telemetryhub.secrets import (
    AppSecrets,
    PostgresCredentials,
    SecretsError,
    load_secrets,
    validate_secrets,
)


def test_load_and_validate_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("POSTGRES_USER", "ambient-user")
    monkeypatch.setenv("POSTGRES_PASSWORD", "ambient-password")
    env = {"POSTGRES_USER": "synthetic-user", "POSTGRES_PASSWORD": " synthetic-password "}
    secrets = load_secrets(environ=env)
    assert secrets == AppSecrets(
        PostgresCredentials(env["POSTGRES_USER"], env["POSTGRES_PASSWORD"])
    )
    validate_secrets(secrets)
    for credential in env.values():
        assert credential not in repr(secrets)
        assert credential not in repr(secrets.postgres)


@pytest.mark.parametrize(
    ("env", "variable"),
    [({}, "POSTGRES_USER"), ({"POSTGRES_USER": "synthetic-user"}, "POSTGRES_PASSWORD")],
)
def test_missing_required_credentials(env: dict[str, str], variable: str) -> None:
    with pytest.raises(SecretsError, match=f"Missing required credential {variable}"):
        load_secrets(environ=env)


def test_invalid_credentials_are_redacted() -> None:
    env = {"POSTGRES_USER": "synthetic-user", "POSTGRES_PASSWORD": "secret\x00"}
    with pytest.raises(SecretsError, match="POSTGRES_PASSWORD") as error:
        load_secrets(environ=env)
    rendered = "".join(traceback.format_exception(error.value))
    assert "synthetic-user" not in rendered
    assert "secret\x00" not in rendered
    assert r"secret\x00" not in rendered
    with pytest.raises(SecretsError, match="POSTGRES_USER"):
        validate_secrets(AppSecrets(PostgresCredentials(" ", "synthetic-password")))
