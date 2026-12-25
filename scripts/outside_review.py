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

    # In this order: the others import the first.
    _load("outside_review_source")
    _load("outside_review_codex")
    _load("outside_review_store")
else:
    # Imported by a test, which says itself what was loaded.
    KEPT = {}

from outside_review_codex import (
    ANSWER_FILE,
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
from outside_review_store import (
    RunRecord,
    check_result_places,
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


class Stop(Exception):
    """A run that called codex and did not end well. It has been reported; cleanup is left."""

    def __init__(self, code: int) -> None:
        super().__init__()
        self.code = code


@dataclass
class Call:
    """The run's one call to codex, as far as is needed when the run stops."""

    # Set just before codex is called. From then on an answer there is kept.
    answer: Path | None = None
    # Set once the answer is refused, or confirmed as saved.
    release: bool = False
    # What to say about this run's files if the run stops before its own line.
    files: str = ""

    def folder_problem(self, run: RunRecord) -> tuple[str | None, bool]:
        """Look at the results folder, and keep what was found for a later line."""
        problem, interrupted = run.folder_problem()
        self.files = problem or f"do not commit files of this run, named {run.name}.*"
        return problem, interrupted

    def kept(self) -> Path | None:
        """The answer to leave on disk and to name, if there is one."""
        if self.answer is None or self.release or not has_content(self.answer):
            return None
        return self.answer


def say(line: str) -> None:
    """Print a line. A terminal that has gone away must not stop what comes after."""
    with suppress(OSError):
        print(line, flush=True)


def describe(error: BaseException) -> str:
    """The reason to show. The message of an unexpected error could carry content."""
    if isinstance(error, NotRun):
        return str(error)
    if isinstance(error, KeyboardInterrupt):
        return "interrupted"
    return f"unexpected {type(error).__name__}"


def exit_code(error: BaseException) -> int:
    return 130 if isinstance(error, KeyboardInterrupt) else 1


def record_result(run: RunRecord) -> tuple[str, bool]:
    """The result that the record on disk gives, and whether an interrupt cut the read short.

    Never raises: the caller has yet to report.
    """
    try:
        return run.read_result(), False
    except BaseException as error:
        return "unknown", isinstance(error, KeyboardInterrupt)


def failed_call(run: RunRecord, error: BaseException, call: Call, out: Path) -> Stop:
    """Record and report a call that gave no accepted answer."""
    reason = str(error) if isinstance(error, NotRun) else type(error).__name__
    code = exit_code(error)
    try:
        run.save({"result": "not_run", "reason": reason}, None, out, MAX_EVENT_BYTES)
    except KeyboardInterrupt:
        code = 130
    except Exception:
        pass  # The line below says what the record reads.
    notes = {"not_run": "see the record", "sent": 'the record still reads "sent"'}
    result, read_interrupted = record_result(run)
    note = notes.get(result, 'the record may still read "sent"')
    where = f"{note}: record={run.file('.json')}"
    problem, interrupted = call.folder_problem(run)
    if problem is not None:
        where = f"the record is not named; {problem}"
    if read_interrupted or interrupted:
        code = 130
    answer = call.kept()
    if answer is not None:
        where = f"{where}; answer={answer}"
    say(f"not run: {describe(error)}; codex was called; {where}")
    return Stop(code)


def completed(verdict: str) -> dict[str, object]:
    return {"result": "completed", "verdict": verdict}


def saved_as_meant(run: RunRecord, verdict: str, answer: str) -> bool:
    """Whether the findings and the final record are, byte for byte, what was to be written."""
    record = encode_record(run.facts, completed(verdict))
    return run.holds(".md", answer.encode("utf-8")) and run.holds(".json", record)


def after_answer(
    run: RunRecord, error: BaseException, call: Call, answer: str | None, verdict: str | None
) -> Stop:
    """Report what became of an answer when something went wrong after codex gave it."""
    code = exit_code(error)
    written = verdict is not None and answer is not None and saved_as_meant(run, verdict, answer)
    folder, interrupted = call.folder_problem(run)
    if interrupted:
        code = 130
    if written and folder is None:
        say(f"result=completed verdict={verdict} findings={run.file('.md')}")
        call.release = True
        return Stop(code)
    problem = "its result could not be saved"
    if written:
        problem = "its result, though written, is not confirmed"
    if verdict is None:
        problem = "the answer was not checked"
    if folder is not None:
        problem = f"{problem}; {folder}"
    say(with_answer(f"codex was called, but {problem}", call))
    return Stop(code)


def with_answer(line: str, call: Call) -> str:
    """The line, with the advice to move the answer if one is kept."""
    answer = call.kept()
    if answer is None:
        return line
    return f"{line}; a temporary folder can be cleared, so move the answer: answer={answer}"


def has_content(path: Path) -> bool:
    """Whether there is, or for all that can be told may be, something in this file."""
    try:
        return path.stat().st_size > 0
    except FileNotFoundError:
        return False
    except OSError:
        return True


def keep_only(work: Path, answer: Path) -> None:
    """Remove everything in the work folder but the answer file, which is left owner-only."""
    with suppress(OSError):
        answer.chmod(0o600)
    for folder in (work, answer.parent):
        for entry in folder.iterdir():
            if entry in (answer, answer.parent):
                continue
            if entry.is_dir() and not entry.is_symlink():
                shutil.rmtree(entry, ignore_errors=True)
                continue
            with suppress(OSError):
                entry.unlink()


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
    unchecked = "the results folder was not checked, so do not commit files of this run"
    call.files = f"{unchecked}, named {run.name}.*"
    call.answer = answer_file
    try:
        answer = review(codex, work / "copy", work / "out", env, prompt, settings.timeout)
        verdict = judge_answer(answer, pr.head, marker)
        saved = run.save(completed(verdict), answer, work / "out", MAX_EVENT_BYTES)
        say(f"result=completed verdict={verdict} findings={saved}")
        call.release = True
    except BaseException as error:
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


def report(error: BaseException, call: Call) -> int:
    """Print why the run stopped, where nothing nearer to the fault has."""
    if call.answer is None:
        say(f"not run: {describe(error)}")
        return exit_code(error)
    line = f"codex was called, then the run stopped: {describe(error)}; {call.files}"
    say(with_answer(line, call))
    return exit_code(error)


def clean_up(work: Path, keep: Path | None, code: int) -> int:
    """Remove the work folder, all but an answer to keep. Return the run's exit code."""
    try:
        # Only the folder that start() made.
        if keep is None:
            shutil.rmtree(work)
        else:
            keep_only(work, keep)
    except (Exception, KeyboardInterrupt) as error:
        undone = "removed" if keep is None else "emptied"
        say(f"the work folder could not be {undone}: {work}")
        return 130 if isinstance(error, KeyboardInterrupt) else code
    return code


def start(argv: list[str], settings: Settings, call: Call) -> int:
    """Every check in order, then one review in a temporary folder that is removed.

    The folder stays, with only the answer in it, when an answer could not be checked or saved.
    """
    number = parse_number(argv)
    confirm_owner(number, settings)
    check_no_api_credential(settings.environ)
    check_no_global_instructions(settings.environ)
    check_result_places(settings.state, settings.root)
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
        code = clean_up(work, call.kept(), code)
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
