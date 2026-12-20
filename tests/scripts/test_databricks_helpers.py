"""Tests for the Databricks helper scripts. Fakes only: no network, no password manager."""

import json
import os
import stat
import subprocess
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts" / "databricks"
TOKEN_SCRIPT = SCRIPTS / "dbx-sp-token"
HEADERS_SCRIPT = SCRIPTS / "dbx-mcp-headers"

FAKE_SECRET = "fake-secret-value-123"
FAKE_CLIENT_ID = "fake-client-id-456"
FAKE_TOKEN = 'tok"en.with-quote'
HOST = "workspace.example.test"

FAKE_OP = """#!/bin/bash
case "$*" in
  *label=client_id*) printf '%s\\n' "$FAKE_CLIENT_ID" ;;
  *label=client_secret*) printf '%s\\n' "$FAKE_CLIENT_SECRET" ;;
  *) exit 1 ;;
esac
"""

FAKE_CURL = """#!/bin/bash
printf '%s\\n' "$@" > "$FAKE_CURL_ARGV"
cat > "$FAKE_CURL_STDIN"
cat "$FAKE_CURL_RESPONSE"
exit "${FAKE_CURL_EXIT:-0}"
"""


def _write_exe(path: Path, body: str) -> None:
    path.write_text(body)
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


@pytest.fixture
def fake_env(tmp_path: Path) -> dict[str, str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _write_exe(bin_dir / "op", FAKE_OP)
    _write_exe(bin_dir / "curl", FAKE_CURL)
    response = tmp_path / "response.json"
    response.write_text(json.dumps({"access_token": FAKE_TOKEN, "token_type": "Bearer"}))
    return {
        "PATH": f"{bin_dir}:/usr/bin:/bin",
        "DBX_WORKSPACE_HOST": HOST,
        "DBX_SP_OP_ITEM": "fake-item",
        "FAKE_CLIENT_ID": FAKE_CLIENT_ID,
        "FAKE_CLIENT_SECRET": FAKE_SECRET,
        "FAKE_CURL_ARGV": str(tmp_path / "curl_argv.txt"),
        "FAKE_CURL_STDIN": str(tmp_path / "curl_stdin.txt"),
        "FAKE_CURL_RESPONSE": str(response),
    }


def _run(script: Path, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(script)], env=env, capture_output=True, text=True, timeout=30, check=False
    )


@pytest.mark.parametrize("script", [TOKEN_SCRIPT, HEADERS_SCRIPT])
@pytest.mark.parametrize("name", ["DBX_WORKSPACE_HOST", "DBX_SP_OP_ITEM"])
@pytest.mark.parametrize("mode", ["missing", "empty"])
def test_missing_required_variable(
    script: Path, name: str, mode: str, fake_env: dict[str, str]
) -> None:
    if mode == "missing":
        del fake_env[name]
    else:
        fake_env[name] = ""
    result = _run(script, fake_env)
    assert result.returncode != 0
    assert result.stdout == ""
    assert name in result.stderr


@pytest.mark.parametrize(
    "bad_host",
    ["https://workspace.example.test", "host/path", "host:443", "a b", "-bad.test", "x;rm"],
)
def test_invalid_host_rejected(bad_host: str, fake_env: dict[str, str]) -> None:
    fake_env["DBX_WORKSPACE_HOST"] = bad_host
    result = _run(TOKEN_SCRIPT, fake_env)
    assert result.returncode != 0
    assert result.stdout == ""
    assert "DBX_WORKSPACE_HOST" in result.stderr
    assert not Path(fake_env["FAKE_CURL_ARGV"]).exists()


def test_token_happy_path_prints_only_token(fake_env: dict[str, str]) -> None:
    result = _run(TOKEN_SCRIPT, fake_env)
    assert result.returncode == 0, result.stderr
    assert result.stdout == FAKE_TOKEN + "\n"


def test_secret_never_in_curl_argv(fake_env: dict[str, str]) -> None:
    _run(TOKEN_SCRIPT, fake_env)
    argv = Path(fake_env["FAKE_CURL_ARGV"]).read_text()
    assert FAKE_SECRET not in argv
    assert FAKE_CLIENT_ID not in argv
    stdin = Path(fake_env["FAKE_CURL_STDIN"]).read_text()
    assert FAKE_SECRET in stdin
    assert f"https://{HOST}/oidc/v1/token" in stdin
    assert "grant_type=client_credentials" in stdin
    assert "all-apis" not in stdin


def test_error_response_fails_without_printing_body(fake_env: dict[str, str]) -> None:
    body = '{"error": "invalid_client", "echo": "leaky-body-marker"}'
    Path(fake_env["FAKE_CURL_RESPONSE"]).write_text(body)
    fake_env["FAKE_CURL_EXIT"] = "22"
    result = _run(TOKEN_SCRIPT, fake_env)
    assert result.returncode != 0
    assert result.stdout == ""
    assert "leaky-body-marker" not in result.stderr


def test_response_without_token_fails(fake_env: dict[str, str]) -> None:
    Path(fake_env["FAKE_CURL_RESPONSE"]).write_text('{"error": "leaky-body-marker"}')
    result = _run(TOKEN_SCRIPT, fake_env)
    assert result.returncode != 0
    assert result.stdout == ""
    assert "leaky-body-marker" not in result.stderr


def test_missing_op_fails_without_values(fake_env: dict[str, str]) -> None:
    (Path(fake_env["PATH"].split(":")[0]) / "op").unlink()
    result = _run(TOKEN_SCRIPT, fake_env)
    assert result.returncode != 0
    assert result.stdout == ""
    assert FAKE_SECRET not in result.stderr


def test_headers_happy_path_is_valid_json(fake_env: dict[str, str]) -> None:
    result = _run(HEADERS_SCRIPT, fake_env)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {"Authorization": f"Bearer {FAKE_TOKEN}"}


def test_headers_prints_nothing_when_token_fails(fake_env: dict[str, str]) -> None:
    fake_env["FAKE_CURL_EXIT"] = "22"
    result = _run(HEADERS_SCRIPT, fake_env)
    assert result.returncode != 0
    assert result.stdout == ""


def test_scripts_are_executable() -> None:
    for script in (TOKEN_SCRIPT, HEADERS_SCRIPT):
        assert os.access(script, os.X_OK)
