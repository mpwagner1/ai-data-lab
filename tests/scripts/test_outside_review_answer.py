"""The answer and the report survive errors and interrupts after the call. Stand-in codex only."""

import builtins
import errno
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from test_outside_review import (
    ANSWER,
    Make,
    after_the_call,
    break_results_after_the_call,
    holding,
    raising,
    replace_results,
    words,
)

import outside_review
import outside_review_report
from outside_review import main


def assert_answer_named(out: str, repo: Any, work_parent: Path) -> None:
    text = ANSWER.replace("{head}", repo.head)
    kept = [path for path in holding(out, text) if path.is_relative_to(work_parent.resolve())]
    assert kept, f"no named path holds the answer: {out!r}"
    assert f"answer={kept[0]}" in out
    assert "codex was called" in out.lower()
    assert "result=completed" not in out
    assert "SECRET-FINDING-TEXT" not in out


def interrupt_once(monkeypatch: pytest.MonkeyPatch, module: Any, name: str) -> list[bool]:
    """Make the next call of this function, as `module` looks it up, raise KeyboardInterrupt."""
    real = getattr(module, name)
    done: list[bool] = []

    def interrupted(*args: Any, **kwargs: Any) -> Any:
        if not done:
            done.append(True)
            raise KeyboardInterrupt
        return real(*args, **kwargs)

    monkeypatch.setattr(module, name, interrupted)
    return done


def interrupt_the_print(monkeypatch: pytest.MonkeyPatch, wanted: str, when: str) -> list[bool]:
    """Interrupt once, before or after the first line holding `wanted` is written."""
    real = builtins.print
    done: list[bool] = []

    def printing(*args: Any, **kwargs: Any) -> None:
        if done or wanted not in str(args[0]):
            real(*args, **kwargs)
            return
        done.append(True)
        if when == "after":
            real(*args, **kwargs)
        raise KeyboardInterrupt

    monkeypatch.setattr(builtins, "print", printing)
    return done


@pytest.mark.parametrize(
    ("module", "second"),
    [(outside_review_report, "exit_code"), (outside_review, "has_content")],
    ids=["exit_code", "has_content"],
)
def test_a_second_interrupt_keeps_and_names_the_answer(
    make_settings: Make,
    codex: Any,
    repo: Any,
    work_parent: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    module: Any,
    second: str,
) -> None:
    codex.behave(answer=ANSWER)
    settings = make_settings()
    first: list[bool] = []
    seconds: list[list[bool]] = []

    def judging(*args: Any) -> str:
        first.append(True)
        seconds.append(interrupt_once(monkeypatch, module, second))
        raise KeyboardInterrupt

    monkeypatch.setattr(outside_review, "judge_answer", judging)

    assert main(["7"], settings) == 130

    assert first == [True] and seconds == [[True]]  # Both interrupts did happen.
    out = capsys.readouterr().out
    assert "not run" not in words(out)
    assert_answer_named(out, repo, work_parent)


@pytest.mark.parametrize("when", ["before", "after"])
def test_an_interrupt_while_the_answer_line_is_printed_keeps_the_answer(
    make_settings: Make,
    codex: Any,
    repo: Any,
    work_parent: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    when: str,
) -> None:
    codex.behave(answer=ANSWER)
    settings = make_settings()
    done: list[list[bool]] = []

    def arm() -> None:
        replace_results(settings, None)
        done.append(interrupt_the_print(monkeypatch, "answer=", when))

    after_the_call(monkeypatch, arm)

    assert main(["7"], settings) == 130

    assert done == [[True]]  # The interrupt did happen.
    out = capsys.readouterr().out
    assert "not run" not in words(out)
    assert_answer_named(out, repo, work_parent)


