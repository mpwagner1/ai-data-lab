"""When a run may say "completed", and safeguards of the results folder. Stand-in codex only."""

import errno
import json
import os
import signal
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from test_outside_review import (
    ANSWER,
    Make,
    after_the_call,
    at_the_save_of,
    earlier_name,
    force_suffixes,
    holding,
    raising,
    results,
    words,
)

import outside_review
import outside_review_store
from outside_review import NAME_ATTEMPTS, main
from outside_review_store import MAX_RECORD_BYTES, RunRecord

# Far longer than a run takes, so only a run that is stuck meets it.
LIMIT_SECONDS = 20


class _TimedOut(BaseException):
    pass


@pytest.fixture
def time_limit() -> Iterator[list[int]]:
    """Break a read that would block for good. What is yielded is filled if the limit was met."""
    met: list[int] = []

    def ring(number: int, frame: object) -> None:
        met.append(number)
        raise _TimedOut

    previous = signal.signal(signal.SIGALRM, ring)
    # It repeats, because the script catches what the first one raises and may read again.
    signal.setitimer(signal.ITIMER_REAL, LIMIT_SECONDS, 1)
    yield met
    signal.setitimer(signal.ITIMER_REAL, 0)
    signal.signal(signal.SIGALRM, previous)


def put_in_its_place(path: Path, kind: str, aside: Path) -> None:
    """Replace a saved file with something that is not exactly what was saved."""
    data = path.read_bytes()
    path.unlink()
    if kind == "link":
        aside.write_bytes(data)
        path.symlink_to(aside)
    elif kind == "directory":
        path.mkdir()
    elif kind == "fifo":
        os.mkfifo(path)
    elif kind != "missing":
        changed = {"shorter": data[:-1], "longer": data + b"\n", "altered": data.swapcase()}
        path.write_bytes(changed[kind])


def assert_not_completed(out: str, repo: Any, work_parent: Path) -> None:
    text = ANSWER.replace("{head}", repo.head)
    assert "result=completed" not in out
    assert "codex was called" in out
    assert "SECRET-FINDING-TEXT" not in out
    kept = [path for path in holding(out, text) if path.is_relative_to(work_parent.resolve())]
    assert kept, f"no named path holds the answer: {out!r}"
    assert f"answer={kept[0]}" in out


KINDS = ["missing", "shorter", "longer", "altered", "link", "directory", "fifo"]


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("ending", [".md", ".json"], ids=["findings", "record"])
def test_completed_is_not_reported_after_an_error_unless_the_files_are_exactly_as_written(
    make_settings: Make,
    codex: Any,
    repo: Any,
    work_parent: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    time_limit: list[int],
    ending: str,
    kind: str,
) -> None:
    codex.behave(answer=ANSWER)
    settings = make_settings()
    swapped: list[Path] = []

    def swap() -> None:
        [mine] = results(settings, f"*{ending}")
        put_in_its_place(mine, kind, tmp_path / "aside")
        swapped.append(mine)

    failure = OSError(errno.EIO, "io")
    after_the_call(
        monkeypatch,
        lambda: at_the_save_of(monkeypatch, ".json", swap, after=True, failure=failure),
    )

    code = main(["7"], settings)

    assert time_limit == [], "the run hung on what was put in place of a result file"
    assert len(swapped) == 1  # The swap did happen.
    assert code == 1
    assert_not_completed(capsys.readouterr().out, repo, work_parent)


@pytest.mark.parametrize("planted", ["bare", "as the run would write it"])
@pytest.mark.parametrize(
    ("failure", "code"),
    [(OSError(errno.ENOSPC, "disk full"), 1), (KeyboardInterrupt(), 130)],
    ids=["disk full", "interrupt"],
)
def test_a_planted_completed_record_is_not_believed_when_the_findings_were_not_saved(
    make_settings: Make,
    codex: Any,
    repo: Any,
    work_parent: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    failure: BaseException,
    code: int,
    planted: str,
) -> None:
    codex.behave(answer=ANSWER)
    settings = make_settings()
    made: list[tuple[Path, str]] = []

    def plant() -> None:
        [sent] = results(settings, "*.json")
        outcome = {"result": "completed", "verdict": "FINDINGS"}
        if planted == "bare":
            text = json.dumps({"result": "completed"})
        else:
            text = json.dumps({**json.loads(sent.read_text()), **outcome}, indent=2) + "\n"
        sent.write_text(text)
        made.append((sent, text))
        at_the_save_of(monkeypatch, ".md", lambda: None, failure=failure)

    after_the_call(monkeypatch, plant)

    assert main(["7"], settings) == code

    [(path, text)] = made
    assert path.read_text() == text  # The planted record was what the run found.
    assert results(settings, "*.md") == []
    assert_not_completed(capsys.readouterr().out, repo, work_parent)


