"""Tests for the Databricks helper scripts. Fakes only: no network, no password manager."""

import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts" / "databricks"
TOKEN_SCRIPT = SCRIPTS / "dbx-sp-token"
HEADERS_SCRIPT = SCRIPTS / "dbx-mcp-headers"

FAKE_SECRET = "fake-secret-value-123"
FAKE_CLIENT_ID = "fake-client-id-456"
FAKE_TOKEN = "tok.en-with.chars~+/="
# Sits in the token response beside the token, so a copy of the body is found too.
FAKE_BODY_MARKER = "fake-body-marker-789"
HOST = "workspace.example.test"

# The values are written into the fake itself, not passed in the environment, so any copy of them
# found in a child's environment was put there by the scripts under test.
FAKE_OP = f"""#!/bin/bash
[ -z "${{FAKE_OP_LOG:-}}" ] || printf '%s\\n' "$*" >> "$FAKE_OP_LOG"
[ -z "${{FAKE_OP_ENV_DIR:-}}" ] || env > "$FAKE_OP_ENV_DIR/$$.env"
case "$*" in
  *label=client_id*) printf '%s\\n' '{FAKE_CLIENT_ID}' ;;
  *label=client_secret*) printf '%s\\n' '{FAKE_SECRET}' ;;
  *) exit 1 ;;
esac
"""

FAKE_CURL = """#!/bin/bash
printf '%s\\n' "$@" > "$FAKE_CURL_ARGV"
[ -z "${FAKE_CURL_ENV:-}" ] || env > "$FAKE_CURL_ENV"
cat > "$FAKE_CURL_STDIN"
cat "$FAKE_CURL_RESPONSE"
exit "${FAKE_CURL_EXIT:-0}"
"""

# Records what each python3 process receives, then runs the real interpreter.
FAKE_PYTHON = f"""#!/bin/bash
env > "$FAKE_PY_DIR/$$.env"
printf '%s\\n' "$@" > "$FAKE_PY_DIR/$$.argv"
exec '{sys.executable}' "$@"
"""

# Shell variables in the scripts that hold a credential or something derived from one.
CREDENTIAL_NAMES = {"client_id", "client_secret", "response", "value", "token", "DBX_TOKEN"}


def _leaked_values(record: str, allowed_line: str | None = None) -> list[str]:
    """Return the synthetic values found anywhere in recorded text (env, arguments, stderr).

    The whole text is searched, so continuation lines of multi-line variables count too.
    `allowed_line` must be present, and only one copy of it is left out of the search.
    """
    lines = record.split("\n")
    if allowed_line is not None:
        lines.remove(allowed_line)
    raw = "\n".join(lines)
    values = (FAKE_SECRET, FAKE_CLIENT_ID, FAKE_TOKEN, FAKE_BODY_MARKER)
    return [value for value in values if value in raw]


def _python_records(record_dir: Path, python_calls: int) -> list[tuple[str, str, str | None]]:
    """Return (label, raw env record, allowed line) for each recorded python3 call."""
    records = sorted(record_dir.glob("*.env"))
    assert len(records) == python_calls
    found: list[tuple[str, str, str | None]] = []
    for record in records:
        # The headers JSON builder is meant to receive the token in DBX_TOKEN, and only there.
        is_builder = "Authorization" in record.with_suffix(".argv").read_text()
        allowed = f"DBX_TOKEN={FAKE_TOKEN}" if is_builder else None
        label = "python3-builder" if is_builder else "python3-parser"
        found.append((label, record.read_text(), allowed))
    return found


def _assert_records_clean(records: list[tuple[str, str, str | None]]) -> None:
    """Check every record for credential values first, then for credential names."""
    leaked: list[tuple[str, str]] = []
    named: list[tuple[str, str]] = []
    for label, record, allowed in records:
        assert "PATH=" in record
        leaked += [(label, value) for value in _leaked_values(record, allowed)]
        lines = record.split("\n")
        if allowed is not None:
            lines.remove(allowed)
        names = {line.split("=", 1)[0] for line in lines if "=" in line}
        named += [(label, name) for name in sorted(CREDENTIAL_NAMES & names)]
    assert leaked == []
    assert named == []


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
    body = {"access_token": FAKE_TOKEN, "token_type": "Bearer", "echo": FAKE_BODY_MARKER}
    response.write_text(json.dumps(body))
    return {
        "PATH": f"{bin_dir}:/usr/bin:/bin",
        "DBX_WORKSPACE_HOST": HOST,
        "DBX_SP_OP_ITEM": "fake-item",
        "FAKE_CURL_ARGV": str(tmp_path / "curl_argv.txt"),
        "FAKE_CURL_STDIN": str(tmp_path / "curl_stdin.txt"),
        "FAKE_CURL_RESPONSE": str(response),
    }


def _run(
    script: Path, env: dict[str, str], cwd: Path | None = None
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(script)], env=env, cwd=cwd, capture_output=True, text=True, timeout=30, check=False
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
    assert result.stderr == ""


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
    assert result.stderr == ""


