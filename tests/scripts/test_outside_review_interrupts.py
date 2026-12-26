"""Interrupts around the report, and which answers are kept. Stand-in codex only."""

import re
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from test_outside_review import (
    ANSWER,
    Make,
    after_the_call,
    at_the_save_of,
    break_results_after_the_call,
    raising,
    record,
    replace_results,
    results,
    words,
)
from test_outside_review_answer import (
    assert_answer_named,
    fail_one_read,
    fallback_line,
    interrupt_once,
    interrupt_the_print,
)
from test_outside_review_placement import run_name

import outside_review
import outside_review_report
import outside_review_store
from outside_review import main

# A success that is reported stays the only report.


def assert_reported_once(settings: Any, out: str, repo: Any) -> None:
    lines = out.splitlines()
    success = [number for number, line in enumerate(lines) if "result=completed" in line]
    assert len(success) == 1, f"the result is not reported exactly once: {out!r}"
    later = words("\n".join(lines[success[0] + 1 :]))
    for claim in ("not run", "run stopped", "not checked", "could not be saved", "not confirmed"):
        assert claim not in later, f"a later line takes the result back: {out!r}"
    assert "not run" not in words(out)
    [findings] = results(settings, "*.md")
    assert findings.read_text() == ANSWER.replace("{head}", repo.head)
    assert record(settings)["result"] == "completed"


def reach_the_success_line(monkeypatch: pytest.MonkeyPatch, line: str) -> None:
    """For the line of after_answer, fail once the final record has its name."""
    if line != "after an error":
        return
    after_the_call(
        monkeypatch,
        lambda: at_the_save_of(
            monkeypatch, ".json", lambda: None, after=True, failure=RuntimeError()
        ),
    )


LINES = pytest.mark.parametrize("line", ["plain success", "after an error"])


@LINES
def test_an_interrupt_right_after_the_success_line_is_printed_reports_it_once(
    make_settings: Make,
    codex: Any,
    repo: Any,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    line: str,
) -> None:
    codex.behave(answer=ANSWER)
    settings = make_settings()
    reach_the_success_line(monkeypatch, line)
    done = interrupt_the_print(monkeypatch, "result=completed", "after")

    code = main(["7"], settings)

    assert done == [True]  # The interrupt did happen.
    assert_reported_once(settings, capsys.readouterr().out, repo)
    assert code == 130


def interrupt_at_the_release(monkeypatch: pytest.MonkeyPatch, when: str) -> list[bool]:
    """Interrupt once, just before or just after the answer is marked as no longer needed."""
    done: list[bool] = []

    def setting(call: Any, name: str, value: object) -> None:
        hit = name == "release" and value is True and not done
        if not hit or when == "after":
            object.__setattr__(call, name, value)
        if hit:
            done.append(True)
            raise KeyboardInterrupt

    monkeypatch.setattr(outside_review_report.Call, "__setattr__", setting)
    return done


@LINES
@pytest.mark.parametrize("when", ["before", "after"])
def test_an_interrupt_between_the_success_line_and_the_end_of_the_review_reports_it_once(
    make_settings: Make,
    codex: Any,
    repo: Any,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    line: str,
    when: str,
) -> None:
    codex.behave(answer=ANSWER)
    settings = make_settings()
    reach_the_success_line(monkeypatch, line)
    done = interrupt_at_the_release(monkeypatch, when)

    code = main(["7"], settings)

    assert done == [True]  # The interrupt did happen.
    assert_reported_once(settings, capsys.readouterr().out, repo)
    assert code == 130


@pytest.mark.parametrize("moment", ["recorded_review", "review_in", "the look at what to keep"])
def test_an_interrupt_after_the_review_returned_and_before_the_cleanup_reports_it_once(
    make_settings: Make,
    codex: Any,
    repo: Any,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    moment: str,
) -> None:
    codex.behave(answer=ANSWER)
    settings = make_settings()
    name = "review_in" if moment == "the look at what to keep" else moment
    real = getattr(outside_review, name)
    done: list[bool] = []

    def returned(*args: Any) -> None:
        real(*args)
        done.append(True)
        if moment == "the look at what to keep":
            interrupt_once(monkeypatch, outside_review_report.Call, "kept")
            return
        raise KeyboardInterrupt

    monkeypatch.setattr(outside_review, name, returned)

    code = main(["7"], settings)

    assert done == [True]  # The review did return.
    assert_reported_once(settings, capsys.readouterr().out, repo)
    assert code == 130


# A second interrupt while the first is handled.

