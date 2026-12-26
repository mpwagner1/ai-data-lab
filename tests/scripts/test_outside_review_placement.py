"""What a run says when the results folder is moved, or cannot be checked. Stand-in codex only."""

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
    at_the_save_of,
    holding,
    raising,
    replace_results,
    words,
)
from test_outside_review_answer import (
    STOPS,
    assert_answer_named,
    fail_one_read,
    fallback_line,
    stop_on_entry,
    stop_the_print,
)

import outside_review
import outside_review_store
from outside_review import main

# The words that say where the moved folder is. Exactly one of them is printed.
PLACES = {
    "inside": "that folder is inside the checkout",
    "outside": "that folder is outside the checkout",
    "unknown": "check yourself whether it is inside the checkout",
}
FAILED = {"code": 1}
ANSWERED = {"answer": ANSWER}


def run_name(folder: Path) -> str:
    [record] = folder.glob("*.json")
    return record.name.removesuffix(".json")


def assert_warned(out: str, folder: Path, where: str) -> None:
    said = out.lower()
    assert f"{run_name(folder)}.*" in out
    assert "may be in the folder it was moved to" in said
    assert [place for place, phrase in PLACES.items() if phrase in said] == [where]
    assert "do not commit them" in said


def assert_report(out: str, repo: Any, behaviour: dict[str, Any]) -> None:
    said = out.lower()
    assert "codex was called" in said
    assert "result=completed" not in said
    assert "SECRET-FINDING-TEXT" not in out
    if behaviour == ANSWERED:
        assert holding(out, ANSWER.replace("{head}", repo.head)), f"answer not named: {out!r}"


