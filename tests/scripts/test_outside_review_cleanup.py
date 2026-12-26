"""What a run names, leaves and changes when it stops. Stand-in codex only."""

import os
import re
import stat
import subprocess
from pathlib import Path
from typing import Any

import pytest
from test_outside_review import (
    ANSWER,
    Make,
    after_the_call,
    assert_refused_before_the_call,
    at_the_save_of,
    break_disk,
    break_results_after_the_call,
    identity_of,
    note_folder_changes,
    record,
    replace_results,
    results,
    words,
)
from test_outside_review_answer import assert_answer_named, interrupt_once

import outside_review
import outside_review_report
import outside_review_store
from outside_review import main

LATER_FILES = [(".events.jsonl",), (".stderr.txt",), (".json",)]
LATER_IDS = ["event log", "error output", "record"]


def findings_path(settings: Any) -> Path:
    """Where this run's findings belong, whether or not they are there."""
    [saved] = results(settings, "*.json")
    return saved.with_suffix(".md")


@pytest.mark.parametrize("failing", LATER_FILES, ids=LATER_IDS)
def test_saved_findings_are_named_when_a_later_file_cannot_be_saved(
    make_settings: Make,
    codex: Any,
    repo: Any,
    work_parent: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    failing: tuple[str, ...],
) -> None:
    codex.behave(answer=ANSWER)
    settings = make_settings()
    break_results_after_the_call(monkeypatch, settings, failing)

    assert main(["7"], settings) == 1

    out = capsys.readouterr().out
    findings = findings_path(settings)
    assert findings.read_text() == ANSWER.replace("{head}", repo.head)
    assert_answer_named(out, repo, work_parent)
    assert str(findings) in out