REPORT = outside_review_report
RECORD = outside_review_store.RunRecord
CALL = outside_review_report.Call
ALWAYS = [
    (outside_review, "has_content"),
    (REPORT, "exit_code"),
    (REPORT, "has_content"),
    (REPORT, "with_answer"),
    (REPORT, "say"),
    (RECORD, "folder_problem"),
    (RECORD, "confirm_folder"),
    (CALL, "kept"),
    (shutil, "rmtree"),
]
# Reached only once there is a verdict.
ONCE_JUDGED = [(REPORT, "saved_as_meant"), (REPORT, "encode_record"), (RECORD, "holds")]
SECONDS = [("while judged", owner, name) for owner, name in ALWAYS]
SECONDS += [("while saved", owner, name) for owner, name in [*ALWAYS[1:], *ONCE_JUDGED]]


def label(value: object) -> str | None:
    return None if isinstance(value, str) else getattr(value, "__name__", None)


@pytest.mark.parametrize(("first", "owner", "name"), SECONDS, ids=label)
def test_a_second_interrupt_at_any_moment_keeps_and_names_the_answer(
    make_settings: Make,
    codex: Any,
    repo: Any,
    work_parent: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    first: str,
    owner: Any,
    name: str,
) -> None:
    codex.behave(answer=ANSWER)
    settings = make_settings()
    seconds: list[list[bool]] = []

    def arm() -> None:
        seconds.append(interrupt_once(monkeypatch, owner, name))

    if first == "while judged":

        def judging(*args: Any) -> str:
            arm()
            raise KeyboardInterrupt

        monkeypatch.setattr(outside_review, "judge_answer", judging)
    else:
        after_the_call(
            monkeypatch,
            lambda: at_the_save_of(monkeypatch, ".md", arm, failure=KeyboardInterrupt()),
        )

    assert main(["7"], settings) == 130

    assert seconds == [[True]]  # The second interrupt did happen.
    out = capsys.readouterr().out
    assert "not run" not in words(out)
    assert_answer_named(out, repo, work_parent)


def interrupt_then(
    monkeypatch: pytest.MonkeyPatch, owner: Any, name: str, then: Callable[[], None]
) -> list[bool]:
    """Interrupt the next call of this function, after calling `then`."""
    real = getattr(owner, name)
    done: list[bool] = []

    def interrupted(*args: Any, **kwargs: Any) -> Any:
        if done:
            return real(*args, **kwargs)
        done.append(True)
        then()
        raise KeyboardInterrupt

    monkeypatch.setattr(owner, name, interrupted)
    return done


IN_A_FAILED_CALL = [
    (REPORT, "exit_code"),
    (REPORT, "record_result"),
    (RECORD, "folder_problem"),
    (REPORT, "say"),
]


@pytest.mark.parametrize("second", ["kept", "has_content", "with_answer"])
@pytest.mark.parametrize(("owner", "name"), IN_A_FAILED_CALL, ids=label)
def test_two_interrupts_while_a_failed_call_is_reported_keep_and_name_the_answer(
    make_settings: Make,
    codex: Any,
    repo: Any,
    work_parent: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    owner: Any,
    name: str,
    second: str,
) -> None:
    codex.behave(answer=ANSWER)
    settings = make_settings()
    # The answer is kept here because the event log cannot be read.
    unread = fail_one_read(monkeypatch, "events.jsonl")
    firsts: list[list[bool]] = []
    seconds: list[list[bool]] = []
    target = CALL if second == "kept" else REPORT

    def again() -> None:
        seconds.append(interrupt_once(monkeypatch, target, second))

    after_the_call(
        monkeypatch, lambda: firsts.append(interrupt_then(monkeypatch, owner, name, again))
    )

    assert main(["7"], settings) == 130

    assert unread == [True] and firsts == [[True]] and seconds == [[True]]
    out = capsys.readouterr().out
    assert "not run: interrupted" not in out.splitlines()
    assert_answer_named(out, repo, work_parent)


@pytest.mark.parametrize(("owner", "name"), [*IN_A_FAILED_CALL, (CALL, "kept")], ids=label)
def test_a_second_interrupt_after_one_that_cut_the_call_still_says_codex_was_called(
    make_settings: Make,
    codex: Any,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    owner: Any,
    name: str,
) -> None:
    codex.behave(answer=None)
    settings = make_settings()
    seconds: list[list[bool]] = []

    def cut_off(*args: Any) -> None:
        seconds.append(interrupt_once(monkeypatch, owner, name))
        raise KeyboardInterrupt

    monkeypatch.setattr("outside_review_codex._events", cut_off)

    assert main(["7"], settings) == 130

    assert seconds == [[True]]  # The second interrupt did happen.
    out = capsys.readouterr().out
    assert "codex was called" in out.lower()
    assert "not run: interrupted" not in out.splitlines()


# Which answers that codex wrote are kept, and which are removed.


