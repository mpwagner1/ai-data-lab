"""Send one pull request of this repository to Codex for a second opinion.

Usage, by the owner only, in a terminal: uv run python scripts/outside_review.py <PR number>
Fails closed: anything that cannot be checked means "not run" and a non-zero exit.
"""

import json
import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from outside_review_codex import (
    check_no_api_credential,
    check_subscription,
    codex_environment,
    judge_answer,
    prove_sandbox,
    review,
)
from outside_review_source import (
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
    run: Runner = subprocess.run
    ask: Callable[[str], str] = input
    is_terminal: Callable[[], bool] = lambda: sys.stdin.isatty() and sys.stdout.isatty()
    now: Callable[[], datetime] = lambda: datetime.now().astimezone()
    timeout: float = REVIEW_TIMEOUT


def default_settings() -> Settings:
    home = Path.home()
    shared = (Path(tempfile.gettempdir()), Path("/tmp"), Path("/var/tmp"), home)
    return Settings(
        root=Path(__file__).resolve().parents[1],
        state=home / ".local" / "state" / "ai-data-lab" / "outside-review",
        codex=shutil.which("codex"),
        environ=dict(os.environ),
        outside=shared,
    )


def parse_number(argv: list[str]) -> int:
    if len(argv) != 1 or not PR_NUMBER.fullmatch(argv[0]):
        raise NotRun("give one pull request number, digits only, and nothing else")
    return int(argv[0])


def confirm_owner(number: int, settings: Settings) -> None:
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
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.chmod(0o700)
    return path


def claim_run(state: Path, day: str) -> None:
    """Take one of today's slots. Creating a file that must not exist is safe for two at once."""
    try:
        runs = private_folder(state / "runs")
        for slot in range(1, DAILY_LIMIT + 1):
            try:
                os.close(
                    os.open(runs / f"{day}.{slot}", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                )
                return
            except FileExistsError:
                continue
    except OSError:
        raise NotRun("the run counter cannot be read or written") from None
    raise NotRun(f"daily limit of {DAILY_LIMIT} runs reached")


def write_private(path: Path, text: str) -> None:
    """Write owner-only, and only ever show a complete file under the final name."""
    partial = path.with_name(path.name + ".partial")
    descriptor = os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        handle.write(text)
    os.replace(partial, path)


def save(settings: Settings, pr: PullRequest, outcome: dict, answer: str | None) -> Path:
    """Save the run record, and the findings when the run counts."""
    folder = private_folder(settings.state / "results")
    moment = settings.now()
    name = f"pr{pr.number}-{pr.head[:12]}-{moment:%Y%m%dT%H%M%S}-{secrets.token_hex(3)}"
    record = {"pr": pr.number, "head": pr.head, "time": moment.isoformat(), **outcome}
    saved = folder / f"{name}.json"
    if answer is not None:
        saved = folder / f"{name}.md"
        write_private(saved, answer)
    write_private(folder / f"{name}.json", json.dumps(record, indent=2) + "\n")
    return saved


def build_prompt(template: str, pr: PullRequest, diff: Diff, marker: str) -> str:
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
        record = save(settings, pr, {"result": "not_run", "reason": reason}, None)
        print(f"record={record}", flush=True)
        raise
    saved = save(settings, pr, {"result": "completed", "verdict": verdict}, answer)
    print(f"result=completed verdict={verdict} findings={saved}", flush=True)


def review_in(settings: Settings, source: Source, number: int, work: Path) -> None:
    template = pinned_prompt(source)
    pr = pull_request(source, number)
    diff = pr_diff(source, pr)
    write_copy(source, tree_entries(source, pr.head), work / "copy")
    if not settings.codex:
        raise NotRun("codex is not installed")
    (work / "out").mkdir(mode=0o700)
    (work / "proof_home").mkdir(mode=0o700)
    env = codex_environment(settings.environ)
    check_subscription(settings.codex, env, work / "out")
    # An empty CODEX_HOME: the proof needs no sign-in and must not depend on the owner's config.
    proof_env = {**env, "CODEX_HOME": str(work / "proof_home")}
    prove_sandbox(settings.codex, work / "copy", proof_env, settings.outside)
    marker = secrets.token_hex(16)
    prompt = build_prompt(template, pr, diff, marker)
    counted_review(settings, settings.codex, pr, work, prompt, marker)


def start(argv: list[str], settings: Settings) -> None:
    number = parse_number(argv)
    confirm_owner(number, settings)
    check_no_api_credential(settings.environ)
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
