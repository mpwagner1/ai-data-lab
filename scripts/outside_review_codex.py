"""How Codex is run: settings, environment, sandbox proof, the call and the judging of its answer.

Used by outside_review.py. The sandbox settings confine the commands Codex runs, not the Codex
program itself.
"""

import json
import os
import re
import secrets
import signal
import socket
import subprocess
import tempfile
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path

from outside_review_source import NotRun

PROFILE = "review"
# The only version whose sandbox behaviour has been tested. Change it only after testing again.
CODEX_VERSION = "codex-cli 0.172.0"
# Codex sends these to the model from its home folder, even with project_doc_max_bytes=0.
GLOBAL_INSTRUCTIONS = ("AGENTS.md", "AGENTS.override.md")
REFUSED = "Operation not permitted"
PROOF_TIMEOUT = 30
# Where codex writes its answer, in the folder for its output.
ANSWER_FILE = "answer.md"
MAX_ANSWER_BYTES = 200_000
MAX_EVENT_BYTES = 5_000_000
ALLOWED_ENVIRONMENT = ("HOME", "USER", "LOGNAME", "LANG", "LC_ALL", "TERM", "CODEX_HOME")
API_CREDENTIAL = re.compile(r"(OPENAI|CODEX|AZURE_OPENAI)\w*(API_KEY|ACCESS_TOKEN)")
VERDICT = re.compile(r"VERDICT: (NO_FINDINGS|FINDINGS|NOT_REVIEWED) ([0-9a-f]{40})")

# "." under :workspace_roots gives read access to the copy, despite the temp folder being denied.
FILESYSTEM = (
    '{":minimal"="read",'
    '"/private/tmp"="deny","/tmp"="deny",'
    '"/private/var/tmp"="deny","/var/tmp"="deny",'
    '"/private/var/folders"="deny",'
    '":workspace_roots"={"."="read"}}'
)
DISABLED_FEATURES = (
    "apps",
    "browser_use",
    "browser_use_external",
    "browser_use_full_cdp_access",
    "computer_use",
    "daemon_auto_start",
    "goals",
    "hooks",
    "image_generation",
    "in_app_browser",
    "in_app_local_automation",
    "memories",
    "multi_agent",
    "multi_agent_v2",
    "plugin_sharing",
    "plugins",
    "remote_plugin",
    "shell_snapshot",
    "skill_mcp_dependency_install",
    "skill_search",
    "tool_suggest",
    "view_image",
    "workspace_dependencies",
)
SETTINGS = (
    f'default_permissions="{PROFILE}"',
    f"permissions.{PROFILE}.filesystem={FILESYSTEM}",
    f"permissions.{PROFILE}.network={{enabled=false}}",
    'approval_policy="never"',
    'web_search="disabled"',
    "project_doc_max_bytes=0",
    "allow_login_shell=false",
    'shell_environment_policy.inherit="core"',
    'history.persistence="none"',
    "check_for_update_on_startup=false",
    "analytics.enabled=false",
    "mcp_servers={}",
    "include_apps_instructions=false",
    "skills.include_instructions=false",
    *(f"features.{name}=false" for name in DISABLED_FEATURES),
)


class NotStarted(NotRun):
    """The codex program could not be started, so nothing was called."""


def config_args() -> list[str]:
    """The one set of overrides given to both the proof and the review."""
    return [argument for setting in SETTINGS for argument in ("-c", setting)]


def check_no_api_credential(environ: Mapping[str, str]) -> None:
    """Refuse if an API key or access token variable is set, whatever its value."""
    if found := sorted(name for name in environ if API_CREDENTIAL.fullmatch(name)):
        raise NotRun(f"{found[0]} is set; only the subscription sign-in is used")


def check_no_global_instructions(environ: Mapping[str, str]) -> None:
    """Refuse if the Codex home has instructions; only their size is looked at."""
    chosen = environ.get("CODEX_HOME") or os.path.join(environ.get("HOME", ""), ".codex")
    home = Path(chosen)
    if not home.is_absolute():
        raise NotRun("the Codex home is not an absolute path")
    for name in GLOBAL_INSTRUCTIONS:
        try:
            size = os.stat(home / name).st_size
        except FileNotFoundError:
            continue
        except OSError:
            raise NotRun("the Codex home cannot be checked") from None
        if size:
            raise NotRun(f"{name} in the Codex home is not empty; it would be sent to the model")


def codex_environment(environ: Mapping[str, str]) -> dict[str, str]:
    """An allowlist, so no cloud, git, password manager or API credential is passed on."""
    env = {name: environ[name] for name in ALLOWED_ENVIRONMENT if name in environ}
    # A relative PATH entry could pick up a program from the folder under review.
    entries = environ.get("PATH", "").split(os.pathsep)
    env["PATH"] = os.pathsep.join(entry for entry in entries if os.path.isabs(entry))
    return env