def fail_one_read(monkeypatch: pytest.MonkeyPatch, name: str) -> list[bool]:
    """Make the first binary read of the file with this name fail with an I/O error."""
    real = Path.open
    done: list[bool] = []

    def opening(path: Path, mode: str = "r", *args: Any, **kwargs: Any) -> Any:
        if not done and path.name == name and mode == "rb":
            done.append(True)
            raise OSError(errno.EIO, "io")
        return real(path, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", opening)
    return done


@pytest.mark.parametrize("unreadable", ["events.jsonl", "answer.md"])
def test_an_answer_written_before_a_read_fails_is_kept_and_named(
    make_settings: Make,
    codex: Any,
    repo: Any,
    work_parent: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    unreadable: str,
) -> None:
    codex.behave(answer=ANSWER)
    settings = make_settings()
    done = fail_one_read(monkeypatch, unreadable)

    assert main(["7"], settings) == 1

    assert done == [True] and len(codex.calls("exec")) == 1
    assert_answer_named(capsys.readouterr().out, repo, work_parent)


def test_guard_no_answer_is_named_when_a_read_fails_and_there_is_none(
    make_settings: Make,
    codex: Any,
    work_parent: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    codex.behave(answer=None)
    settings = make_settings()
    done = fail_one_read(monkeypatch, "events.jsonl")

    assert main(["7"], settings) == 1

    out = capsys.readouterr().out
    assert done == [True]
    assert "codex was called" in out
    assert "answer=" not in out
    assert list(work_parent.iterdir()) == []


@pytest.mark.parametrize("moment", ["on entry", "before the line", "after the line"])
def test_an_interrupt_while_a_failed_call_is_reported_still_says_codex_was_called(
    make_settings: Make,
    codex: Any,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    moment: str,
) -> None:
    codex.behave(code=1)
    settings = make_settings()
    done: list[list[bool]] = []

    def arm() -> None:
        if moment == "on entry":
            done.append(interrupt_once(monkeypatch, outside_review_report, "exit_code"))
            return
        done.append(interrupt_the_print(monkeypatch, "codex was called", moment.split()[0]))

    after_the_call(monkeypatch, arm)

    assert main(["7"], settings) == 130

    out = capsys.readouterr().out
    assert done == [[True]]  # The interrupt did happen.
    assert "codex was called" in out.lower()
    assert "not run: interrupted" not in out.splitlines()
    assert "answer=" not in out  # Refused: codex ended with an error.


def fail_every_close_of(
    monkeypatch: pytest.MonkeyPatch, folder: Path, error: BaseException
) -> Callable[[], None]:
    """From now on, closing a handle to `folder` closes it and then raises.

    Returns a check that this is so: a run that never closes the folder never meets it.
    """
    real = os.close
    target = os.stat(folder)

    def closing(descriptor: int) -> None:
        try:
            wanted = os.path.samestat(os.fstat(descriptor), target)
        except OSError:
            wanted = False
        real(descriptor)
        if wanted:
            raise error

    monkeypatch.setattr(os, "close", closing)

    def check() -> None:
        with pytest.raises(type(error)):
            os.close(os.open(folder, os.O_RDONLY | os.O_DIRECTORY))

    return check


CLOSE_ERRORS = [KeyboardInterrupt(), OSError(errno.EIO, "io")]


@pytest.mark.parametrize("error", CLOSE_ERRORS, ids=["interrupt", "os error"])
def test_a_good_run_stays_completed_when_closing_the_results_folder_would_raise(
    make_settings: Make,
    codex: Any,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    error: BaseException,
) -> None:
    codex.behave(answer=ANSWER)
    settings = make_settings()
    checks: list[Callable[[], None]] = []
    folder = settings.state / "results"
    after_the_call(
        monkeypatch, lambda: checks.append(fail_every_close_of(monkeypatch, folder, error))
    )

    code = main(["7"], settings)

    out = capsys.readouterr().out
    [check] = checks
    check()  # The trap was set.
    assert code == 0
    assert "result=completed" in out
    assert "not run" not in words(out)


@pytest.mark.parametrize("error", CLOSE_ERRORS, ids=["interrupt", "os error"])
def test_an_unsaved_answer_is_named_when_closing_the_results_folder_would_raise(
    make_settings: Make,
    codex: Any,
    repo: Any,
    work_parent: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    error: BaseException,
) -> None:
    codex.behave(answer=ANSWER)
    settings = make_settings()
    checks: list[Callable[[], None]] = []
    folder = settings.state / "results"
    break_results_after_the_call(monkeypatch, settings, (".md",))
    after_the_call(
        monkeypatch, lambda: checks.append(fail_every_close_of(monkeypatch, folder, error))
    )

    main(["7"], settings)

    out = capsys.readouterr().out
    [check] = checks
    check()  # The trap was set.
    assert "not run" not in words(out)
    assert_answer_named(out, repo, work_parent)


def test_guard_the_answer_of_a_refused_run_is_not_named(
    make_settings: Make,
    codex: Any,
    work_parent: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    codex.behave(answer="All fine.")
    settings = make_settings()
    after_the_call(
        monkeypatch,
        lambda: monkeypatch.setattr(
            outside_review.RunRecord, "write", raising(OSError(errno.EIO, "io"))
        ),
    )

    assert main(["7"], settings) == 1

    out = capsys.readouterr().out
    assert "codex was called" in out
    assert "answer=" not in out
    assert list(work_parent.iterdir()) == []


def test_an_answer_that_cannot_be_looked_at_is_kept_and_named(
    make_settings: Make,
    codex: Any,
    repo: Any,
    work_parent: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    codex.behave(answer=ANSWER)
    settings = make_settings()
    real = Path.stat
    broken: list[bool] = []

    def failing(path: Path, *args: Any, **kwargs: Any) -> os.stat_result:
        if broken and path.name == "answer.md":
            raise OSError(errno.EIO, "io")
        return real(path, *args, **kwargs)

    def judging(*args: Any) -> str:
        broken.append(True)
        raise KeyboardInterrupt

    monkeypatch.setattr(Path, "stat", failing)
    monkeypatch.setattr(outside_review, "judge_answer", judging)

    assert main(["7"], settings) == 130

    broken.clear()  # The test itself has to look at the file.
    assert_answer_named(capsys.readouterr().out, repo, work_parent)


@pytest.mark.parametrize(
    ("error", "code"),
    [(KeyboardInterrupt(), 130), (RuntimeError(), 1)],
    ids=["interrupt", "error"],
)
def test_an_empty_answer_that_is_not_kept_is_not_named(
    make_settings: Make,
    codex: Any,
    work_parent: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    error: BaseException,
    code: int,
) -> None:
    codex.behave(answer="")
    settings = make_settings()
    judged: list[str] = []

    def judging(answer: str, *args: Any) -> str:
        judged.append(answer)
        raise error

    monkeypatch.setattr(outside_review, "judge_answer", judging)

    assert main(["7"], settings) == code

    out = capsys.readouterr().out
    assert judged == [""]  # The empty answer did reach the check, and the check did fail.
    assert list(work_parent.iterdir()) == []  # No answer is kept.
    assert "codex was called" in out
    assert "answer=" not in out
    assert "move the answer" not in out


# The line that is printed where the run stopped before its own line was.
FALLBACK = "codex was called, then the run stopped: "
STOPS = {"interrupt": (KeyboardInterrupt, 130), "error": (RuntimeError, 1)}


def stop_the_print(
    monkeypatch: pytest.MonkeyPatch, wanted: str, error: type[BaseException]
) -> list[str]:
    """Raise once, in place of printing the first line that holds `wanted`."""
    real = builtins.print
    stopped: list[str] = []

    def printing(*args: Any, **kwargs: Any) -> None:
        if not stopped and wanted in str(args[0]):
            stopped.append(str(args[0]))
            raise error
        real(*args, **kwargs)

    monkeypatch.setattr(builtins, "print", printing)
    return stopped


def stop_on_entry(monkeypatch: pytest.MonkeyPatch, error: type[BaseException]) -> list[bool]:
    """Raise once from the first thing that a report after the call does."""
    real = outside_review_report.exit_code
    stopped: list[bool] = []

    def stopping(cause: BaseException) -> int:
        if not stopped:
            stopped.append(True)
            raise error
        return real(cause)

    monkeypatch.setattr(outside_review_report, "exit_code", stopping)
    return stopped


def fallback_line(out: str) -> str:
    [line] = [line for line in out.splitlines() if line.startswith(FALLBACK)]
    return line


def test_guard_the_fallback_line_says_not_to_commit(
    make_settings: Make,
    codex: Any,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    codex.behave(code=1)
    settings = make_settings()
    stopped: list[list[bool]] = []
    after_the_call(
        monkeypatch, lambda: stopped.append(stop_on_entry(monkeypatch, KeyboardInterrupt))
    )

    assert main(["7"], settings) == 130

    assert stopped == [[True]]  # The interrupt did happen.
    assert "do not commit" in fallback_line(capsys.readouterr().out)