def test_guard_a_record_link_is_not_followed_when_the_record_is_read(
    make_settings: Make,
    codex: Any,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    codex.behave(code=1)
    settings = make_settings()
    other = tmp_path / "other.json"
    other.write_text(json.dumps({"result": "not_run"}))
    swapped: list[Path] = []

    def link() -> None:
        [mine] = results(settings, "*.json")
        mine.unlink()
        mine.symlink_to(other)
        swapped.append(mine)

    failure = OSError(errno.EIO, "io")
    after_the_call(
        monkeypatch,
        lambda: at_the_save_of(monkeypatch, ".json", link, after=True, failure=failure),
    )

    assert main(["7"], settings) == 1

    out = capsys.readouterr().out
    assert [path.is_symlink() for path in swapped] == [True]  # The swap did happen.
    assert "see the record" not in out


def test_guard_the_record_is_read_through_the_held_folder_not_by_path(tmp_path: Path) -> None:
    state = tmp_path / "state"
    folder = state / "results"
    folder.mkdir(parents=True)
    (folder / "run.json").write_text(json.dumps({"result": "sent"}))
    held = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
    try:
        run = RunRecord(state, tmp_path / "root", "run", {}, held)
        folder.rename(state / "moved")
        other = tmp_path / "linked"
        other.mkdir()
        (other / "run.json").write_text(json.dumps({"result": "completed"}))
        folder.symlink_to(other)

        assert run.read_result() == "sent"
    finally:
        os.close(held)


@pytest.mark.parametrize("ending", [".md", ".events.jsonl", ".stderr.txt"])
def test_guard_a_dangling_link_counts_as_a_taken_name(
    make_settings: Make,
    repo: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    ending: str,
) -> None:
    instant = datetime(2030, 1, 1, 12, 0).astimezone()
    settings = make_settings(now=lambda: instant)
    stem = earlier_name(settings, repo, instant)
    link = stem.with_name(stem.name + ending)
    link.symlink_to(tmp_path / "nothing")
    force_suffixes(monkeypatch, "aaaaaa", "bbbbbb")

    assert main(["7"], settings) == 0

    assert link.is_symlink() and not link.exists()
    assert [path.name for path in results(settings, "*-aaaaaa.*")] == [link.name]
    assert len(results(settings, "*-bbbbbb.*")) == 4


def handles_on(folder: Path) -> int:
    """How many open descriptors of this process lead to the folder."""
    target = folder.stat()
    found = 0
    for descriptor in range(1024):
        try:
            found += os.path.samestat(os.fstat(descriptor), target)
        except OSError:
            continue
    return found


@pytest.mark.parametrize("refusal", ["no unused name", "record not stored", "interrupt"])
def test_guard_a_refused_reservation_closes_the_results_folder(
    make_settings: Make,
    codex: Any,
    repo: Any,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    refusal: str,
) -> None:
    instant = datetime(2030, 1, 1, 12, 0).astimezone()
    settings = make_settings(now=lambda: instant)
    stem = earlier_name(settings, repo, instant)
    if refusal == "no unused name":
        stem.with_name(stem.name + ".md").write_text("EARLIER")
        force_suffixes(monkeypatch, *["aaaaaa"] * NAME_ATTEMPTS)
    else:
        error = KeyboardInterrupt() if refusal == "interrupt" else OSError(errno.EIO, "io")
        monkeypatch.setattr(os, "fsync", raising(error))
    reason = {
        "no unused name": "no unused name",
        "record not stored": "cannot be stored",
        "interrupt": "interrupted",
    }[refusal]

    assert main(["7"], settings) == (130 if refusal == "interrupt" else 1)

    assert reason in capsys.readouterr().out
    assert codex.calls("exec") == []
    assert handles_on(settings.state / "results") == 0


def test_an_interrupt_while_a_saved_file_is_compared_exits_130_and_names_the_answer(
    make_settings: Make,
    codex: Any,
    repo: Any,
    work_parent: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    codex.behave(answer=ANSWER)
    settings = make_settings()
    failure = OSError(errno.EIO, "io")
    interrupted: list[bool] = []

    def interrupt_the_reads() -> None:
        interrupted.append(True)
        monkeypatch.setattr(os, "fdopen", raising(KeyboardInterrupt()))

    after_the_call(
        monkeypatch,
        lambda: at_the_save_of(
            monkeypatch, ".json", interrupt_the_reads, after=True, failure=failure
        ),
    )

    assert main(["7"], settings) == 130

    monkeypatch.undo()
    assert interrupted == [True]
    assert_not_completed(capsys.readouterr().out, repo, work_parent)


def test_a_record_larger_than_the_limit_is_not_read(tmp_path: Path) -> None:
    text = json.dumps({"result": "completed", "reason": "x" * MAX_RECORD_BYTES})
    (tmp_path / "run.json").write_text(text)
    held = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        with pytest.raises(OSError):
            RunRecord(tmp_path, tmp_path / "root", "run", {}, held).read_result()
    finally:
        os.close(held)


def interrupt_only_the_folder_check(monkeypatch: pytest.MonkeyPatch) -> list[bool]:
    """Interrupt the check that is made for the report, and no check made for a save."""
    real = RunRecord.folder_problem
    met: list[bool] = []

    def interrupted(*args: object) -> None:
        met.append(True)
        raise KeyboardInterrupt

    def reporting(run: RunRecord) -> tuple[str | None, bool]:
        with monkeypatch.context() as patch:
            patch.setattr(outside_review_store, "check_result_places", interrupted)
            return real(run)

    monkeypatch.setattr(RunRecord, "folder_problem", reporting)
    return met


@pytest.mark.parametrize("behaviour", ["failed call", "answer not checked", "answer saved"])
def test_guard_an_interrupt_in_the_folder_check_alone_exits_130(
    make_settings: Make,
    codex: Any,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    behaviour: str,
) -> None:
    codex.behave(**({"code": 1} if behaviour == "failed call" else {"answer": ANSWER}))
    settings = make_settings()
    failure = OSError(errno.EIO, "io")
    if behaviour == "answer not checked":
        monkeypatch.setattr(outside_review, "judge_answer", raising(failure))
    if behaviour == "answer saved":
        after_the_call(
            monkeypatch,
            lambda: at_the_save_of(monkeypatch, ".json", lambda: None, after=True, failure=failure),
        )
    met = interrupt_only_the_folder_check(monkeypatch)

    assert main(["7"], settings) == 130

    out = capsys.readouterr().out
    assert met == [True]  # The one interrupt of the run did happen, in the folder check.
    assert "codex was called" in out
    assert "could not be checked" in words(out)
    assert "no longer in place" not in words(out)


@pytest.mark.parametrize(
    ("failure", "code"),
    [(OSError(errno.EIO, "io"), 1), (KeyboardInterrupt(), 130)],
    ids=["os error", "interrupt"],
)
def test_guard_no_copy_of_the_answer_stays_after_a_save_confirmed_late(
    make_settings: Make,
    codex: Any,
    work_parent: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    failure: BaseException,
    code: int,
) -> None:
    codex.behave(answer=ANSWER)
    settings = make_settings()
    failed: list[bool] = []

    after_the_call(
        monkeypatch,
        lambda: at_the_save_of(
            monkeypatch,
            ".json",
            lambda: failed.append(True),
            after=True,
            failure=failure,
        ),
    )

    assert main(["7"], settings) == code

    out = capsys.readouterr().out
    assert failed == [True]  # The save did fail, after the record was in place.
    assert "result=completed" in out
    assert list(work_parent.iterdir()) == []
