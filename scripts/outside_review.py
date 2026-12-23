"""Send one pull request of this repository to Codex for a second opinion.

Usage, by the owner only, in a terminal: python3 -I scripts/outside_review.py <PR number>
Fails closed: anything that cannot be checked means "not run" and a non-zero exit.
"""

import sys

# Before any other import: without -I, a file beside this one can replace a standard module.
if __name__ == "__main__" and not sys.flags.isolated:
    print("not run: start it as: python3 -I scripts/outside_review.py <PR number>")
    sys.exit(1)
if __name__ == "__main__" and sys.version_info < (3, 12):
    found = f"{sys.version_info[0]}.{sys.version_info[1]}"
    print(f"not run: Python 3.12 or later is needed, this is {found}; use a newer python3 with -I")
    sys.exit(1)

import json
import os
import re
import secrets
import shutil
import signal
import subprocess
import tempfile
from collections.abc import Callable, Mapping
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

if __name__ == "__main__":
    # The bytes this run compiled or uses, by repository path, so that exactly these are compared
    # with origin/main. This script's own are read after Python has compiled it.
    _here = Path(__file__).resolve()
    KEPT: dict[str, bytes] = {"scripts/outside_review.py": _here.read_bytes()}
    with suppress(OSError):
        KEPT["scripts/prompts/outside_review.md"] = (
            _here.with_name("prompts").joinpath("outside_review.md").read_bytes()
        )

    def _load(name: str) -> None:
        """Compile a module beside this file from its source.

        The folder never joins sys.path, so nothing else in it can be imported, and no cached
        bytecode is read.
        """
        path = Path(__file__).resolve().with_name(f"{name}.py")
        module = type(sys)(name)
        module.__file__ = str(path)
        sys.modules[name] = module
        source = KEPT[f"scripts/{name}.py"] = path.read_bytes()
        exec(compile(source, str(path), "exec"), module.__dict__)

    # In this order: the second imports the first.
    _load("outside_review_source")
    _load("outside_review_codex")
else:
    # Imported by a test, which says itself what was loaded.
    KEPT = {}

from outside_review_codex import (
    MAX_EVENT_BYTES,
    check_no_api_credential,
    check_no_global_instructions,
    check_subscription,
    check_version,
    codex_environment,
    judge_answer,
    prove_sandbox,
    review,
)
from outside_review_source import (
    PINNED_FILES,
    Diff,
    NotRun,
    PullRequest,
    Runner,
    Source,
    check_origin,
    pinned_prompt,
    pr_diff,
    pull_request,
    tree_entries,
    write_copy,
)

PR_NUMBER = re.compile(r"[1-9][0-9]{0,6}")
PLACEHOLDER = re.compile(r"\{\{(HEAD|BASE|MARKER|OMITTED|DIFF)\}\}")
DAILY_LIMIT = 3
REVIEW_TIMEOUT = 900


@dataclass(frozen=True)
class Settings:
    """Everything that comes from the machine, so tests can replace it."""

    root: Path
    state: Path
    codex: str | None
    environ: Mapping[str, str]
    # Folders where the proof puts its own marker files.
    outside: tuple[Path, ...]
    # The script and prompt as this run uses them, by repository path.
    loaded: Mapping[str, bytes]
    run: Runner = subprocess.run
    ask: Callable[[str], str] = input
    is_terminal: Callable[[], bool] = lambda: sys.stdin.isatty() and sys.stdout.isatty()
    now: Callable[[], datetime] = lambda: datetime.now().astimezone()
    timeout: float = REVIEW_TIMEOUT


def read_once(root: Path, kept: Mapping[str, bytes]) -> dict[str, bytes]:
    """The pinned files: the kept bytes where there are some, otherwise one read of each."""
    files = dict(kept)
    for name in PINNED_FILES:
        if name not in files:
            # A file left out here is refused by pinned_prompt.
            with suppress(OSError):
                files[name] = (root / name).read_bytes()
    return files


def default_settings() -> Settings:
    """The settings of a real run, taken from this machine."""
    root = Path(__file__).resolve().parents[1]
    home = Path.home()
    shared = (Path(tempfile.gettempdir()), Path("/tmp"), Path("/var/tmp"), home)
    return Settings(
        root=root,
        state=home / ".local" / "state" / "ai-data-lab" / "outside-review",
        codex=shutil.which("codex"),
        environ=dict(os.environ),
        outside=shared,
        loaded=read_once(root, KEPT),
    )


def parse_number(argv: list[str]) -> int:
    """The single argument, a pull request number."""
    if len(argv) != 1 or not PR_NUMBER.fullmatch(argv[0]):
        raise NotRun("give one pull request number, digits only, and nothing else")
    return int(argv[0])


def confirm_owner(number: int, settings: Settings) -> None:
    """Stop accidents: refuse inside Claude Code, without a terminal or without the number."""
    if "CLAUDECODE" in settings.environ:
        raise NotRun("CLAUDECODE is set; an agent must not start an outside review")
    if not settings.is_terminal():
        raise NotRun("an interactive terminal is needed")
    question = f"Only the owner starts an outside review. Type {number} to send PR {number}: "
    try:
        typed = settings.ask(question)
    except EOFError:
        raise NotRun("not confirmed") from None
    if typed.strip() != str(number):
        raise NotRun("not confirmed")


def private_folder(path: Path) -> Path:
    """Make the folder if needed and leave it readable by the owner only."""
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.chmod(0o700)
    return path