@pytest.mark.parametrize("change", ["moved", "altered", "not saved"])
def test_guard_findings_that_cannot_be_vouched_for_are_not_named(
    make_settings: Make,
    codex: Any,
    repo: Any,
    work_parent: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    codex.behave(answer=ANSWER)
    settings = make_settings()
    changed: list[str] = []

    def alter() -> None:
        [findings] = results(settings, "*.md")
        if change == "altered":
            findings.write_text("something else")
        else:
            replace_results(settings, None)
        changed.append(findings.name)

    def arm() -> None:
        failing = (".md",) if change == "not saved" else (".events.jsonl",)
        break_disk(monkeypatch, settings.state / "results", only=failing)
        if change != "not saved":
            at_the_save_of(monkeypatch, ".md", alter, after=True)

    after_the_call(monkeypatch, arm)

    assert main(["7"], settings) == 1

    out = capsys.readouterr().out
    if change == "not saved":
        name = findings_path(settings).name
    else:
        [name] = changed  # The change did happen.
    assert_answer_named(out, repo, work_parent)
    assert name not in out


def break_codex_after_the_proof(monkeypatch: pytest.MonkeyPatch, codex: Any, how: str) -> None:
    """Make the program unstartable once the version, sign-in and sandbox checks have passed."""
    real = outside_review.prove_sandbox

    def proved(*args: Any) -> None:
        real(*args)
        if how == "gone":
            codex.path.unlink()
        else:
            codex.path.chmod(0o644)

    monkeypatch.setattr(outside_review, "prove_sandbox", proved)


@pytest.mark.parametrize(
    ("how", "error"), [("gone", "FileNotFoundError"), ("not executable", "PermissionError")]
)
def test_codex_that_cannot_start_is_not_said_to_have_been_called(
    make_settings: Make,
    codex: Any,
    work_parent: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    how: str,
    error: str,
) -> None:
    settings = make_settings()
    break_codex_after_the_proof(monkeypatch, codex, how)

    assert main(["7"], settings) == 1

    out = capsys.readouterr().out
    assert codex.calls("exec") == []
    [line] = [line for line in out.splitlines() if line.startswith("not run: ")]
    assert error in line
    [saved] = results(settings, "*.json")
    assert str(saved) in line
    assert record(settings)["result"] == "not_run"
    assert list(work_parent.iterdir()) == []
    assert "codex was called" not in words(out)


def test_guard_a_call_that_started_and_then_failed_says_codex_was_called(
    make_settings: Make,
    codex: Any,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real = subprocess.Popen.communicate
    failed: list[bool] = []

    def communicate(process: Any, *args: Any, **kwargs: Any) -> Any:
        result = real(process, *args, **kwargs)
        if "exec" in process.args:
            failed.append(True)
            raise OSError("broken pipe")
        return result

    monkeypatch.setattr(subprocess.Popen, "communicate", communicate)

    assert main(["7"], make_settings()) == 1

    assert failed == [True] and len(codex.calls("exec")) == 1
    assert "codex was called" in words(capsys.readouterr().out)


def work_with_answer(tmp_path: Path) -> tuple[Path, Path]:
    """A work folder as a run leaves it, without the answer; return it and the answer's path."""
    work = tmp_path / "work_folder"
    (work / "out").mkdir(parents=True)
    (work / "copy").mkdir()
    (work / "copy" / "app.py").write_text("made up")
    (work / "out" / "events.jsonl").write_text("made up")
    return work, work / "out" / "answer.md"


def test_keeping_the_answer_does_not_change_what_a_link_at_its_path_leads_to(
    tmp_path: Path,
) -> None:
    work, answer = work_with_answer(tmp_path)
    target = tmp_path / "elsewhere"
    target.write_text("made up")
    target.chmod(0o644)
    answer.symlink_to(target)

    outside_review_report.keep_only(work, answer)

    assert [path.name for path in work.iterdir()] == ["out"]
    assert not (work / "out" / "events.jsonl").exists()
    assert target.read_text() == "made up"
    assert stat.S_IMODE(target.stat().st_mode) == 0o644


def test_guard_a_kept_answer_file_is_made_owner_only(tmp_path: Path) -> None:
    work, answer = work_with_answer(tmp_path)
    answer.write_text("made up")
    answer.chmod(0o644)

    outside_review_report.keep_only(work, answer)

    assert [path for path in work.rglob("*") if path.is_file()] == [answer]
    assert stat.S_IMODE(answer.stat().st_mode) == 0o600


def refuse_the_search(monkeypatch: pytest.MonkeyPatch, state: Path) -> None:
    """Fail the look at the results folder, as an unsearchable state folder does."""
    real = Path.is_symlink

    def is_symlink(path: Path) -> bool:
        if path == state / "results":
            raise PermissionError(13, "Permission denied", str(path))
        return real(path)

    monkeypatch.setattr(Path, "is_symlink", is_symlink)


@pytest.mark.parametrize("how", ["mode 0600", "mode 0000", "patched error"])
def test_a_state_folder_that_cannot_be_searched_is_refused_with_a_reason(
    make_settings: Make,
    codex: Any,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    how: str,
) -> None:
    settings = make_settings()
    (settings.state / "results").mkdir(parents=True)
    # Permissions do not stop root, so there the error itself is made.
    if how == "patched error" or os.geteuid() == 0:
        refuse_the_search(monkeypatch, settings.state)
    else:
        settings.state.chmod(int(how.split()[1], 8))
    try:
        assert_refused_before_the_call(settings, codex, capsys)
    finally:
        monkeypatch.undo()
        settings.state.chmod(0o700)


@pytest.mark.parametrize("how", ["mode 0600", "patched error"])
def test_the_reason_for_an_unsearchable_state_folder_shows_no_raw_error(
    make_settings: Make,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    how: str,
) -> None:
    settings = make_settings()
    (settings.state / "results").mkdir(parents=True)
    if how == "patched error" or os.geteuid() == 0:
        refuse_the_search(monkeypatch, settings.state)
    else:
        settings.state.chmod(0o600)
    try:
        assert main(["7"], settings) == 1
    finally:
        monkeypatch.undo()
        settings.state.chmod(0o700)

    out = capsys.readouterr().out
    assert out.startswith("not run: ")
    for raw in ("PermissionError", "Permission denied", "Errno"):
        assert raw not in out


def test_a_checkout_reached_as_the_results_folder_keeps_its_permissions(
    make_settings: Make,
    codex: Any,
    repo: Any,
    tmp_path: Path,
    work_parent: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    around = tmp_path / "around"
    around.mkdir()
    repo.root = repo.root.rename(around / "results")
    repo.root.chmod(0o755)
    settings = make_settings()
    settings.state.mkdir(parents=True)
    before = sorted(path.name for path in repo.root.iterdir())
    real = outside_review_store.check_result_places
    swapped: list[bool] = []

    def checked_then_swapped(state: Path, root: Path) -> None:
        real(state, root)
        if not swapped:
            settings.state.rmdir()
            settings.state.symlink_to(around)
            swapped.append(True)

    monkeypatch.setattr(outside_review_store, "check_result_places", checked_then_swapped)

    assert main(["7"], settings) == 1

    out = capsys.readouterr().out
    assert swapped == [True] and settings.state.is_symlink()  # The swap did happen.
    assert out.startswith("not run: ")
    assert codex.calls("exec") == []
    assert sorted(path.name for path in repo.root.iterdir()) == before
    assert list(work_parent.iterdir()) == []
    assert stat.S_IMODE(repo.root.stat().st_mode) == 0o755


def test_noted_folder_changes_include_a_mode_set_on_an_open_folder(
    make_settings: Make, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = make_settings()
    folder = settings.state / "results"
    folder.mkdir(parents=True)
    folder.chmod(0o755)
    changes = note_folder_changes(monkeypatch)

    assert main(["7"], settings) == 0

    assert ("fchmod", identity_of(folder)) in changes


def interrupt_kept_after_the_checks(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[list[Path], list[list[bool]]]:
    """Interrupt the first look at what to keep once review_in is over.

    Returns the work folder of the run, and whether the interrupt happened.
    """
    real = outside_review.review_in
    works: list[Path] = []
    done: list[list[bool]] = []

    def review_in(*args: Any) -> None:
        works.append(args[3])
        try:
            real(*args)
        finally:
            done.append(interrupt_once(monkeypatch, outside_review_report.Call, "kept"))

    monkeypatch.setattr(outside_review, "review_in", review_in)
    return works, done


@pytest.mark.parametrize("run", ["completed", "answer not saved", "stopped before the call"])
def test_an_interrupt_as_the_cleanup_starts_cleans_or_names_the_work_folder(
    make_settings: Make,
    codex: Any,
    repo: Any,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    run: str,
) -> None:
    codex.behave(answer=ANSWER, leaks=["control"] if run == "stopped before the call" else [])
    settings = make_settings()
    if run == "answer not saved":
        break_results_after_the_call(monkeypatch, settings, (".md",))
    works, done = interrupt_kept_after_the_checks(monkeypatch)

    assert main(["7"], settings) == 130

    out = capsys.readouterr().out
    [work] = works
    assert done == [[True]]  # The interrupt did happen.
    answer = work / "out" / "answer.md"
    if run == "answer not saved":
        assert answer.read_text() == ANSWER.replace("{head}", repo.head)
        assert f"answer={answer}" in out
        cleaned = [path for path in work.rglob("*") if path.is_file()] == [answer]
        cleaned = cleaned and not (work / "copy").exists()
    else:
        cleaned = not work.exists()
    # The folder itself, not only a file inside it.
    named = re.search(re.escape(str(work)) + r"(?![\w/-])", out) is not None
    assert cleaned or named, f"the work folder is neither cleaned nor named: {out!r}"


def test_an_interrupted_report_of_an_unstarted_codex_does_not_say_it_was_called(
    make_settings: Make,
    codex: Any,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    break_codex_after_the_proof(monkeypatch, codex, "gone")
    done = interrupt_once(monkeypatch, outside_review_report, "record_result")

    assert main(["7"], make_settings()) == 130

    assert done == [True]  # The interrupt did happen.
    out = capsys.readouterr().out
    assert "codex could not start" in words(out)
    assert "codex was called" not in words(out)
