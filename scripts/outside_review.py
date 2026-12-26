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

    # In this order: each imports only earlier ones.
    _load("outside_review_source")
    _load("outside_review_codex")
    _load("outside_review_store")
    _load("outside_review_report")
else:
    # Imported by a test, which says itself what was loaded.
    KEPT = {}

from outside_review_codex import (
    ANSWER_FILE,
    MAX_EVENT_BYTES,
    NotStarted,
    check_no_api_credential,
    check_no_global_instructions,
    check_subscription,
    check_version,
    codex_environment,
    judge_answer,
    prove_sandbox,
    review,
)
from outside_review_report import (
    Call,
    Stop,
    after_answer,
    clean_up,
    completed,
    failed_call,
    has_content,
    report,
    succeeded,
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
from outside_review_store import (
    RunRecord,
    check_state_folder,
    create_record,
    encode_record,
    results_folder,
)

PR_NUMBER = re.compile(r"[1-9][0-9]{0,6}")
PLACEHOLDER = re.compile(r"\{\{(HEAD|BASE|MARKER|OMITTED|DIFF)\}\}")
REVIEW_TIMEOUT = 900
# The files one run can leave in the results folder, all under one name.
RUN_ENDINGS = (".json", ".md", ".events.jsonl", ".stderr.txt")
NAME_ATTEMPTS = 5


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


def reserve_record(settings: Settings, pr: PullRequest) -> RunRecord:
    """Record as "sent", under a name no other run has, a call that is about to be made.

    The run that is returned holds the results folder open until the process ends.
    """
    moment = settings.now()
    facts = {"pr": pr.number, "head": pr.head, "time": moment.isoformat()}
    stem = f"pr{pr.number}-{pr.head[:12]}-{moment:%Y%m%dT%H%M%S}"
    try:
        folder = results_folder(settings.state, settings.root)
        reserved = False
        try:
            for _ in range(NAME_ATTEMPTS):
                name = f"{stem}-{secrets.token_hex(3)}"
                run = RunRecord(settings.state, settings.root, name, facts, folder)
                if any(run.taken(ending) for ending in RUN_ENDINGS):
                    continue
                with suppress(FileExistsError):
                    record = encode_record(facts, {"result": "sent"})
                    create_record(run.named(".json"), record, folder)
                    run.confirm_or_remove_record()
                    reserved = True
                    return run
        finally:
            if not reserved:
                os.close(folder)
    except OSError:
        raise NotRun("the run record cannot be stored in the results folder") from None
    raise NotRun("no unused name for the run record")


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


def recorded_review(
    settings: Settings,
    codex: str,
    pr: PullRequest,
    work: Path,
    prompt: str,
    marker: str,
    call: Call,
) -> None:
    """Call Codex once and record the result either way."""
    env = codex_environment(settings.environ)
    answer_file = work / "out" / ANSWER_FILE
    answer: str | None = None
    verdict: str | None = None
    run = reserve_record(settings, pr)
    call.files = f"do not commit files of this run, named {run.name}.*"
    call.answer = answer_file
    try:
        answer = review(codex, work / "copy", work / "out", env, prompt, settings.timeout)
        verdict = judge_answer(answer, pr.head, marker)
        saved = run.save(completed(verdict), answer, work / "out", MAX_EVENT_BYTES)
        succeeded(call, verdict, saved)
    except BaseException as error:
        if call.saved:
            raise
        if isinstance(error, NotStarted):
            call.started = False
        # NotRun means that the answer was refused.
        if isinstance(error, NotRun):
            call.release = True
        # An interrupt can come after codex wrote its answer and before review() returned it.
        cut_off = isinstance(error, KeyboardInterrupt) and has_content(answer_file)
        if isinstance(error, NotRun) or (answer is None and not cut_off):
            raise failed_call(run, error, call, work / "out") from None
        raise after_answer(run, error, call, answer, verdict) from None


def review_in(settings: Settings, source: Source, number: int, work: Path, call: Call) -> None:
    """Check everything that needs the temporary folder, then call Codex."""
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
    recorded_review(settings, settings.codex, pr, work, prompt, marker, call)


def start(argv: list[str], settings: Settings, call: Call) -> int:
    """Every check in order, then one review in a temporary folder that is removed.

    The folder stays, with only the answer in it, when an answer could not be checked or saved.
    """
    number = parse_number(argv)
    confirm_owner(number, settings)
    check_no_api_credential(settings.environ)
    check_no_global_instructions(settings.environ)
    check_state_folder(settings.state, settings.root)
    source = Source(settings.root, settings.environ, settings.run)
    check_origin(source)
    # Resolved, because the sandbox rules name real paths.
    work = Path(tempfile.mkdtemp(prefix="outside-review-")).resolve()
    code = 0
    try:
        review_in(settings, source, number, work, call)
    except Stop as stop:
        code = stop.code
    except BaseException as error:
        # Reported before the cleanup, so that a cleanup that fails cannot replace it.
        code = report(error, call)
    finally:
        try:
            keep = call.kept()
        except KeyboardInterrupt:
            # Asked again, so that the folder is still cleaned. A further one can get past.
            code, keep = 130, call.kept()
        code = clean_up(work, keep, code)
    return code


def main(argv: list[str], settings: Settings) -> int:
    """Run once, print why if the review did not happen, and return the exit code."""
    call = Call()
    try:
        return start(argv, settings, call)
    except BaseException as error:
        return report(error, call)


def _interrupt(signal_number: int, frame: object) -> None:
    raise KeyboardInterrupt


if __name__ == "__main__":
    # A closed terminal or a kill must still reach the cleanup.
    for number in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(number, _interrupt)
    sys.exit(main(sys.argv[1:], default_settings()))