def before_the_partial_of_the_record(
    monkeypatch: pytest.MonkeyPatch, then: Callable[[], None]
) -> None:
    """Run `then` after the folder was checked, just before the final record is written."""
    real = os.open
    waiting = [True]

    def opening(path: Any, flags: int, *args: Any, **kwargs: Any) -> int:
        name = os.fsdecode(path)
        if waiting and name.endswith(".partial") and ".json." in name:
            waiting.clear()
            then()
        return real(path, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", opening)


def at_the_time(monkeypatch: pytest.MonkeyPatch, moment: str, then: Callable[[], None]) -> None:
    """Run `then` at one moment after codex was called."""
    if moment == "during the call":
        after_the_call(monkeypatch, then)
        return
    if moment == "between the check and the write":
        after_the_call(monkeypatch, lambda: before_the_partial_of_the_record(monkeypatch, then))
        return
    ending = {"after the findings": ".md", "after the record": ".json"}[moment]
    after_the_call(monkeypatch, lambda: at_the_save_of(monkeypatch, ending, then, after=True))


@pytest.mark.parametrize("where", ["inside", "outside", "unknown"])
@pytest.mark.parametrize("behaviour", [ANSWERED, FAILED], ids=["answer", "failed call"])
def test_a_moved_folder_is_warned_about_with_where_it_is(
    make_settings: Make,
    codex: Any,
    repo: Any,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    behaviour: dict[str, Any],
    where: str,
) -> None:
    codex.behave(**behaviour)
    settings = make_settings()
    moved = (repo.root if where == "inside" else settings.state) / "moved"

    def move() -> None:
        replace_results(settings, None, moved)
        if where == "unknown":
            denied = raising(PermissionError(errno.EACCES, "denied"))
            monkeypatch.setattr(outside_review_store, "opened_within", denied)

    after_the_call(monkeypatch, move)

    assert main(["7"], settings) == 1

    out = capsys.readouterr().out
    assert moved.is_dir()  # The move did happen.
    assert_warned(out, moved, where)
    assert_report(out, repo, behaviour)


@pytest.mark.parametrize(
    ("behaviour", "moment"),
    [
        (ANSWERED, "after the findings"),
        (ANSWERED, "after the record"),
        (ANSWERED, "between the check and the write"),
        (FAILED, "after the record"),
    ],
    ids=["after findings", "after record", "in the gap", "failed call after record"],
)
def test_files_saved_before_or_during_a_move_are_warned_about(
    make_settings: Make,
    codex: Any,
    repo: Any,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    behaviour: dict[str, Any],
    moment: str,
) -> None:
    codex.behave(**behaviour)
    settings = make_settings()
    moved = repo.root / "moved"
    at_the_time(monkeypatch, moment, lambda: replace_results(settings, None, moved))

    assert main(["7"], settings) == 1

    out = capsys.readouterr().out
    assert moved.is_dir()  # The move did happen.
    assert_warned(out, moved, "inside")
    assert_report(out, repo, behaviour)


def test_a_folder_moved_away_with_nothing_in_its_place_counts_as_moved(
    make_settings: Make,
    codex: Any,
    repo: Any,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    codex.behave(**ANSWERED)
    settings = make_settings()
    moved = repo.root / "moved"
    after_the_call(monkeypatch, lambda: (settings.state / "results").rename(moved))

    assert main(["7"], settings) == 1

    out = capsys.readouterr().out
    assert moved.is_dir()  # The move did happen.
    assert "could not be checked" not in words(out)
    assert_warned(out, moved, "inside")
    assert_report(out, repo, ANSWERED)


@pytest.mark.parametrize(
    ("behaviour", "ending", "saved"),
    [
        (ANSWERED, ".md", {"md", "json"}),
        (ANSWERED, ".json", {"md", "events.jsonl", "stderr.txt", "json"}),
        (FAILED, ".json", {"events.jsonl", "stderr.txt", "json"}),
    ],
    ids=["after findings", "after record", "failed call after record"],
)
def test_a_folder_moved_into_the_checkout_and_linked_back_during_a_check_is_refused(
    make_settings: Make,
    codex: Any,
    repo: Any,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    behaviour: dict[str, Any],
    ending: str,
    saved: set[str],
) -> None:
    codex.behave(**behaviour)
    settings = make_settings()
    folder = settings.state / "results"
    moved = repo.root / "moved"
    swapped: list[Path] = []
    real = outside_review_store.check_result_places

    def checked_then_swapped(state: Path, root: Path) -> None:
        real(state, root)
        if not swapped:
            folder.rename(moved)
            folder.symlink_to(moved)
            swapped.append(moved)

    def arm() -> None:
        monkeypatch.setattr(outside_review_store, "check_result_places", checked_then_swapped)

    after_the_call(monkeypatch, lambda: at_the_save_of(monkeypatch, ending, arm, after=True))

    assert main(["7"], settings) == 1

    out = capsys.readouterr().out
    assert swapped == [moved] and folder.is_symlink()  # The swap did happen.
    assert {path.name.split(".", 1)[1] for path in moved.iterdir()} == saved
    assert_warned(out, moved, "inside")
    assert_report(out, repo, behaviour)


@pytest.mark.parametrize(
    ("error", "code"),
    [(OSError(errno.EIO, "io"), 1), (KeyboardInterrupt(), 130)],
    ids=["os error", "interrupt"],
)
@pytest.mark.parametrize(
    ("behaviour", "moment"),
    [(FAILED, "during the call"), (ANSWERED, "during the call"), (ANSWERED, "after the record")],
    ids=["failed call", "answer not saved", "answer saved"],
)
def test_a_folder_that_cannot_be_checked_is_not_called_moved(
    make_settings: Make,
    codex: Any,
    repo: Any,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    behaviour: dict[str, Any],
    moment: str,
    error: BaseException,
    code: int,
) -> None:
    codex.behave(**behaviour)
    settings = make_settings()
    broken: list[bool] = []

    def break_the_check() -> None:
        monkeypatch.setattr(outside_review_store, "check_result_places", raising(error))
        broken.append(True)

    at_the_time(monkeypatch, moment, break_the_check)

    assert main(["7"], settings) == code

    out = capsys.readouterr().out
    said = words(out)
    assert broken == [True]
    assert "could not be checked" in said
    assert "no longer in place" not in said
    assert "moved to" not in said
    if moment == "after the record":
        assert "could not be saved" not in said
    assert_report(out, repo, behaviour)


@pytest.mark.parametrize("behaviour", [ANSWERED, FAILED], ids=["answer", "failed call"])
def test_an_interrupt_while_the_moved_folder_is_located_exits_130(
    make_settings: Make,
    codex: Any,
    repo: Any,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    behaviour: dict[str, Any],
) -> None:
    codex.behave(**behaviour)
    settings = make_settings()
    moved = repo.root / "moved"

    def move() -> None:
        replace_results(settings, None, moved)
        monkeypatch.setattr(outside_review_store, "opened_within", raising(KeyboardInterrupt()))

    after_the_call(monkeypatch, move)

    assert main(["7"], settings) == 130

    out = capsys.readouterr().out
    assert_warned(out, moved, "unknown")
    assert_report(out, repo, behaviour)


@pytest.mark.parametrize("stop", ["interrupt", "error"])
@pytest.mark.parametrize("where", ["inside", "outside", "unknown"])
@pytest.mark.parametrize("behaviour", [ANSWERED, FAILED], ids=["answer", "failed call"])
def test_the_fallback_line_repeats_the_warning_about_a_moved_folder(
    make_settings: Make,
    codex: Any,
    repo: Any,
    work_parent: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    behaviour: dict[str, Any],
    where: str,
    stop: str,
) -> None:
    codex.behave(**behaviour)
    settings = make_settings()
    moved = (repo.root if where == "inside" else settings.state) / "moved"
    error, code = STOPS[stop]
    stopped: list[list[str]] = []

    def move() -> None:
        replace_results(settings, None, moved)
        if where == "unknown":
            denied = raising(PermissionError(errno.EACCES, "denied"))
            monkeypatch.setattr(outside_review_store, "opened_within", denied)
        stopped.append(stop_the_print(monkeypatch, "no longer in place", error))

    after_the_call(monkeypatch, move)

    assert main(["7"], settings) == code

    out = capsys.readouterr().out
    [lines] = stopped
    assert len(lines) == 1  # The line of the report was stopped.
    line = fallback_line(out)
    assert "the results folder is no longer in place" in line
    assert "was not checked" not in line
    assert_warned(line, moved, where)
    if behaviour == ANSWERED:
        assert_answer_named(out, repo, work_parent)


@pytest.mark.parametrize("stop", ["interrupt", "error"])
@pytest.mark.parametrize("behaviour", [ANSWERED, FAILED], ids=["answer", "failed call"])
def test_the_fallback_line_says_a_folder_could_not_be_checked(
    make_settings: Make,
    codex: Any,
    repo: Any,
    work_parent: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    behaviour: dict[str, Any],
    stop: str,
) -> None:
    codex.behave(**behaviour)
    settings = make_settings()
    error, code = STOPS[stop]
    stopped: list[list[str]] = []

    def break_the_check() -> None:
        failing = raising(OSError(errno.EIO, "io"))
        monkeypatch.setattr(outside_review_store, "check_result_places", failing)
        stopped.append(stop_the_print(monkeypatch, "could not be checked", error))

    after_the_call(monkeypatch, break_the_check)

    assert main(["7"], settings) == code

    out = capsys.readouterr().out
    [lines] = stopped
    assert len(lines) == 1  # The line of the report was stopped.
    line = fallback_line(out)
    assert "could not be checked" in line
    assert "was not checked" not in line
    assert f"{run_name(settings.state / 'results')}.*" in line
    assert "do not commit" in line
    if behaviour == ANSWERED:
        assert_answer_named(out, repo, work_parent)


@pytest.mark.parametrize("stop", ["interrupt", "error"])
@pytest.mark.parametrize("behaviour", [ANSWERED, FAILED], ids=["answer", "failed call"])
def test_the_fallback_line_names_the_run_when_the_folder_was_found_in_place(
    make_settings: Make,
    codex: Any,
    repo: Any,
    work_parent: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    behaviour: dict[str, Any],
    stop: str,
) -> None:
    codex.behave(**behaviour)
    settings = make_settings()
    error, code = STOPS[stop]
    wanted = "not run: "
    if behaviour == ANSWERED:
        wanted = "the answer was not checked"
        monkeypatch.setattr(outside_review, "judge_answer", raising(OSError(errno.EIO, "io")))
    stopped = stop_the_print(monkeypatch, wanted, error)

    assert main(["7"], settings) == code

    out = capsys.readouterr().out
    assert len(stopped) == 1  # The line of the report was stopped.
    line = fallback_line(out)
    assert f"{run_name(settings.state / 'results')}.*" in line
    assert "do not commit" in line
    if behaviour == ANSWERED:
        assert_answer_named(out, repo, work_parent)


@pytest.mark.parametrize("stop", ["interrupt", "error"])
@pytest.mark.parametrize("behaviour", [ANSWERED, FAILED], ids=["answer", "failed call"])
def test_the_fallback_line_names_the_run_when_the_folder_was_not_looked_at(
    make_settings: Make,
    codex: Any,
    repo: Any,
    work_parent: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    behaviour: dict[str, Any],
    stop: str,
) -> None:
    codex.behave(**behaviour)
    settings = make_settings()
    moved = repo.root / "moved"
    error, code = STOPS[stop]
    stopped: list[list[bool]] = []

    def move() -> None:
        replace_results(settings, None, moved)
        stopped.append(stop_on_entry(monkeypatch, error))

    after_the_call(monkeypatch, move)

    assert main(["7"], settings) == code

    out = capsys.readouterr().out
    assert stopped == [[True]]  # The report was stopped before it looked at the folder.
    line = fallback_line(out)
    # With an answer, the save has already seen the move. A failed call is stopped before it.
    assert ("the results folder was not checked" in line) == (behaviour == FAILED)
    assert f"{run_name(moved)}.*" in line
    assert "do not commit" in line
    if behaviour == ANSWERED:
        assert_answer_named(out, repo, work_parent)


def test_the_fallback_line_of_a_failed_call_keeps_and_names_its_answer(
    make_settings: Make,
    codex: Any,
    repo: Any,
    work_parent: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    codex.behave(**ANSWERED)
    settings = make_settings()
    moved = repo.root / "moved"
    unread = fail_one_read(monkeypatch, "events.jsonl")
    stopped: list[list[str]] = []

    def move() -> None:
        replace_results(settings, None, moved)
        stopped.append(stop_the_print(monkeypatch, "not run: ", KeyboardInterrupt))

    after_the_call(monkeypatch, move)

    assert main(["7"], settings) == 130

    out = capsys.readouterr().out
    assert unread == [True]
    [lines] = stopped
    assert len(lines) == 1  # The line of the failed call was stopped.
    assert_warned(fallback_line(out), moved, "inside")
    assert_answer_named(out, repo, work_parent)
