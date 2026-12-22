import hashlib
import io
import json
import subprocess
import tarfile
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "runtime-archive-config.sh"
REFERENCE = "telemetryhub:validated-amd64"
CONFIG = b'{"architecture":"amd64","os":"linux"}'
DIGEST = hashlib.sha256(CONFIG).hexdigest()


def write_archive(path: Path, members: dict[str, bytes]) -> None:
    with tarfile.open(path, "w") as archive:
        for name, content in members.items():
            member = tarfile.TarInfo(name)
            member.size = len(content)
            archive.addfile(member, io.BytesIO(content))


def manifest(config_member: str, reference: str = REFERENCE) -> bytes:
    return json.dumps([{"Config": config_member, "RepoTags": [reference]}]).encode()


@pytest.fixture(params=[f"{DIGEST}.json", f"blobs/sha256/{DIGEST}"], ids=["classic", "oci"])
def config_member(request: pytest.FixtureRequest) -> str:
    return request.param


def validate(path: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(SCRIPT), str(path), REFERENCE],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )


def test_valid_archive(tmp_path: Path, config_member: str) -> None:
    archive = tmp_path / "runtime.tar"
    write_archive(archive, {"manifest.json": manifest(config_member), config_member: CONFIG})

    result = validate(archive)

    assert result.returncode == 0, result.stderr
    assert result.stdout == f"sha256:{DIGEST}\n"


@pytest.mark.parametrize("problem", ["incorrect-digest", "incorrect-tag", "missing-config"])
def test_invalid_archive(tmp_path: Path, config_member: str, problem: str) -> None:
    archive = tmp_path / "runtime.tar"
    members = {"manifest.json": manifest(config_member), config_member: CONFIG}
    if problem == "incorrect-digest":
        members[config_member] = b"corrupted config"
    elif problem == "incorrect-tag":
        members["manifest.json"] = manifest(config_member, "telemetryhub:unexpected")
    else:
        del members[config_member]
    write_archive(archive, members)

    result = validate(archive)

    assert result.returncode != 0
    assert result.stdout == ""


@pytest.mark.parametrize(
    "contents",
    [
        b"{invalid JSON",
        b"[]",
        b"{}",
        b'[{"RepoTags":["telemetryhub:validated-amd64"]}]',
        manifest("../config.json"),
        manifest(f"{DIGEST}.json") + b"\nnull",
    ],
    ids=[
        "invalid-json",
        "empty-array",
        "object",
        "missing-config-field",
        "invalid-path",
        "extra-json",
    ],
)
def test_malformed_manifest(tmp_path: Path, contents: bytes) -> None:
    archive = tmp_path / "runtime.tar"
    write_archive(archive, {"manifest.json": contents, f"{DIGEST}.json": CONFIG})

    result = validate(archive)

    assert result.returncode != 0
    assert result.stdout == ""
