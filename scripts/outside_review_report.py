"""What a run says about its outcome, and what it leaves of its work folder.

Used by outside_review.py. The message of an unexpected error is never printed: it could carry
content.
"""

import os
import shutil
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path

from outside_review_codex import MAX_EVENT_BYTES
from outside_review_source import NotRun
from outside_review_store import RunRecord, encode_record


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
    # Cleared if the program could not be started after all.
    started: bool = True
    # The findings file, set just before the success line is printed.
    saved: Path | None = None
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
        if self.answer is None or self.release or self.saved or not has_content(self.answer):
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
    called = "codex was called; " if call.started else ""
    say(f"not run: {describe(error)}; {called}{where}")
    return Stop(code)


def completed(verdict: str) -> dict[str, object]:
    return {"result": "completed", "verdict": verdict}


def saved_as_meant(run: RunRecord, verdict: str, answer: str) -> bool:
    """Whether the findings and the final record are, byte for byte, what was to be written."""
    record = encode_record(run.facts, completed(verdict))
    return run.holds(".md", answer.encode("utf-8")) and run.holds(".json", record)


def succeeded(call: Call, verdict: str, findings: Path) -> None:
    """Print the success line. Nothing printed later may take it back."""
    # Marked first: an interrupt can come as soon as the line is out.
    call.saved = findings
    say(f"result=completed verdict={verdict} findings={findings}")
    call.release = True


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
        succeeded(call, verdict, run.file(".md"))
        return Stop(code)
    problem = "its result could not be saved"
    if written:
        problem = "its result, though written, is not confirmed"
    if verdict is None:
        problem = "the answer was not checked"
    if folder is not None:
        problem = f"{problem}; {folder}"
    elif answer is not None and run.holds(".md", answer.encode("utf-8")):
        problem = f"{problem}; the findings themselves were saved: findings={run.file('.md')}"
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
        # Follows no link, and does not wait on a pipe.
        descriptor = os.open(answer, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            os.fchmod(descriptor, 0o600)
        finally:
            os.close(descriptor)
    for folder in (work, answer.parent):
        for entry in folder.iterdir():
            if entry in (answer, answer.parent):
                continue
            if entry.is_dir() and not entry.is_symlink():
                shutil.rmtree(entry, ignore_errors=True)
                continue
            with suppress(OSError):
                entry.unlink()


def report(error: BaseException, call: Call) -> int:
    """Print why the run stopped, where nothing nearer to the fault has."""
    if call.saved:
        # The result has been reported; this only says where it is, in case that line was cut.
        say(f"{describe(error)} after the result was saved: findings={call.saved}")
        return exit_code(error)
    if call.answer is None:
        say(f"not run: {describe(error)}")
        return exit_code(error)
    what = "codex was called" if call.started else "not run: codex could not start"
    say(with_answer(f"{what}, then the run stopped: {describe(error)}; {call.files}", call))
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