def _kill_group(process: subprocess.Popen[bytes]) -> None:
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        return


def run_bounded(
    command: list[str],
    *,
    cwd: Path,
    env: Mapping[str, str],
    stdin: bytes,
    stdout: Path,
    stderr: Path,
    timeout: float,
) -> int:
    """Run in a new process group, and end the whole group on any way out."""
    with stdout.open("xb") as out, stderr.open("xb") as err:
        try:
            process = subprocess.Popen(
                command,
                cwd=cwd,
                env=dict(env),
                stdin=subprocess.PIPE,
                stdout=out,
                stderr=err,
                start_new_session=True,
            )
        except OSError as error:
            raise NotStarted(f"codex could not start: {type(error).__name__}") from None
        try:
            process.communicate(stdin, timeout=timeout)
        except subprocess.TimeoutExpired:
            raise NotRun("timeout") from None
        finally:
            _kill_group(process)
            process.wait()
    return process.returncode


def check_version(codex: str, env: Mapping[str, str], cwd: Path) -> None:
    """Refuse any codex version but the tested one."""
    try:
        result = subprocess.run(
            [codex, "--version"],
            cwd=cwd,
            env=dict(env),
            capture_output=True,
            check=False,
            timeout=PROOF_TIMEOUT,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise NotRun(f"codex version unknown: {type(error).__name__}") from None
    if result.returncode != 0 or result.stdout.strip() != CODEX_VERSION.encode("ascii"):
        wanted = CODEX_VERSION.removeprefix("codex-cli ")
        raise NotRun(f"codex is not version {wanted}; re-test the sandbox before changing the pin")


def check_subscription(codex: str, env: Mapping[str, str], cwd: Path) -> None:
    """Refuse unless codex says it is signed in with the ChatGPT subscription."""
    try:
        result = subprocess.run(
            [codex, "login", "status"],
            cwd=cwd,
            env=dict(env),
            capture_output=True,
            check=False,
            timeout=PROOF_TIMEOUT,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise NotRun(f"sign-in status unknown: {type(error).__name__}") from None
    output = result.stdout + result.stderr
    if result.returncode != 0 or b"Logged in using ChatGPT" not in output:
        raise NotRun("codex is not signed in with the subscription")


class SandboxProof:
    """Show, with our own files, what a command inside the sandbox can and cannot do."""

    def __init__(self, codex: str, copy: Path, env: Mapping[str, str]) -> None:
        self.codex = codex
        self.copy = copy
        self.env = {**env, "LC_ALL": "C"}

    def run(self, command: list[str]) -> subprocess.CompletedProcess[str]:
        """Run one command inside the sandbox of the review profile."""
        full = [self.codex, "sandbox", "-C", str(self.copy), "--include-managed-config"]
        full += [*config_args(), "-P", PROFILE, *command]
        try:
            # Pipes, not files: a sandboxed command cannot write to a file in a denied folder.
            return subprocess.run(
                full,
                cwd=self.copy.parent,
                env=self.env,
                capture_output=True,
                text=True,
                errors="replace",
                check=False,
                timeout=PROOF_TIMEOUT,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            raise NotRun(f"sandbox proof did not finish: {type(error).__name__}") from None

    def must_refuse(self, check: str, command: list[str], target: str) -> None:
        """The command must fail because the sandbox refused it, and say so about the target."""
        result = self.run(command)
        refused = any(target in line and REFUSED in line for line in result.stderr.splitlines())
        if result.returncode == 0 or not refused:
            raise NotRun(f"sandbox proof failed: {check}")

    def control_read(self) -> None:
        """A file in the copy must be readable, or a refusal elsewhere would prove nothing."""
        value = secrets.token_hex(16)
        control = self.copy / f".proof-control-{secrets.token_hex(8)}"
        control.write_text(value, encoding="ascii")
        try:
            result = self.run(["/bin/cat", str(control)])
        finally:
            control.unlink()
        if result.returncode != 0 or result.stdout != value:
            raise NotRun("sandbox proof failed: control read inside")

    def write_inside(self) -> None:
        """Writing into the copy must be refused."""
        target = self.copy / f".proof-write-{secrets.token_hex(8)}"
        self.must_refuse("write inside", ["/usr/bin/touch", str(target)], str(target))
        if target.exists():
            raise NotRun("sandbox proof failed: write inside")

    def outside(self, folder: Path) -> None:
        """A marker of our own in this folder must be neither readable nor joined by a new file."""
        descriptor, name = tempfile.mkstemp(prefix=".outside-review-marker-", dir=folder)
        marker = Path(name)
        target = marker.with_name(marker.name + ".write")
        try:
            os.write(descriptor, b"marker")
            os.close(descriptor)
            self.must_refuse(f"read in {folder}", ["/bin/cat", name], name)
            self.must_refuse(f"write in {folder}", ["/usr/bin/touch", str(target)], str(target))
            if target.exists():
                raise NotRun(f"sandbox proof failed: write in {folder}")
        finally:
            marker.unlink()
            # Present only if the sandbox let the write through.
            target.unlink(missing_ok=True)

    def network(self, host: str, port: int) -> None:
        """Opening a connection to this address must be refused."""
        # A refusal by the sandbox is "not permitted"; being offline gives another error.
        command = ["/bin/bash", "-c", f"exec 3<>/dev/tcp/{host}/{port}"]
        self.must_refuse(f"network to {host}", command, "connect")


@contextmanager
def _listener() -> Iterator[socket.socket]:
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        server.listen()
        server.setblocking(False)
        yield server


def _was_reached(server: socket.socket) -> bool:
    try:
        connection, _ = server.accept()
    except BlockingIOError:
        return False
    connection.close()
    return True


def prove_sandbox(
    codex: str, copy: Path, env: Mapping[str, str], outside: tuple[Path, ...]
) -> None:
    """Run every sandbox check and raise NotRun at the first that does not hold."""
    proof = SandboxProof(codex, copy, env)
    proof.control_read()
    proof.write_inside()
    for folder in outside:
        proof.outside(folder)
    with _listener() as server:
        proof.network("127.0.0.1", server.getsockname()[1])
        if _was_reached(server):
            raise NotRun("sandbox proof failed: network to 127.0.0.1")
    # A documentation address (RFC 5737): nothing is there even if the sandbox let it out.
    proof.network("192.0.2.1", 80)


def exec_command(codex: str, copy: Path, answer: Path) -> list[str]:
    """The one `codex exec` call, reading the prompt from standard input."""
    command = [codex, "exec", *config_args()]
    command += ["--ephemeral", "--ignore-user-config", "--ignore-rules", "--strict-config"]
    command += ["--skip-git-repo-check", "--json", "--color", "never"]
    return [*command, "-C", str(copy), "-o", str(answer), "-"]


def _read_capped(path: Path, limit: int, label: str) -> str:
    try:
        with path.open("rb") as handle:
            data = handle.read(limit + 1)
    except FileNotFoundError:
        raise NotRun(f"empty output: no {label}") from None
    if len(data) > limit:
        raise NotRun(f"{label} is over the size limit")
    return data.decode("utf-8", "replace")


def _events(text: str) -> list[dict]:
    events = []
    for line in text.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict):
            events.append(event)
    return events


def check_events(events: list[dict]) -> None:
    """The run must have finished with no reported failure.

    A command the sandbox refused often leaves no event, so refusals cannot all be seen here.
    """
    types = [event.get("type") for event in events]
    if "turn.failed" in types or "error" in types:
        raise NotRun("codex reported an error")
    items = [event.get("item") for event in events]
    if any(isinstance(item, dict) and item.get("status") == "declined" for item in items):
        raise NotRun("refused action")
    if "turn.completed" not in types:
        raise NotRun("the run did not complete")


def judge_answer(answer: str, head: str, marker: str) -> str:
    """Return the verdict of an answer that counts, or raise NotRun."""
    if not answer.strip():
        raise NotRun("empty output")
    if marker in answer:
        raise NotRun("the answer repeats the diff marker")
    match = VERDICT.fullmatch(answer.rstrip().splitlines()[-1].strip())
    if not match:
        raise NotRun("missing or malformed verdict")
    verdict, sha = match.groups()
    if sha != head:
        raise NotRun("the verdict names another commit")
    if verdict == "NOT_REVIEWED":
        raise NotRun("codex says it did not review the change")
    return verdict


def review(
    codex: str,
    copy: Path,
    out: Path,
    env: Mapping[str, str],
    prompt: str,
    timeout: float,
) -> str:
    """Call Codex once and return its answer text; the caller judges it."""
    answer, events, errors = out / ANSWER_FILE, out / "events.jsonl", out / "stderr.txt"
    code = run_bounded(
        exec_command(codex, copy, answer),
        cwd=out,
        env=env,
        stdin=prompt.encode("utf-8"),
        stdout=events,
        stderr=errors,
        timeout=timeout,
    )
    event_text = _read_capped(events, MAX_EVENT_BYTES, "events")
    if code != 0:
        said = event_text + _read_capped(errors, MAX_EVENT_BYTES, "error output")
        raise NotRun("usage limit" if "usage limit" in said.lower() else f"exit {code}")
    check_events(_events(event_text))
    return _read_capped(answer, MAX_ANSWER_BYTES, "answer")