@pytest.mark.parametrize("code", [0, 2], ids=["events", "error output"])
def test_a_log_over_the_size_limit_is_not_run_and_removes_the_answer(
    make_settings: Make,
    codex: Any,
    work_parent: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    code: int,
) -> None:
    codex.behave(answer=ANSWER, code=code, stderr="x" * 2000)
    settings = make_settings()
    # The events of the stand-in are under 1000 bytes and its error output is over.
    limit = 10 if code == 0 else 1000
    monkeypatch.setattr("outside_review_codex.MAX_EVENT_BYTES", limit)

    assert main(["7"], settings) == 1

    out = capsys.readouterr().out
    wanted = "events" if code == 0 else "error output"
    assert f"not run: {wanted} is over the size limit" in out
    assert "answer=" not in out
    assert results(settings, "*.md") == []
    assert list(work_parent.iterdir()) == []


def test_a_timeout_after_the_answer_was_written_removes_it(
    make_settings: Make,
    work_parent: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real = subprocess.Popen.communicate
    written: list[bool] = []

    def communicate(process: Any, *args: Any, **kwargs: Any) -> Any:
        result = real(process, *args, **kwargs)
        if "exec" not in process.args:
            return result
        written.append(Path(process.args[process.args.index("-o") + 1]).is_file())
        raise subprocess.TimeoutExpired(process.args, 1)

    monkeypatch.setattr(subprocess.Popen, "communicate", communicate)
    settings = make_settings()

    assert main(["7"], settings) == 1

    out = capsys.readouterr().out
    assert written == [True]
    assert "not run: timeout" in out
    assert "answer=" not in out
    assert list(work_parent.iterdir()) == []


# A save saw that the results folder was moved: no later line may say it was not checked.

FAILED = {"code": 1}
ANSWERED = {"answer": ANSWER}
# Between the save that noticed and the report's own look at the folder.
BEFORE_THE_LOOK = [
    (ANSWERED, outside_review, "after_answer"),
    (ANSWERED, REPORT, "exit_code"),
    (ANSWERED, REPORT, "saved_as_meant"),
    (FAILED, REPORT, "record_result"),
]
INSIDE_THE_LOOK = "as the look returns"


def interrupt_as_the_look_returns(monkeypatch: pytest.MonkeyPatch) -> list[bool]:
    """Interrupt once, after the folder was looked at and before the finding is stored."""
    real = RECORD.folder_problem
    done: list[bool] = []

    def looked(run: Any) -> tuple[str | None, bool]:
        found = real(run)
        if done:
            return found
        done.append(True)
        raise KeyboardInterrupt

    monkeypatch.setattr(RECORD, "folder_problem", looked)
    return done


@pytest.mark.parametrize(
    ("behaviour", "owner", "name"),
    [
        *BEFORE_THE_LOOK,
        (ANSWERED, None, INSIDE_THE_LOOK),
        (FAILED, None, INSIDE_THE_LOOK),
    ],
    ids=[
        "answer, entering the report",
        "answer, first step of the report",
        "answer, comparing the files",
        "failed call, reading the record",
        "answer, as the look returns",
        "failed call, as the look returns",
    ],
)
def test_the_fallback_line_does_not_say_a_folder_seen_to_be_moved_was_not_checked(
    make_settings: Make,
    codex: Any,
    repo: Any,
    work_parent: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    behaviour: dict[str, Any],
    owner: Any,
    name: str,
) -> None:
    codex.behave(**behaviour)
    settings = make_settings()
    moved = repo.root / "moved"
    stopped: list[list[bool]] = []

    def move() -> None:
        replace_results(settings, None, moved)
        if name == INSIDE_THE_LOOK:
            stopped.append(interrupt_as_the_look_returns(monkeypatch))
        else:
            stopped.append(interrupt_once(monkeypatch, owner, name))

    after_the_call(monkeypatch, move)

    assert main(["7"], settings) == 130

    out = capsys.readouterr().out
    assert stopped == [[True]]  # The interrupt did happen.
    line = fallback_line(out)
    assert f"{run_name(moved)}.*" in line
    assert "do not commit" in line
    if behaviour == ANSWERED:
        assert_answer_named(out, repo, work_parent)
    assert re.search(r"not (been )?checked", line) is None, line


def test_guard_the_answer_stays_when_a_save_fails_and_the_report_is_interrupted(
    make_settings: Make,
    codex: Any,
    repo: Any,
    work_parent: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    codex.behave(answer=ANSWER)
    settings = make_settings()
    break_results_after_the_call(monkeypatch, settings, (".md",))
    monkeypatch.setattr(outside_review_report, "saved_as_meant", raising(KeyboardInterrupt()))

    assert main(["7"], settings) == 130

    assert_answer_named(capsys.readouterr().out, repo, work_parent)


def test_an_interrupt_before_the_release_of_a_saved_result_leaves_no_work_folder(
    make_settings: Make,
    codex: Any,
    work_parent: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    codex.behave(answer=ANSWER)
    done = interrupt_at_the_release(monkeypatch, "before")

    assert main(["7"], make_settings()) == 130

    assert done == [True]  # The interrupt did happen.
    assert list(work_parent.iterdir()) == []