def _take(slot: Path) -> bool:
    try:
        os.close(os.open(slot, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
    except FileExistsError:
        return False
    return True


def claim_run(state: Path, day: str) -> None:
    """Take one of today's slots. Creating a file that must not exist is safe for two at once."""
    try:
        runs = private_folder(state / "runs")
        if any(_take(runs / f"{day}.{slot}") for slot in range(1, DAILY_LIMIT + 1)):
            return
    except OSError:
        raise NotRun("the run counter cannot be read or written") from None
    raise NotRun(f"daily limit of {DAILY_LIMIT} runs reached")


def write_private(path: Path, data: bytes) -> None:
    """Write owner-only, and only ever show a complete file under the final name."""
    partial = path.with_name(path.name + ".partial")
    descriptor = os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "wb") as handle:
        handle.write(data)
    os.replace(partial, path)


def keep_log(source: Path, target: Path) -> None:
    """Keep what codex printed, cut at the size limit, so that a run can be checked afterwards."""
    try:
        with source.open("rb") as handle:
            data = handle.read(MAX_EVENT_BYTES)
    except FileNotFoundError:
        return
    write_private(target, data)


def save(settings: Settings, pr: PullRequest, outcome: dict, answer: str | None, out: Path) -> Path:
    """Save the run record and logs, and the findings when the run counts."""
    folder = private_folder(settings.state / "results")
    moment = settings.now()
    name = f"pr{pr.number}-{pr.head[:12]}-{moment:%Y%m%dT%H%M%S}-{secrets.token_hex(3)}"
    record = {"pr": pr.number, "head": pr.head, "time": moment.isoformat(), **outcome}
    saved = folder / f"{name}.json"
    if answer is not None:
        saved = folder / f"{name}.md"
        write_private(saved, answer.encode("utf-8"))
    for log in ("events.jsonl", "stderr.txt"):
        keep_log(out / log, folder / f"{name}.{log}")
    write_private(folder / f"{name}.json", (json.dumps(record, indent=2) + "\n").encode("utf-8"))
    return saved


def build_prompt(template: str, pr: PullRequest, diff: Diff, marker: str) -> str:
    """Fill the template's placeholders with the commits, the marker and the diff."""
    values = {
        "HEAD": pr.head,
        "BASE": diff.base,
        "MARKER": marker,
        "OMITTED": str(diff.omitted),
        "DIFF": diff.text,
    }
    # One pass, so a placeholder written inside the diff stays as it is.
    return PLACEHOLDER.sub(lambda match: values[match.group(1)], template)


def counted_review(
    settings: Settings,
    codex: str,
    pr: PullRequest,
    work: Path,
    prompt: str,
    marker: str,
) -> None:
    """Count the run, call Codex once, and record the result either way."""
    env = codex_environment(settings.environ)
    claim_run(settings.state, f"{settings.now():%Y-%m-%d}")
    try:
        answer = review(codex, work / "copy", work / "out", env, prompt, settings.timeout)
        verdict = judge_answer(answer, pr.head, marker)
    except (NotRun, KeyboardInterrupt, OSError) as error:
        reason = str(error) if isinstance(error, NotRun) else type(error).__name__
        record = save(settings, pr, {"result": "not_run", "reason": reason}, None, work / "out")
        print(f"record={record}", flush=True)
        raise
    saved = save(settings, pr, {"result": "completed", "verdict": verdict}, answer, work / "out")
    print(f"result=completed verdict={verdict} findings={saved}", flush=True)


def review_in(settings: Settings, source: Source, number: int, work: Path) -> None:
    """Check everything that needs the temporary folder, then make the counted call."""
    template = pinned_prompt(source, settings.loaded)
    pr = pull_request(source, number)
    diff = pr_diff(source, pr)
    write_copy(source, tree_entries(source, pr.head), work / "copy")
    if not settings.codex:
        raise NotRun("codex is not installed")
    (work / "out").mkdir(mode=0o700)
    (work / "proof_home").mkdir(mode=0o700)
    env = codex_environment(settings.environ)
    # An empty CODEX_HOME: the version and the proof need no sign-in and must not depend on
    # the owner's config.
    proof_env = {**env, "CODEX_HOME": str(work / "proof_home")}
    check_version(settings.codex, proof_env, work / "out")
    check_subscription(settings.codex, env, work / "out")
    prove_sandbox(settings.codex, work / "copy", proof_env, settings.outside)
    marker = secrets.token_hex(16)
    prompt = build_prompt(template, pr, diff, marker)
    counted_review(settings, settings.codex, pr, work, prompt, marker)


def start(argv: list[str], settings: Settings) -> None:
    """Every check in order, then one review in a temporary folder that is removed."""
    number = parse_number(argv)
    confirm_owner(number, settings)
    check_no_api_credential(settings.environ)
    check_no_global_instructions(settings.environ)
    if settings.state.resolve().is_relative_to(settings.root.resolve()):
        raise NotRun("the state folder is inside the repository")
    source = Source(settings.root, settings.environ, settings.run)
    check_origin(source)
    # Resolved, because the sandbox rules name real paths.
    work = Path(tempfile.mkdtemp(prefix="outside-review-")).resolve()
    try:
        review_in(settings, source, number, work)
    finally:
        # Only the folder made just above.
        shutil.rmtree(work)


def main(argv: list[str], settings: Settings) -> int:
    """Run once, print why if the review did not happen, and return the exit code."""
    try:
        start(argv, settings)
    except NotRun as reason:
        print(f"not run: {reason}", flush=True)
        return 1
    except KeyboardInterrupt:
        print("not run: interrupted", flush=True)
        return 130
    except Exception as error:
        # The message of an unexpected error could carry content, so only its type is shown.
        print(f"not run: unexpected {type(error).__name__}", flush=True)
        return 1
    return 0


def _interrupt(signal_number: int, frame: object) -> None:
    raise KeyboardInterrupt


if __name__ == "__main__":
    # A closed terminal or a kill must still reach the cleanup.
    for number in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(number, _interrupt)
    sys.exit(main(sys.argv[1:], default_settings()))