def test_headers_prints_nothing_when_token_fails(fake_env: dict[str, str]) -> None:
    fake_env["FAKE_CURL_EXIT"] = "22"
    result = _run(HEADERS_SCRIPT, fake_env)
    assert result.returncode != 0
    assert result.stdout == ""


@pytest.mark.parametrize("cdpath", ["start_folder", "decoy_tree"])
def test_relative_start_ignores_cdpath(
    cdpath: str, fake_env: dict[str, str], tmp_path: Path
) -> None:
    start = SCRIPTS.parents[1]
    decoy = tmp_path / "decoy"
    decoy_helper = decoy / TOKEN_SCRIPT.relative_to(start)
    # The second path is the one a two-line folder lookup would build. Without it the marker
    # assertion below could not fail.
    two_line_helper = Path(f"{decoy_helper.parent}\n{decoy_helper.parent}") / decoy_helper.name
    marker = tmp_path / "decoy_ran"
    for helper in (decoy_helper, two_line_helper):
        helper.parent.mkdir(parents=True)
        _write_exe(helper, f"#!/bin/bash\ntouch '{marker}'\necho decoy-token\n")
    fake_env["CDPATH"] = str(start if cdpath == "start_folder" else decoy)

    result = _run(HEADERS_SCRIPT.relative_to(start), fake_env, cwd=start)

    assert not marker.exists()
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {"Authorization": f"Bearer {FAKE_TOKEN}"}


def test_scripts_are_executable() -> None:
    for script in (TOKEN_SCRIPT, HEADERS_SCRIPT):
        assert os.access(script, os.X_OK)


@pytest.mark.parametrize("script", [TOKEN_SCRIPT, HEADERS_SCRIPT])
@pytest.mark.parametrize(
    "bad_token",
    ["   ", "\n", "tok\u0000en", "tok\x07en", "tok\ud800en", " tok", "tok ", "to k", 'to"k', ""],
)
def test_malformed_token_rejected_quietly(
    script: Path, bad_token: str, fake_env: dict[str, str]
) -> None:
    body = json.dumps({"access_token": bad_token}, ensure_ascii=True)
    Path(fake_env["FAKE_CURL_RESPONSE"]).write_text(body)
    result = _run(script, fake_env)
    assert result.returncode != 0
    assert result.stdout == ""
    assert "Traceback" not in result.stderr


@pytest.mark.parametrize("name", ["DBX_SP_OP_ITEM", "DBX_SP_OP_VAULT"])
@pytest.mark.parametrize("script", [TOKEN_SCRIPT, HEADERS_SCRIPT])
def test_leading_dash_never_reaches_op(
    script: Path, name: str, fake_env: dict[str, str], tmp_path: Path
) -> None:
    log = tmp_path / "op_log.txt"
    fake_env["FAKE_OP_LOG"] = str(log)
    fake_env[name] = "--sneaky-option"
    result = _run(script, fake_env)
    assert result.returncode != 0
    assert result.stdout == ""
    assert name in result.stderr
    assert not log.exists()


def test_vault_is_passed_to_op(fake_env: dict[str, str], tmp_path: Path) -> None:
    log = tmp_path / "op_log.txt"
    fake_env["FAKE_OP_LOG"] = str(log)
    fake_env["DBX_SP_OP_VAULT"] = "fake-vault"
    result = _run(TOKEN_SCRIPT, fake_env)
    assert result.returncode == 0, result.stderr
    lines = log.read_text().splitlines()
    assert lines
    assert all("--vault fake-vault" in line for line in lines)


def test_no_vault_flag_when_vault_unset(fake_env: dict[str, str], tmp_path: Path) -> None:
    log = tmp_path / "op_log.txt"
    fake_env["FAKE_OP_LOG"] = str(log)
    _run(TOKEN_SCRIPT, fake_env)
    assert "--vault" not in log.read_text()


def test_curl_gets_q_first_and_expected_scope(fake_env: dict[str, str]) -> None:
    _run(TOKEN_SCRIPT, fake_env)
    argv = Path(fake_env["FAKE_CURL_ARGV"]).read_text().splitlines()
    assert argv[0] == "-q"
    stdin = Path(fake_env["FAKE_CURL_STDIN"]).read_text()
    assert 'data = "scope=sql+unity-catalog%3Aread"' in stdin


@pytest.mark.parametrize("script", [TOKEN_SCRIPT, HEADERS_SCRIPT])
def test_inherited_xtrace_does_not_expose_secret(script: Path, fake_env: dict[str, str]) -> None:
    fake_env["SHELLOPTS"] = "xtrace"
    fake_env["BASH_XTRACEFD"] = "2"
    result = _run(script, fake_env)
    assert result.returncode == 0, result.stderr
    assert _leaked_values(result.stderr) == []
    assert FAKE_SECRET not in result.stdout


@pytest.mark.parametrize("script", [TOKEN_SCRIPT, HEADERS_SCRIPT])
@pytest.mark.parametrize("option", ["allexport", "verbose", "allexport:verbose"])
def test_inherited_shell_options_do_not_export_secret(
    script: Path, option: str, fake_env: dict[str, str], tmp_path: Path
) -> None:
    child_env = tmp_path / "curl_env.txt"
    fake_env["FAKE_CURL_ENV"] = str(child_env)
    fake_env["SHELLOPTS"] = option
    result = _run(script, fake_env)
    assert result.returncode == 0, result.stderr
    seen = child_env.read_text()
    assert "PATH=" in seen
    assert "client_secret=" not in seen
    assert "client_id=" not in seen
    assert _leaked_values(seen) == []
    assert _leaked_values(result.stderr) == []


@pytest.mark.parametrize(("script", "python_calls"), [(TOKEN_SCRIPT, 1), (HEADERS_SCRIPT, 2)])
@pytest.mark.parametrize("option", ["allexport", "verbose", "allexport:verbose", "xtrace"])
def test_inherited_shell_options_do_not_expose_credentials_to_python(
    script: Path, python_calls: int, option: str, fake_env: dict[str, str], tmp_path: Path
) -> None:
    _write_exe(Path(fake_env["PATH"].split(":")[0]) / "python3", FAKE_PYTHON)
    record_dir = tmp_path / "python_calls"
    record_dir.mkdir()
    fake_env["FAKE_PY_DIR"] = str(record_dir)
    fake_env["SHELLOPTS"] = option
    fake_env["BASH_XTRACEFD"] = "2"
    result = _run(script, fake_env)
    assert result.returncode == 0, result.stderr
    assert _leaked_values(result.stderr) == []
    _assert_records_clean(_python_records(record_dir, python_calls))


@pytest.mark.parametrize(("script", "python_calls"), [(TOKEN_SCRIPT, 1), (HEADERS_SCRIPT, 2)])
@pytest.mark.parametrize("name", sorted(CREDENTIAL_NAMES))
def test_caller_exported_names_do_not_expose_credentials(
    script: Path, python_calls: int, name: str, fake_env: dict[str, str], tmp_path: Path
) -> None:
    _write_exe(Path(fake_env["PATH"].split(":")[0]) / "python3", FAKE_PYTHON)
    op_dir = tmp_path / "op_calls"
    op_dir.mkdir()
    record_dir = tmp_path / "python_calls"
    record_dir.mkdir()
    curl_env = tmp_path / "curl_env.txt"
    fake_env["FAKE_OP_ENV_DIR"] = str(op_dir)
    fake_env["FAKE_PY_DIR"] = str(record_dir)
    fake_env["FAKE_CURL_ENV"] = str(curl_env)
    fake_env[name] = "caller-preset-value"
    result = _run(script, fake_env)
    assert result.returncode == 0, result.stderr
    op_records = sorted(op_dir.glob("*.env"))
    assert len(op_records) == 2
    records = [("op", record.read_text(), None) for record in op_records]
    records.append(("curl", curl_env.read_text(), None))
    records += _python_records(record_dir, python_calls)
    _assert_records_clean(records)


@pytest.mark.parametrize(("script", "python_calls"), [(TOKEN_SCRIPT, 1), (HEADERS_SCRIPT, 2)])
def test_credentials_never_appear_in_program_arguments(
    script: Path, python_calls: int, fake_env: dict[str, str], tmp_path: Path
) -> None:
    _write_exe(Path(fake_env["PATH"].split(":")[0]) / "python3", FAKE_PYTHON)
    record_dir = tmp_path / "python_calls"
    record_dir.mkdir()
    op_log = tmp_path / "op_log.txt"
    fake_env["FAKE_PY_DIR"] = str(record_dir)
    fake_env["FAKE_OP_LOG"] = str(op_log)

    result = _run(script, fake_env)

    assert result.returncode == 0, result.stderr
    op_args = op_log.read_text()
    curl_args = Path(fake_env["FAKE_CURL_ARGV"]).read_text()
    python_args = [record.read_text() for record in sorted(record_dir.glob("*.argv"))]
    records = [("op", op_args), ("curl", curl_args)]
    records += [("python3", args) for args in python_args]
    leaked = [(label, value) for label, args in records for value in _leaked_values(args)]
    assert leaked == []
    # Proof that the records above are real: every expected call was seen.
    assert op_args.count("item get ") == 2
    assert curl_args.startswith("-q\n")
    assert len(python_args) == python_calls
    assert all(args.startswith("-I\n-c\n") for args in python_args)


def test_secret_on_a_continuation_line_is_detected() -> None:
    record = subprocess.run(
        ["/usr/bin/env"],
        env={"MULTI_LINE": f"first line\n{FAKE_SECRET}"},
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    ).stdout
    assert _leaked_values(record) == [FAKE_SECRET]
