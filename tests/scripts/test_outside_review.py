"""The whole run: owner start, results folder, saving and cleanup. Stand-in codex only."""

import builtins
import errno
import io
import json
import os
import py_compile
import re
import shutil
import stat
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

import outside_review
import outside_review_store
from outside_review import Settings, default_settings, main
from outside_review_source import PINNED_FILES

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "outside_review.py"
Make = Callable[..., Settings]


def results(settings: Settings, pattern: str) -> list[Path]:
    return sorted((settings.state / "results").glob(pattern))


def record(settings: Settings) -> dict[str, Any]:
    [path] = results(settings, "*.json")
    return json.loads(path.read_text())


def words(text: str) -> str:
    """What the output says, without its paths: a temporary path can hold a test's own name."""
    return re.sub(r"/[^\s'\"]+", " ", text).lower()


def not_run_line(out: str) -> str:
    [line] = [line for line in out.splitlines() if line.startswith("not run: ")]
    return line


def test_completed_run_saves_private_findings_and_prints_only_path(
    make_settings: Make,
    codex: Any,
    repo: Any,
    work_parent: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    codex.behave(answer="SECRET-FINDING-TEXT\nVERDICT: FINDINGS {head}\n")
    settings = make_settings()
    assert main(["7"], settings) == 0
    [findings] = results(settings, "*.md")
    assert "SECRET-FINDING-TEXT" in findings.read_text()
    assert stat.S_IMODE(findings.stat().st_mode) == 0o600
    assert stat.S_IMODE(findings.parent.stat().st_mode) == 0o700
    assert record(settings)["head"] == repo.head
    assert record(settings)["result"] == "completed"
    assert record(settings)["verdict"] == "FINDINGS"
    printed = capsys.readouterr().out
    assert str(findings) in printed
    assert "SECRET-FINDING-TEXT" not in printed
    assert list(work_parent.iterdir()) == []


@pytest.mark.parametrize(
    "argv",
    [[], ["7", "8"], ["-7"], ["7a"], ["07"], ["\u0667"], ["--model", "x"], ["7", "--sandbox"]],
)
def test_refuses_anything_but_one_pr_number(
    make_settings: Make, repo: Any, argv: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(argv, make_settings()) == 1
    assert capsys.readouterr().out.startswith("not run: give one pull request number")
    assert repo.commands == []


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"is_terminal": lambda: False}, "an interactive terminal is needed"),
        ({"ask": lambda question: "yes"}, "not confirmed"),
        ({"ask": lambda question: "8"}, "not confirmed"),
        ({"ask": lambda question: ""}, "not confirmed"),
    ],
)
def test_needs_the_owner_at_a_terminal(
    make_settings: Make,
    repo: Any,
    codex: Any,
    changes: dict[str, Any],
    reason: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert main(["7"], make_settings(**changes)) == 1
    assert capsys.readouterr().out == f"not run: {reason}\n"
    assert repo.commands == []
    assert codex.calls() == []


def test_end_of_input_is_not_a_confirmation(make_settings: Make, repo: Any) -> None:
    def closed(question: str) -> str:
        raise EOFError

    assert main(["7"], make_settings(ask=closed)) == 1
    assert repo.commands == []


def start_script(command: list[str]) -> subprocess.CompletedProcess[str]:
    """Start the script as a program; with no terminal it stops before doing anything."""
    env = {key: value for key, value in os.environ.items() if key != "CLAUDECODE"}
    return subprocess.run(
        [sys.executable, "-B", *command],
        input="7\n",
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )


def test_run_without_a_terminal_is_refused() -> None:
    result = start_script(["-I", str(SCRIPT), "7"])
    assert result.returncode == 1
    assert result.stdout == "not run: an interactive terminal is needed\n"


def script_copy(folder: Path) -> Path:
    for name in PINNED_FILES:
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(SCRIPT.parents[1] / name, folder / name)
    return folder / "scripts"


# msvcrt does not exist here, so a standard module's optional import of it searches the path.
PLANTED = ["secrets", "socket", "tempfile", "shutil", "subprocess", "json", "signal", "msvcrt"]


def plant(path: Path, marker: Path) -> None:
    path.write_text(f"open({str(marker)!r}, 'w').close()\n", encoding="utf-8")


@pytest.mark.parametrize("name", PLANTED)
def test_a_file_beside_the_script_never_runs(tmp_path: Path, name: str) -> None:
    scripts = script_copy(tmp_path)
    plant(scripts / f"{name}.py", tmp_path / "ran")
    result = start_script(["-I", str(scripts / "outside_review.py"), "7"])
    assert result.stdout == "not run: an interactive terminal is needed\n"
    assert not (tmp_path / "ran").exists()


@pytest.mark.parametrize(
    "name",
    [
        "outside_review_source",
        "outside_review_codex",
        "outside_review_store",
        "outside_review_report",
    ],
)
def test_a_planted_cache_file_never_runs(tmp_path: Path, name: str) -> None:
    scripts = script_copy(tmp_path)
    source = tmp_path / "planted.py"
    plant(source, tmp_path / "ran")
    cached = scripts / "__pycache__" / f"{name}.{sys.implementation.cache_tag}.pyc"
    # "Unchecked" tells Python to use the cache without comparing it with the source.
    mode = py_compile.PycInvalidationMode.UNCHECKED_HASH
    py_compile.compile(str(source), cfile=str(cached), invalidation_mode=mode)
    result = start_script(["-I", str(scripts / "outside_review.py"), "7"])
    assert result.stdout == "not run: an interactive terminal is needed\n"
    assert not (tmp_path / "ran").exists()


def test_the_script_keeps_the_bytes_it_started_with(tmp_path: Path) -> None:
    scripts = script_copy(tmp_path)
    driver = f"""
import runpy, sys
from pathlib import Path

sys.exit = lambda code=0: None
made = runpy.run_path({str(scripts / "outside_review.py")!r}, run_name="__main__")
paths = [Path({str(tmp_path)!r}) / name for name in made["PINNED_FILES"]]
before = [path.read_bytes() for path in paths]
for path in paths:
    path.write_bytes(b"changed")
loaded = made["default_settings"]().loaded
print([loaded[name] for name in made["PINNED_FILES"]] == before)
"""
    result = start_script(["-I", "-c", driver])
    assert result.stdout.splitlines()[-1:] == ["True"], result.stderr


def test_refuses_to_start_without_isolated_mode(tmp_path: Path) -> None:
    scripts = script_copy(tmp_path)
    for name in PLANTED:
        plant(scripts / f"{name}.py", tmp_path / "ran")
    result = start_script([str(scripts / "outside_review.py"), "7"])
    assert result.returncode == 1
    assert result.stdout.startswith("not run: start it as: python3 -I scripts/outside_review.py")
    assert not (tmp_path / "ran").exists()


def test_an_older_python_is_refused_with_a_clear_message() -> None:
    code = (
        "import runpy, sys; sys.version_info = (3, 11, 9); "
        f"runpy.run_path({str(SCRIPT)!r}, run_name='__main__')"
    )
    result = start_script(["-I", "-c", code])
    assert result.returncode == 1
    assert result.stdout.startswith("not run: Python 3.12 or later is needed, this is 3.11")


@pytest.mark.parametrize("value", ["1", ""])
def test_refuses_inside_an_agent_session(
    make_settings: Make, repo: Any, capsys: pytest.CaptureFixture[str], value: str
) -> None:
    asked: list[str] = []
    environ = {"PATH": os.environ["PATH"], "HOME": "/h", "CLAUDECODE": value}
    assert main(["7"], make_settings(environ=environ, ask=asked.append)) == 1
    assert capsys.readouterr().out.startswith("not run: CLAUDECODE is set")
    assert asked == []
    assert repo.commands == []


@pytest.mark.parametrize(
    ("behaviour", "code"),
    [({"stderr": "MADE-UP-ERROR"}, 0), ({"stderr": "MADE-UP-ERROR", "code": 2}, 1)],
    ids=["completed", "not run"],
)
def test_keeps_the_event_log_and_error_output(
    make_settings: Make,
    codex: Any,
    capsys: pytest.CaptureFixture[str],
    behaviour: dict[str, Any],
    code: int,
) -> None:
    codex.behave(**behaviour)
    settings = make_settings()
    assert main(["7"], settings) == code
    [path] = results(settings, "*.json")
    [events] = results(settings, "*.events.jsonl")
    [errors] = results(settings, "*.stderr.txt")
    assert events.name == f"{path.stem}.events.jsonl"
    assert errors.name == f"{path.stem}.stderr.txt"
    assert '"turn.completed"' in events.read_text()
    assert "MADE-UP-ERROR" in errors.read_text()
    assert stat.S_IMODE(events.stat().st_mode) == 0o600
    assert stat.S_IMODE(errors.stat().st_mode) == 0o600
    assert not events.is_relative_to(settings.root)
    assert "MADE-UP-ERROR" not in capsys.readouterr().out


def test_kept_logs_are_cut_at_the_size_limit(
    make_settings: Make, codex: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("outside_review.MAX_EVENT_BYTES", 10)
    codex.behave(stderr="x" * 100)
    settings = make_settings()
    assert main(["7"], settings) == 0
    [errors] = results(settings, "*.stderr.txt")
    assert errors.read_text() == "x" * 10


def test_an_oversized_event_log_is_not_run(
    make_settings: Make, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("outside_review_codex.MAX_EVENT_BYTES", 10)
    assert main(["7"], make_settings()) == 1
    line = not_run_line(capsys.readouterr().out)
    assert line.startswith("not run: events is over the size limit")
    assert "called" in words(line)


@pytest.mark.parametrize(
    "name", ["OPENAI_API_KEY", "CODEX_API_KEY", "CODEX_ACCESS_TOKEN", "AZURE_OPENAI_API_KEY"]
)
def test_refuses_when_an_api_credential_is_set(
    make_settings: Make,
    repo: Any,
    codex: Any,
    name: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    settings = make_settings(environ={"PATH": os.environ["PATH"], name: ""})
    assert main(["7"], settings) == 1
    assert f"{name} is set" in capsys.readouterr().out
    assert repo.commands == []
    assert codex.calls() == []


def test_refuses_a_state_folder_inside_the_repository(make_settings: Make, repo: Any) -> None:
    assert main(["7"], make_settings(state=repo.root / "state")) == 1
    assert not (repo.root / "state").exists()
    assert repo.commands == []


@pytest.mark.parametrize(
    ("behaviour", "reason"),
    [
        ({"code": 2}, "exit 2"),
        ({"code": 1, "stderr": "You hit your usage limit."}, "usage limit"),
        ({"answer": None}, "empty output: no answer"),
        ({"answer": "  \n"}, "empty output"),
        ({"answer": "All fine."}, "missing or malformed verdict"),
        ({"answer": "VERDICT: LOOKS GOOD {head}"}, "missing or malformed verdict"),
        ({"answer": "VERDICT: NO_FINDINGS {head}\nand more"}, "missing or malformed verdict"),
        ({"answer": "VERDICT: NO_FINDINGS " + "0" * 40}, "the verdict names another commit"),
        ({"answer": "VERDICT: NOT_REVIEWED {head}"}, "codex says it did not review the change"),
        (
            {"answer": "{marker}\nVERDICT: NO_FINDINGS {head}"},
            "the answer repeats the diff marker",
        ),
        (
            {"events": [{"type": "item.completed", "item": {"status": "declined"}}]},
            "refused action",
        ),
        ({"events": [{"type": "turn.failed"}]}, "codex reported an error"),
        ({"events": [{"type": "error"}, {"type": "turn.completed"}]}, "codex reported an error"),
        ({"events": [{"type": "turn.started"}]}, "the run did not complete"),
        ({"events": []}, "the run did not complete"),
        ({"answer": "x" * 200_001}, "answer is over the size limit"),
    ],
)
def test_bad_run_is_not_run_and_is_not_retried(
    make_settings: Make,
    codex: Any,
    work_parent: Path,
    behaviour: dict[str, Any],
    reason: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    codex.behave(**behaviour)
    settings = make_settings()
    assert main(["7"], settings) == 1
    out = capsys.readouterr().out
    line = not_run_line(out)
    assert line.startswith(f"not run: {reason}")
    assert "called" in words(line)
    [saved] = results(settings, "*.json")
    assert str(saved) in out
    assert record(settings)["result"] == "not_run"
    assert record(settings)["reason"] == reason
    assert results(settings, "*.md") == []
    assert len(codex.calls("exec")) == 1
    assert list(work_parent.iterdir()) == []


def _is_running(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def _wait_until_gone(pid: int) -> bool:
    deadline = time.monotonic() + 5
    while _is_running(pid) and time.monotonic() < deadline:
        time.sleep(0.02)
    return not _is_running(pid)


@pytest.mark.parametrize("sleep", [30, 0], ids=["timeout", "normal exit"])
def test_child_processes_do_not_outlive_the_call(
    make_settings: Make, codex: Any, sleep: int
) -> None:
    codex.behave(child=True, sleep=sleep)
    settings = make_settings(timeout=2)
    assert main(["7"], settings) == (1 if sleep else 0)
    assert record(settings)["result"] == ("not_run" if sleep else "completed")
    assert record(settings).get("reason") == ("timeout" if sleep else None)
    assert _wait_until_gone(int((codex.folder / "child.pid").read_text()))


def test_ctrl_c_records_cleans_up_and_exits_130(
    make_settings: Make, work_parent: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def interrupted(*args: object, **kwargs: object) -> str:
        raise KeyboardInterrupt

    monkeypatch.setattr("outside_review.review", interrupted)
    settings = make_settings()
    assert main(["7"], settings) == 130
    assert record(settings)["reason"] == "KeyboardInterrupt"
    assert list(work_parent.iterdir()) == []


def test_cleanup_deletes_only_the_folder_it_made(
    make_settings: Make, codex: Any, work_parent: Path, repo: Any
) -> None:
    kept = work_parent / "outside-review-earlier"
    kept.mkdir()
    (kept / "file").write_text("keep")
    settings = make_settings()
    for folder in settings.outside:
        (folder / "file").write_text("keep")
    codex.behave(code=3)
    assert main(["7"], settings) == 1
    assert list(work_parent.iterdir()) == [kept]
    assert (kept / "file").read_text() == "keep"
    for folder in settings.outside:
        # The proof's own markers are gone; what was there before is not touched.
        assert [p.name for p in folder.iterdir() if p.name != "state"] == ["file"]
    assert (repo.root / "app.py").exists()


def test_cleanup_after_an_unexpected_error_shows_no_content(
    make_settings: Make,
    work_parent: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def broken(*args: object) -> None:
        raise ValueError("file content here")

    monkeypatch.setattr("outside_review.prove_sandbox", broken)
    assert main(["7"], make_settings()) == 1
    assert capsys.readouterr().out == "not run: unexpected ValueError\n"
    assert list(work_parent.iterdir()) == []


def test_every_review_of_a_day_completes_and_keeps_its_own_files(
    make_settings: Make, codex: Any
) -> None:
    # One fixed instant, so that all the runs also fall within the same second.
    instant = datetime(2030, 1, 1, 12, 0).astimezone()
    settings = make_settings(now=lambda: instant)
    assert [main(["7"], settings) for _ in range(5)] == [0, 0, 0, 0, 0]
    assert len(codex.calls("exec")) == 5
    for pattern in ("*.md", "*.json", "*.events.jsonl", "*.stderr.txt"):
        assert len(results(settings, pattern)) == 5


def test_a_run_counts_nothing(make_settings: Make) -> None:
    settings = make_settings()
    assert main(["7"], settings) == 0
    assert [path.name for path in settings.state.iterdir()] == ["results"]


def test_slots_left_by_the_old_counter_do_not_stop_a_run(make_settings: Make, codex: Any) -> None:
    settings = make_settings(now=lambda: datetime(2030, 1, 1, 12, 0).astimezone())
    runs = settings.state / "runs"
    runs.mkdir(parents=True)
    for slot in (1, 2, 3):
        (runs / f"2030-01-01.{slot}").touch()
    assert main(["7"], settings) == 0
    assert len(codex.calls("exec")) == 1


def test_a_run_that_stops_before_the_call_sends_and_records_nothing(
    make_settings: Make, codex: Any
) -> None:
    codex.behave(leaks=["control"])
    settings = make_settings()
    assert main(["7"], settings) == 1
    assert codex.calls("exec") == []
    assert results(settings, "*") == []


def assert_refused_before_the_call(
    settings: Settings, codex: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    """The run is "not run" for a stated reason, shows no path and never reaches codex."""
    code = main(["7"], settings)
    out = capsys.readouterr().out
    assert codex.calls("exec") == []
    assert code == 1
    assert out.startswith("not run: ")
    assert not out.startswith("not run: unexpected")
    assert len(out.splitlines()) == 1
    assert str(settings.state) not in out
    assert str(settings.state.resolve()) not in out


@pytest.mark.parametrize("in_its_place", ["file", "dangling link"])
def test_something_else_in_place_of_the_results_folder_refuses(
    make_settings: Make, codex: Any, capsys: pytest.CaptureFixture[str], in_its_place: str
) -> None:
    settings = make_settings()
    settings.state.mkdir(parents=True)
    path = settings.state / "results"
    if in_its_place == "file":
        path.write_text("MADE-UP-CONTENT")
    else:
        path.symlink_to(settings.state / "missing" / "folder")
    assert_refused_before_the_call(settings, codex, capsys)
    if in_its_place == "file":
        assert path.read_text() == "MADE-UP-CONTENT"


def test_a_results_folder_that_cannot_be_made_refuses(
    make_settings: Make, codex: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    settings = make_settings()
    settings.state.mkdir(parents=True)
    settings.state.chmod(0o500)
    try:
        assert_refused_before_the_call(settings, codex, capsys)
    finally:
        settings.state.chmod(0o700)


def identity_of(path: int | Path) -> str:
    """What an open descriptor and a path to the same folder have in common."""
    status = os.stat(path)
    return f"{status.st_dev}:{status.st_ino}"


def note_folder_changes(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    """Note every folder made and permission changed by this process from here on.

    An fchmod is given no path, so it is noted by the identity of what is open.
    """
    seen: list[tuple[str, str]] = []
    for name in ("mkdir", "chmod", "fchmod"):
        real = getattr(os, name)

        def noting(
            path: Any, *args: Any, _name: str = name, _real: Any = real, **kwargs: Any
        ) -> None:
            _real(path, *args, **kwargs)
            seen.append((_name, identity_of(path) if _name == "fchmod" else str(path)))

        monkeypatch.setattr(os, name, noting)
    return seen


def folder_state(folder: Path) -> tuple[int, dict[str, bytes]]:
    """The folder's mode and everything in it."""
    held = {p.name: p.read_bytes() for p in folder.iterdir()}
    return stat.S_IMODE(folder.stat().st_mode), held


@pytest.mark.parametrize("where", ["into the checkout", "elsewhere"])
def test_a_results_folder_that_is_a_link_refuses_and_changes_nothing(
    make_settings: Make,
    codex: Any,
    repo: Any,
    tmp_path: Path,
    work_parent: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    where: str,
) -> None:
    settings = make_settings()
    target = (repo.root if where == "into the checkout" else tmp_path) / "linked"
    target.mkdir()
    (target / "file").write_text("keep")
    target.chmod(0o755)
    settings.state.mkdir(parents=True)
    (settings.state / "results").symlink_to(target)
    before = folder_state(target)
    changes = note_folder_changes(monkeypatch)

    code = main(["7"], settings)

    out = capsys.readouterr().out
    assert folder_state(target) == before
    assert codex.calls("exec") == []
    assert code == 1
    assert out.startswith("not run: ")
    assert not out.startswith("not run: unexpected")
    assert len(out.splitlines()) == 1
    for path in (settings.state, settings.state.resolve(), target, target.resolve()):
        assert str(path) not in out
    assert changes == []
    assert list(work_parent.iterdir()) == []


def test_a_dangling_results_link_into_the_checkout_refuses_before_any_folder_is_made(
    make_settings: Make,
    codex: Any,
    repo: Any,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = make_settings()
    settings.state.mkdir(parents=True)
    (settings.state / "results").symlink_to(repo.root / "missing")
    changes = note_folder_changes(monkeypatch)
    assert_refused_before_the_call(settings, codex, capsys)
    assert not (repo.root / "missing").exists()
    assert changes == []


def test_a_results_folder_that_is_the_checkout_itself_refuses_and_changes_nothing(
    make_settings: Make,
    codex: Any,
    repo: Any,
    tmp_path: Path,
    work_parent: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The only way, without a link, for the results folder to lie inside the repository while
    # the state folder does not: the checkout is the state folder's "results".
    state = tmp_path / "around"
    state.mkdir()
    repo.root = repo.root.rename(state / "results")
    repo.root.chmod(0o755)
    settings = make_settings(state=state)
    before = sorted(path.name for path in repo.root.iterdir())
    changes = note_folder_changes(monkeypatch)

    assert_refused_before_the_call(settings, codex, capsys)

    assert stat.S_IMODE(repo.root.stat().st_mode) == 0o755
    assert sorted(path.name for path in repo.root.iterdir()) == before
    assert changes == []
    assert list(work_parent.iterdir()) == []


def test_guard_a_state_folder_linked_into_the_checkout_refuses(
    make_settings: Make,
    codex: Any,
    repo: Any,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = make_settings()
    target = repo.root / "linked"
    target.mkdir()
    settings.state.symlink_to(target)
    changes = note_folder_changes(monkeypatch)
    assert_refused_before_the_call(settings, codex, capsys)
    assert list(target.iterdir()) == []
    assert changes == []


def test_guard_a_state_folder_linked_to_somewhere_outside_the_checkout_is_used(
    make_settings: Make, codex: Any, tmp_path: Path
) -> None:
    settings = make_settings()
    target = tmp_path / "linked"
    target.mkdir()
    settings.state.symlink_to(target)
    assert main(["7"], settings) == 0
    assert len(codex.calls("exec")) == 1
    assert len(list((target / "results").glob("*.md"))) == 1


def in_capitals(folder: Path) -> tuple[Path, bool]:
    """The folder's name in capitals, and whether this disk takes that for the same folder."""
    other = folder.with_name(folder.name.upper())
    assert other.name != folder.name
    return other, other.exists() and other.samefile(folder)


@pytest.mark.parametrize("how", ["through a link", "directly"])
def test_a_state_folder_spelled_in_another_case_is_refused_only_if_it_is_in_the_checkout(
    make_settings: Make,
    codex: Any,
    repo: Any,
    work_parent: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    how: str,
) -> None:
    target = repo.root / "linked"
    target.mkdir()
    target.chmod(0o755)
    other, same_folder = in_capitals(repo.root)
    spelled = other / "linked"
    if not same_folder:
        spelled.mkdir(parents=True)  # A folder of its own, outside the checkout.
    if how == "directly":
        settings = make_settings(state=spelled)
    else:
        settings = make_settings()
        settings.state.symlink_to(spelled)
    changes = note_folder_changes(monkeypatch)

    if same_folder:
        assert_refused_before_the_call(settings, codex, capsys)
        assert changes == []
    else:
        assert main(["7"], settings) == 0
        assert len(codex.calls("exec")) == 1
        assert len(list((spelled / "results").glob("*.md"))) == 1

    assert folder_state(target) == (0o755, {})
    assert list(work_parent.iterdir()) == []


def test_a_checkout_named_like_the_results_folder_is_refused_only_if_it_is_that_folder(
    make_settings: Make,
    codex: Any,
    repo: Any,
    tmp_path: Path,
    work_parent: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = tmp_path / "around"
    state.mkdir()
    repo.root = repo.root.rename(state / "Results")
    repo.root.chmod(0o755)
    # The checkout is "Results"; the script's folder is "results".
    _, same_folder = in_capitals(state / "results")
    settings = make_settings(state=state)
    before = sorted(path.name for path in repo.root.iterdir())
    changes = note_folder_changes(monkeypatch)

    if same_folder:
        assert_refused_before_the_call(settings, codex, capsys)
        assert changes == []
    else:
        assert main(["7"], settings) == 0
        assert len(codex.calls("exec")) == 1
        assert len(list((state / "results").glob("*.md"))) == 1

    assert stat.S_IMODE(repo.root.stat().st_mode) == 0o755
    assert sorted(path.name for path in repo.root.iterdir()) == before
    assert list(work_parent.iterdir()) == []


@pytest.mark.parametrize("where", ["into the checkout", "elsewhere"])
def test_a_results_folder_swapped_for_a_link_during_the_run_refuses(
    make_settings: Make,
    codex: Any,
    repo: Any,
    tmp_path: Path,
    work_parent: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    where: str,
) -> None:
    settings = make_settings()
    folder = settings.state / "results"
    folder.mkdir(parents=True)
    target = (repo.root if where == "into the checkout" else tmp_path) / "linked"
    target.mkdir()
    (target / "file").write_text("keep")
    target.chmod(0o755)
    before = folder_state(target)
    prove = outside_review.prove_sandbox

    def swap_after_the_proof(*args: Any) -> None:
        prove(*args)
        folder.rmdir()
        folder.symlink_to(target)

    monkeypatch.setattr(outside_review, "prove_sandbox", swap_after_the_proof)

    assert main(["7"], settings) == 1

    # Other checks refuse this too, so only the reason shows that the link check did.
    assert capsys.readouterr().out == "not run: the results folder is a link\n"
    assert codex.calls("exec") == []
    assert folder.is_symlink()  # The swap did happen.
    assert folder_state(target) == before
    assert list(work_parent.iterdir()) == []


def test_a_state_folder_swapped_for_a_link_into_the_checkout_during_the_run_refuses(
    make_settings: Make,
    codex: Any,
    repo: Any,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = make_settings()
    settings.state.mkdir(parents=True)
    target = repo.root / "linked"
    target.mkdir()
    prove = outside_review.prove_sandbox

    def swap_after_the_proof(*args: Any) -> None:
        prove(*args)
        settings.state.rmdir()
        settings.state.symlink_to(target)

    monkeypatch.setattr(outside_review, "prove_sandbox", swap_after_the_proof)

    assert main(["7"], settings) == 1

    assert capsys.readouterr().out == "not run: the state folder is inside the repository\n"
    assert codex.calls("exec") == []

    assert list(target.iterdir()) == []


def swap_before_the_first(
    monkeypatch: pytest.MonkeyPatch,
    call: str,
    wanted: Callable[..., bool],
    folder: Path,
    target: Path,
) -> None:
    """Put a link to `target` where the empty `folder` is, just before a matching os call."""
    real = getattr(os, call)
    waiting = [True]

    def swapping(path: Any, *args: Any, **kwargs: Any) -> Any:
        if waiting and wanted(Path(os.fsdecode(path)), *args):
            waiting.clear()
            folder.rmdir()
            folder.symlink_to(target)
        return real(path, *args, **kwargs)

    monkeypatch.setattr(os, call, swapping)


def everything_in(folder: Path) -> dict[str, tuple[int, bytes | None]]:
    """The mode of the folder and of all in it, with what each file holds."""
    return {
        path.relative_to(folder).as_posix(): (
            stat.S_IMODE(path.stat().st_mode),
            None if path.is_dir() else path.read_bytes(),
        )
        for path in (folder, *folder.rglob("*"))
    }


def assert_stated_refusal(code: int, out: str, codex: Any, *hidden: Path) -> None:
    assert codex.calls("exec") == []
    assert code == 1
    assert out.startswith("not run: ")
    assert not out.startswith("not run: unexpected")
    assert len(out.splitlines()) == 1
    assert [path for path in hidden if str(path) in out] == []


@pytest.mark.parametrize("where", ["into the checkout", "elsewhere"])
def test_a_link_put_in_place_just_before_the_sent_record_refuses(
    make_settings: Make,
    codex: Any,
    repo: Any,
    tmp_path: Path,
    work_parent: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    where: str,
) -> None:
    settings = make_settings()
    folder = settings.state / "results"
    folder.mkdir(parents=True)
    target = (repo.root if where == "into the checkout" else tmp_path) / "linked"
    target.mkdir()
    (target / "file").write_text("keep")
    target.chmod(0o755)
    before = everything_in(target)

    def creates_a_record(path: Path, flags: int, *args: object) -> bool:
        return bool(flags & os.O_CREAT) and path.name.endswith(".json")

    swap_before_the_first(monkeypatch, "open", creates_a_record, folder, target)

    code = main(["7"], settings)

    out = capsys.readouterr().out
    assert folder.is_symlink()  # The swap did happen.
    assert everything_in(target) == before
    assert_stated_refusal(code, out, codex, settings.state, target)
    assert list(work_parent.iterdir()) == []


@pytest.mark.parametrize("holds", ["nothing", "a results folder"])
def test_a_state_folder_link_put_in_place_just_before_the_results_folder_is_made_refuses(
    make_settings: Make,
    codex: Any,
    repo: Any,
    work_parent: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    holds: str,
) -> None:
    settings = make_settings()
    settings.state.mkdir(parents=True)
    target = repo.root / "linked"
    target.mkdir()
    if holds == "a results folder":
        (target / "results").mkdir()
        (target / "results").chmod(0o755)
    before = everything_in(target)

    def makes_the_results_folder(path: Path, *args: object) -> bool:
        return path.name == "results"

    swap_before_the_first(monkeypatch, "mkdir", makes_the_results_folder, settings.state, target)

    code = main(["7"], settings)

    out = capsys.readouterr().out
    assert settings.state.is_symlink()  # The swap did happen.
    assert everything_in(target) == before
    assert_stated_refusal(code, out, codex, settings.state, target)
    assert list(work_parent.iterdir()) == []


def test_a_link_that_gets_past_the_check_does_not_change_its_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # As if the link were put there just after the check.
    monkeypatch.setattr(outside_review_store, "check_result_places", lambda state, root: None)
    target = tmp_path / "linked"
    target.mkdir()
    target.chmod(0o755)
    (tmp_path / "state").mkdir()
    (tmp_path / "state" / "results").symlink_to(target)

    with pytest.raises(OSError):
        outside_review.results_folder(tmp_path / "state", tmp_path / "checkout")

    assert stat.S_IMODE(target.stat().st_mode) == 0o755


def named(path: Any, dir_fd: int | None, folder: Path) -> Any:
    """The full path where a call names a file relative to a descriptor of `folder`."""
    if dir_fd is None or not folder.exists():
        return path
    if not os.path.samestat(os.fstat(dir_fd), folder.stat()):
        return path
    return folder / os.fsdecode(path)


def refuse_new_files(monkeypatch: pytest.MonkeyPatch, folder: Path) -> None:
    """Make writing in the folder fail as on a read-only disk.

    Permissions alone cannot show this: the script may restore the mode of its own folder.
    """
    real_open, real_os_open, real_access = builtins.open, os.open, os.access

    def inside(path: object) -> bool:
        if not isinstance(path, str | os.PathLike):
            return False
        target = Path(os.fsdecode(path))
        return folder in (target, target.parent)

    def fail() -> None:
        raise OSError(errno.EROFS, "Read-only file system", str(folder))

    def fake_open(file: Any, mode: str = "r", *args: Any, **kwargs: Any) -> Any:
        if inside(file) and set(mode) & set("wax+"):
            fail()
        return real_open(file, mode, *args, **kwargs)

    def fake_os_open(path: Any, flags: int, *args: Any, **kwargs: Any) -> int:
        full = named(path, kwargs.get("dir_fd"), folder)
        if inside(full) and flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT):
            fail()
        return real_os_open(path, flags, *args, **kwargs)

    def fake_access(path: Any, mode: int, *args: Any, **kwargs: Any) -> bool:
        if inside(path) and mode & os.W_OK:
            return False
        return real_access(path, mode, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", fake_open)
    monkeypatch.setattr(io, "open", fake_open)
    monkeypatch.setattr(os, "open", fake_os_open)
    monkeypatch.setattr(os, "access", fake_access)


def test_a_results_folder_that_takes_no_new_files_refuses(
    make_settings: Make,
    codex: Any,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = make_settings()
    folder = settings.state / "results"
    folder.mkdir(parents=True)
    refuse_new_files(monkeypatch, folder)
    assert_refused_before_the_call(settings, codex, capsys)
    assert list(folder.iterdir()) == []


@pytest.mark.parametrize(
    ("behaviour", "code", "endings"),
    [
        ({}, 0, [".events.jsonl", ".json", ".md", ".stderr.txt"]),
        ({"code": 2}, 1, [".events.jsonl", ".json", ".stderr.txt"]),
    ],
    ids=["completed", "not run"],
)
def test_the_results_folder_holds_only_the_files_of_the_run(
    make_settings: Make, codex: Any, behaviour: dict[str, Any], code: int, endings: list[str]
) -> None:
    codex.behave(**behaviour)
    settings = make_settings()
    assert main(["7"], settings) == code
    [saved] = results(settings, "*.json")
    names = sorted(path.name for path in (settings.state / "results").iterdir())
    assert names == [f"{saved.stem}{ending}" for ending in endings]


@pytest.mark.parametrize("code", [0, 2], ids=["completed", "not run"])
def test_an_open_results_folder_is_made_owner_only(
    make_settings: Make, codex: Any, code: int
) -> None:
    codex.behave(code=code)
    settings = make_settings()
    folder = settings.state / "results"
    folder.mkdir(parents=True)
    folder.chmod(0o755)
    main(["7"], settings)
    assert len(codex.calls("exec")) == 1
    assert stat.S_IMODE(folder.stat().st_mode) == 0o700


def test_default_state_is_in_the_home_folder_not_the_repository(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A temp folder of its own, so it cannot be mistaken for /tmp.
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path))
    settings = default_settings()
    assert tmp_path in settings.outside
    assert not settings.state.is_relative_to(settings.root)
    assert settings.state.is_relative_to(Path.home())
    assert {Path("/tmp"), Path("/var/tmp"), Path.home()} <= set(settings.outside)


ANSWER = "SECRET-FINDING-TEXT\nVERDICT: FINDINGS {head}\n"
EVERY_FILE: tuple[str, ...] = ()


def records(settings: Settings) -> list[dict[str, Any]]:
    """Every run record on disk; one that cannot be parsed counts as saying nothing."""
    found = []
    for path in results(settings, "*.json"):
        try:
            found.append(json.loads(path.read_text()))
        except ValueError:
            found.append({})
    return found


class _FullHandle:
    """A file that opened normally and then takes no data."""

    def __init__(self, handle: Any, failure: BaseException) -> None:
        self._handle = handle
        self._failure = failure

    def write(self, data: object) -> int:
        raise self._failure

    def __enter__(self) -> "_FullHandle":
        return self

    def __exit__(self, *args: object) -> None:
        self._handle.close()

    def __getattr__(self, name: str) -> Any:
        return getattr(self._handle, name)


class _UnclosableHandle(_FullHandle):
    """A file that takes the data and then fails when it is closed."""

    def write(self, data: object) -> int:
        return self._handle.write(data)

    def __exit__(self, *args: object) -> None:
        super().__exit__(*args)
        raise self._failure


def break_disk(
    monkeypatch: pytest.MonkeyPatch,
    folder: Path,
    *,
    only: tuple[str, ...] = EVERY_FILE,
    stage: str = "write",
    error: int | BaseException = errno.ENOSPC,
) -> None:
    """Files in `folder` can still be created, but writing them (or flushing or closing) fails.

    `only` limits this to the files with these endings; what a partial file adds to the name,
    with or without a random part, is ignored.
    `error` is an error number, or the exception to raise.
    """
    failure = OSError(error, os.strerror(error)) if isinstance(error, int) else error
    real_open, real_os_open = builtins.open, os.open
    real_write, real_fsync, real_copyfile = os.write, os.fsync, shutil.copyfile
    broken: set[tuple[int, int]] = set()

    def hit(path: object) -> bool:
        if not isinstance(path, str | os.PathLike):
            return False
        target = Path(os.fsdecode(path))
        name = re.sub(r"(\.[0-9a-f]{16})?\.partial$", "", target.name)
        return target.parent == folder and (not only or name.endswith(only))

    def identity(descriptor: int) -> tuple[int, int]:
        status = os.fstat(descriptor)
        return status.st_dev, status.st_ino

    def fail() -> None:
        raise failure

    def fake_open(file: Any, mode: str = "r", *args: Any, **kwargs: Any) -> Any:
        handle = real_open(file, mode, *args, **kwargs)
        writing = bool(set(mode) & set("wax+"))
        if writing and (hit(file) or (isinstance(file, int) and identity(file) in broken)):
            broken.add(identity(handle.fileno()))
            broken_handle = {"write": _FullHandle, "close": _UnclosableHandle}.get(stage)
            return broken_handle(handle, failure) if broken_handle else handle
        return handle

    def fake_os_open(path: Any, flags: int, *args: Any, **kwargs: Any) -> int:
        descriptor = real_os_open(path, flags, *args, **kwargs)
        full = named(path, kwargs.get("dir_fd"), folder)
        if hit(full) and flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT):
            broken.add(identity(descriptor))
        return descriptor

    def fake_write(descriptor: int, data: Any) -> int:
        if stage == "write" and identity(descriptor) in broken:
            fail()
        return real_write(descriptor, data)

    def fake_fsync(descriptor: Any) -> None:
        number = descriptor if isinstance(descriptor, int) else descriptor.fileno()
        if stage == "fsync" and identity(number) in broken:
            fail()
        real_fsync(descriptor)

    def fake_copyfile(source: Any, target: Any, *args: Any, **kwargs: Any) -> Any:
        if hit(target):
            fail()
        return real_copyfile(source, target, *args, **kwargs)

    def moving_into(real: Callable[..., None]) -> Callable[..., None]:
        def fake(source: Any, target: Any, *args: Any, **kwargs: Any) -> None:
            if stage == "write" and hit(named(target, kwargs.get("dst_dir_fd"), folder)):
                fail()
            real(source, target, *args, **kwargs)

        return fake

    monkeypatch.setattr(builtins, "open", fake_open)
    monkeypatch.setattr(io, "open", fake_open)
    monkeypatch.setattr(os, "open", fake_os_open)
    monkeypatch.setattr(os, "write", fake_write)
    monkeypatch.setattr(os, "fsync", fake_fsync)
    monkeypatch.setattr(shutil, "copyfile", fake_copyfile)
    for name in ("replace", "rename", "link"):
        monkeypatch.setattr(os, name, moving_into(getattr(os, name)))


def after_the_call(monkeypatch: pytest.MonkeyPatch, then: Callable[[], None]) -> None:
    """Run `then` once codex has been called, whether that call succeeded or not."""
    real = outside_review.review

    def wrapped(*args: Any, **kwargs: Any) -> str:
        try:
            return real(*args, **kwargs)
        finally:
            then()

    monkeypatch.setattr(outside_review, "review", wrapped)


def break_results_after_the_call(
    monkeypatch: pytest.MonkeyPatch, settings: Settings, only: tuple[str, ...]
) -> None:
    folder = settings.state / "results"
    after_the_call(monkeypatch, lambda: break_disk(monkeypatch, folder, only=only))


def test_a_sent_record_is_on_disk_when_codex_is_called(
    make_settings: Make, repo: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    instant = datetime(2030, 1, 1, 12, 0).astimezone()
    settings = make_settings(now=lambda: instant)
    seen: list[tuple[int, dict[str, Any]]] = []
    real = outside_review.review

    def looking(*args: Any, **kwargs: Any) -> str:
        for path in results(settings, "*.json"):
            seen.append((stat.S_IMODE(path.stat().st_mode), json.loads(path.read_text())))
        return real(*args, **kwargs)

    monkeypatch.setattr(outside_review, "review", looking)
    assert main(["7"], settings) == 0
    expected = {"pr": 7, "head": repo.head, "time": instant.isoformat(), "result": "sent"}
    assert seen == [(0o600, expected)]


def test_the_sent_record_stays_when_every_later_save_fails(
    make_settings: Make, codex: Any, repo: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = make_settings()
    break_results_after_the_call(monkeypatch, settings, EVERY_FILE)
    main(["7"], settings)
    assert len(codex.calls("exec")) == 1
    assert [(made.get("result"), made.get("head")) for made in records(settings)] == [
        ("sent", repo.head)
    ]


@pytest.mark.parametrize("error", [errno.ENOSPC, errno.EDQUOT], ids=["disk full", "quota"])
@pytest.mark.parametrize("stage", ["write", "fsync"])
def test_a_sent_record_that_cannot_be_stored_stops_before_the_call(
    make_settings: Make,
    codex: Any,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    stage: str,
    error: int,
) -> None:
    settings = make_settings()
    break_disk(monkeypatch, settings.state / "results", stage=stage, error=error)
    assert_refused_before_the_call(settings, codex, capsys)
    assert [p for p in results(settings, "*") if b'"sent"' in p.read_bytes()] == []


def paths_named_in(text: str) -> list[Path]:
    return [Path(found.rstrip(".,;:)")) for found in re.findall(r"/[^\s'\"]+", text)]


@pytest.mark.parametrize(
    "failing",
    [(".md",), (".events.jsonl",), (".stderr.txt",), (".json",), EVERY_FILE],
    ids=["findings", "event log", "error output", "record", "everything"],
)
def test_an_answer_that_cannot_be_saved_is_kept_and_reported(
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

    captured = capsys.readouterr()
    said = captured.out.lower()
    assert "not run" not in said
    assert "result=completed" not in said
    assert "codex" in said
    assert "called" in said
    assert "saved" in said
    assert "SECRET-FINDING-TEXT" not in captured.out + captured.err
    expected = ANSWER.replace("{head}", repo.head)
    kept = [p for p in paths_named_in(captured.out) if p.is_file() and p.read_text() == expected]
    assert kept, f"no named path holds the answer: {captured.out!r}"
    assert stat.S_IMODE(kept[0].stat().st_mode) == 0o600
    assert stat.S_IMODE(kept[0].parent.stat().st_mode) == 0o700
    assert not kept[0].resolve().is_relative_to(repo.root.resolve())
    assert "completed" not in [made.get("result") for made in records(settings)]
    left = {path.name for path in work_parent.rglob("*")}
    assert left.isdisjoint({"copy", "proof_home", "app.py"})


@pytest.mark.parametrize(
    "failing",
    [(".events.jsonl",), (".stderr.txt",), (".json",), EVERY_FILE],
    ids=["event log", "error output", "record", "everything"],
)
@pytest.mark.parametrize(
    ("behaviour", "reason"),
    [
        ({"code": 1, "stderr": "You hit your usage limit."}, "usage limit"),
        ({"answer": "All fine."}, "missing or malformed verdict"),
    ],
    ids=["usage limit", "bad verdict"],
)
def test_the_reason_of_a_failed_run_survives_a_failed_save(
    make_settings: Make,
    codex: Any,
    work_parent: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    behaviour: dict[str, Any],
    reason: str,
    failing: tuple[str, ...],
) -> None:
    codex.behave(**behaviour)
    settings = make_settings()
    break_results_after_the_call(monkeypatch, settings, failing)
    assert main(["7"], settings) == 1
    assert reason in capsys.readouterr().out
    saved = [made.get("result") for made in records(settings)]
    assert saved in (["sent"], ["not_run"])
    left = {path.name for path in work_parent.rglob("*")}
    assert left.isdisjoint({"copy", "proof_home", "app.py"})


def test_an_interrupted_run_still_exits_130_when_saving_fails(
    make_settings: Make, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = make_settings()

    def interrupted(*args: object, **kwargs: object) -> str:
        break_disk(monkeypatch, settings.state / "results")
        raise KeyboardInterrupt

    monkeypatch.setattr(outside_review, "review", interrupted)
    assert main(["7"], settings) == 130
    assert "interrupt" in capsys.readouterr().out.lower()


def test_an_interrupt_while_saving_the_answer_exits_130(
    make_settings: Make,
    repo: Any,
    codex: Any,
    work_parent: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    codex.behave(answer=ANSWER)

    def interrupt() -> None:
        def stop(source: object, target: object, **folders: object) -> None:
            raise KeyboardInterrupt

        monkeypatch.setattr(os, "replace", stop)

    after_the_call(monkeypatch, interrupt)
    assert main(["7"], make_settings()) == 130
    out = capsys.readouterr().out
    assert "not run" not in out
    assert "could not be saved" in out
    assert "SECRET-FINDING-TEXT" not in out
    [kept] = [path for path in paths_named_in(out) if path.is_file()]
    assert kept.read_text() == ANSWER.replace("{head}", repo.head)
    assert stat.S_IMODE(kept.stat().st_mode) == 0o600
    assert [path for path in work_parent.rglob("*") if path.is_file()] == [kept]
    assert {path.name for path in work_parent.rglob("*")}.isdisjoint({"copy", "proof_home"})


def force_suffixes(monkeypatch: pytest.MonkeyPatch, *suffixes: str) -> None:
    """Hand out these file name suffixes in order; markers and proof names stay random."""
    real = outside_review.secrets.token_hex
    waiting = iter(suffixes)

    def fake(size: int | None = None) -> str:
        return real(size) if size in (8, 16) else next(waiting)

    monkeypatch.setattr(outside_review.secrets, "token_hex", fake)


def assert_both_runs_kept(settings: Settings) -> None:
    for ending in (".json", ".md", ".events.jsonl", ".stderr.txt"):
        names = [path.name.removesuffix(ending) for path in results(settings, f"*{ending}")]
        assert [name.rsplit("-", 1)[-1] for name in names] == ["aaaaaa", "bbbbbb"]
    assert [made["result"] for made in records(settings)] == ["completed", "completed"]
    texts = [path.read_text() for path in results(settings, "*.md")]
    errors = [path.read_text().strip() for path in results(settings, "*.stderr.txt")]
    assert sorted(text.splitlines()[0] for text in texts) == ["FIRST", "SECOND"]
    assert sorted(errors) == ["FIRST", "SECOND"]


def answering(codex: Any, word: str) -> None:
    codex.behave(answer=f"{word}\nVERDICT: FINDINGS {{head}}\n", stderr=word)


def test_a_name_collision_does_not_overwrite_an_earlier_run(
    make_settings: Make, codex: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    instant = datetime(2030, 1, 1, 12, 0).astimezone()
    settings = make_settings(now=lambda: instant)
    force_suffixes(monkeypatch, "aaaaaa", "aaaaaa", "bbbbbb")
    answering(codex, "FIRST")
    assert main(["7"], settings) == 0
    answering(codex, "SECOND")
    assert main(["7"], settings) == 0
    assert_both_runs_kept(settings)


def test_overlapping_runs_with_the_same_name_keep_their_own_files(
    make_settings: Make, codex: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    instant = datetime(2030, 1, 1, 12, 0).astimezone()
    settings = make_settings(now=lambda: instant)
    force_suffixes(monkeypatch, "aaaaaa", "aaaaaa", "bbbbbb")
    real = outside_review.review
    inner: list[int] = []

    def overlapped(*args: Any, **kwargs: Any) -> str:
        answer = real(*args, **kwargs)
        monkeypatch.setattr(outside_review, "review", real)
        # A second run starts and finishes while the first has not saved its answer yet.
        answering(codex, "SECOND")
        inner.append(main(["7"], settings))
        return answer

    monkeypatch.setattr(outside_review, "review", overlapped)
    answering(codex, "FIRST")
    assert main(["7"], settings) == 0
    assert inner == [0]
    assert_both_runs_kept(settings)


def test_a_record_already_under_the_drawn_name_is_left_alone(
    make_settings: Make, repo: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    instant = datetime(2030, 1, 1, 12, 0).astimezone()
    settings = make_settings(now=lambda: instant)
    folder = settings.state / "results"
    folder.mkdir(parents=True)
    earlier = folder / f"pr7-{repo.head[:12]}-{instant:%Y%m%dT%H%M%S}-aaaaaa.json"
    earlier.write_text("EARLIER-RECORD")
    force_suffixes(monkeypatch, "aaaaaa", "bbbbbb")
    assert main(["7"], settings) == 0
    assert earlier.read_text() == "EARLIER-RECORD"
    [findings] = results(settings, "*.md")
    assert findings.stem.endswith("-bbbbbb")


def earlier_name(settings: Settings, repo: Any, instant: datetime) -> Path:
    """The path, without its ending, of a run that drew the suffix "aaaaaa" at this instant."""
    folder = settings.state / "results"
    folder.mkdir(parents=True)
    return folder / f"pr7-{repo.head[:12]}-{instant:%Y%m%dT%H%M%S}-aaaaaa"


@pytest.mark.parametrize("ending", [".json", ".md", ".events.jsonl", ".stderr.txt"])
def test_any_file_of_a_name_makes_the_run_draw_another(
    make_settings: Make, repo: Any, monkeypatch: pytest.MonkeyPatch, ending: str
) -> None:
    instant = datetime(2030, 1, 1, 12, 0).astimezone()
    settings = make_settings(now=lambda: instant)
    stem = earlier_name(settings, repo, instant)
    earlier = stem.with_name(stem.name + ending)
    earlier.write_text("EARLIER")
    force_suffixes(monkeypatch, "aaaaaa", "bbbbbb")
    assert main(["7"], settings) == 0
    assert earlier.read_text() == "EARLIER"
    made = [path.name for path in results(settings, "*-bbbbbb.*")]
    assert len(made) == 4
    assert [path.name for path in results(settings, "*-aaaaaa.*")] == [earlier.name]


def test_a_record_that_appears_after_the_name_was_checked_is_left_alone(
    make_settings: Make, repo: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    instant = datetime(2030, 1, 1, 12, 0).astimezone()
    settings = make_settings(now=lambda: instant)
    stem = earlier_name(settings, repo, instant)
    earlier = stem.with_name(stem.name + ".json")
    earlier.write_text("EARLIER-RECORD")
    # As if the other run made its record just after this one looked.
    monkeypatch.setattr(outside_review_store.RunRecord, "taken", lambda run, ending: False)
    force_suffixes(monkeypatch, "aaaaaa", "bbbbbb")
    assert main(["7"], settings) == 0
    assert earlier.read_text() == "EARLIER-RECORD"
    [findings] = results(settings, "*.md")
    assert findings.stem.endswith("-bbbbbb")


def test_no_unused_name_stops_before_the_call(
    make_settings: Make,
    codex: Any,
    repo: Any,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    instant = datetime(2030, 1, 1, 12, 0).astimezone()
    settings = make_settings(now=lambda: instant)
    stem = earlier_name(settings, repo, instant)
    earlier = stem.with_name(stem.name + ".md")
    earlier.write_text("EARLIER")
    # One more than the number of tries, all taken, then a free one that must not be reached.
    force_suffixes(monkeypatch, *["aaaaaa"] * outside_review.NAME_ATTEMPTS, "bbbbbb")
    assert_refused_before_the_call(settings, codex, capsys)
    assert [path.name for path in results(settings, "*")] == [earlier.name]


def test_an_interrupt_while_storing_the_sent_record_leaves_none(
    make_settings: Make,
    codex: Any,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def interrupted(descriptor: int) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(os, "fsync", interrupted)
    settings = make_settings()
    assert main(["7"], settings) == 130
    assert capsys.readouterr().out == "not run: interrupted\n"
    assert codex.calls("exec") == []
    assert results(settings, "*") == []


def test_the_findings_are_saved_first_and_the_record_last(
    make_settings: Make, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = make_settings()
    saved: list[str] = []
    real = os.replace

    def noting(source: Any, target: Any, **folders: Any) -> None:
        real(source, target, **folders)
        saved.append(Path(target).name.split(".", 1)[1])

    after_the_call(monkeypatch, lambda: monkeypatch.setattr(os, "replace", noting))
    assert main(["7"], settings) == 0
    assert saved == ["md", "events.jsonl", "stderr.txt", "json"]


# Once codex has been called, the output says so and where to look; "not run" is only for a
# run that codex did not answer.


def fail_in(
    monkeypatch: pytest.MonkeyPatch,
    owner: Any,
    name: str,
    error: type[BaseException],
    folder: Path,
    seen: Callable[[], None] = lambda: None,
) -> None:
    """Make `owner.name` raise for anything in `folder`, after calling `seen`."""
    real = getattr(owner, name)

    def failing(path: Any, *args: Any, **kwargs: Any) -> Any:
        if not Path(path).resolve().is_relative_to(folder.resolve()):
            return real(path, *args, **kwargs)
        seen()
        raise error

    monkeypatch.setattr(owner, name, failing)


def interrupt_at_replace(monkeypatch: pytest.MonkeyPatch, ending: str, *, after: bool) -> None:
    """Interrupt once, just before or just after a file with this ending gets its final name."""
    real = os.replace
    waiting = [True]

    def interrupted(source: Any, target: Any, **folders: Any) -> None:
        if not (waiting and str(target).endswith(ending)):
            real(source, target, **folders)
            return
        waiting.clear()
        if after:
            real(source, target, **folders)
        raise KeyboardInterrupt

    monkeypatch.setattr(os, "replace", interrupted)


def holding(out: str, text: str) -> list[Path]:
    """The files named in the output that hold exactly this text."""
    return [path for path in paths_named_in(out) if path.is_file() and path.read_text() == text]


def assert_answer_kept_and_reported(out: str, repo: Any) -> None:
    assert "not run" not in words(out)
    assert "called" in words(out)
    assert "SECRET-FINDING-TEXT" not in out
    assert holding(out, ANSWER.replace("{head}", repo.head)), f"answer not named: {out!r}"


@pytest.mark.parametrize(
    ("owner", "name", "error", "code"),
    [
        (shutil, "rmtree", KeyboardInterrupt, 130),
        (Path, "iterdir", OSError, 1),
    ],
    ids=["interrupt", "os error"],
)
def test_a_kept_answer_is_reported_before_a_cleanup_that_fails(
    make_settings: Make,
    codex: Any,
    repo: Any,
    work_parent: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    owner: Any,
    name: str,
    error: type[BaseException],
    code: int,
) -> None:
    codex.behave(answer=ANSWER)
    settings = make_settings()
    printed_before: list[str] = []

    def note() -> None:
        printed_before.append(capsys.readouterr().out)

    def break_both() -> None:
        break_disk(monkeypatch, settings.state / "results", only=(".md",))
        fail_in(monkeypatch, owner, name, error, work_parent, note)

    after_the_call(monkeypatch, break_both)
    assert main(["7"], settings) == code
    assert printed_before, "the cleanup did not reach the step that was made to fail"
    assert_answer_kept_and_reported(printed_before[0], repo)
    assert "not run" not in words("".join(printed_before) + capsys.readouterr().out)


@pytest.mark.parametrize(
    "failing",
    [(".events.jsonl",), (".stderr.txt",), (".events.jsonl", ".stderr.txt")],
    ids=["event log", "error output", "both logs"],
)
def test_findings_are_saved_when_only_a_log_cannot_be(
    make_settings: Make,
    codex: Any,
    repo: Any,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    failing: tuple[str, ...],
) -> None:
    codex.behave(answer=ANSWER)
    settings = make_settings()
    break_results_after_the_call(monkeypatch, settings, failing)
    assert main(["7"], settings) == 1
    [findings] = results(settings, "*.md")
    assert findings.read_text() == ANSWER.replace("{head}", repo.head)
    assert stat.S_IMODE(findings.stat().st_mode) == 0o600
    assert "completed" not in [made.get("result") for made in records(settings)]
    assert_answer_kept_and_reported(capsys.readouterr().out, repo)


def test_an_interrupt_while_the_answer_is_judged_keeps_the_answer(
    make_settings: Make,
    codex: Any,
    repo: Any,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    codex.behave(answer=ANSWER)

    def interrupted(*args: object) -> str:
        raise KeyboardInterrupt

    monkeypatch.setattr(outside_review, "judge_answer", interrupted)
    assert main(["7"], make_settings()) == 130
    assert_answer_kept_and_reported(capsys.readouterr().out, repo)


@pytest.mark.parametrize("ending", [".md", ".events.jsonl", ".stderr.txt", ".json"])
def test_an_interrupt_while_any_file_is_saved_keeps_the_answer(
    make_settings: Make,
    codex: Any,
    repo: Any,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    ending: str,
) -> None:
    codex.behave(answer=ANSWER)
    after_the_call(monkeypatch, lambda: interrupt_at_replace(monkeypatch, ending, after=False))
    assert main(["7"], make_settings()) == 130
    assert_answer_kept_and_reported(capsys.readouterr().out, repo)


def assert_saved_findings_named(settings: Settings, out: str) -> None:
    [findings] = results(settings, "*.md")
    assert str(findings) in out
    assert record(settings)["result"] == "completed"
    assert "not run" not in words(out)
    assert "SECRET-FINDING-TEXT" not in out


def test_an_interrupt_just_after_the_final_record_names_the_saved_findings(
    make_settings: Make,
    codex: Any,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    codex.behave(answer=ANSWER)
    settings = make_settings()
    after_the_call(monkeypatch, lambda: interrupt_at_replace(monkeypatch, ".json", after=True))
    assert main(["7"], settings) == 130
    assert_saved_findings_named(settings, capsys.readouterr().out)


def test_an_interrupt_before_the_success_line_names_the_saved_findings(
    make_settings: Make,
    codex: Any,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    codex.behave(answer=ANSWER)
    settings = make_settings()
    real = builtins.print
    waiting = [True]

    def interrupted_once(*args: Any, **kwargs: Any) -> None:
        # The first line printed once the final record says "completed".
        if waiting and [made.get("result") for made in records(settings)] == ["completed"]:
            waiting.clear()
            raise KeyboardInterrupt
        real(*args, **kwargs)

    monkeypatch.setattr(builtins, "print", interrupted_once)
    assert main(["7"], settings) == 130
    assert_saved_findings_named(settings, capsys.readouterr().out)


def test_an_interrupt_during_the_cleanup_after_success_is_not_reported_not_run(
    make_settings: Make,
    codex: Any,
    work_parent: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    codex.behave(answer=ANSWER)
    settings = make_settings()
    fail_in(monkeypatch, shutil, "rmtree", KeyboardInterrupt, work_parent)
    assert main(["7"], settings) == 130
    assert_saved_findings_named(settings, capsys.readouterr().out)


def raising(error: BaseException) -> Callable[..., Any]:
    def failing(*args: object, **kwargs: object) -> Any:
        raise error

    return failing


@pytest.mark.parametrize(
    ("target", "error", "reason", "code"),
    [
        ("outside_review.review", outside_review.NotRun("timeout"), "timeout", 1),
        ("outside_review.review", KeyboardInterrupt(), "interrupted", 130),
        ("outside_review_codex._events", RecursionError(), "unexpected RecursionError", 1),
    ],
    ids=["timeout", "interrupt", "unexpected error"],
)
def test_a_failed_call_is_not_run_but_said_to_have_been_made(
    make_settings: Make,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    target: str,
    error: BaseException,
    reason: str,
    code: int,
) -> None:
    monkeypatch.setattr(target, raising(error))
    settings = make_settings()
    assert main(["7"], settings) == code
    out = capsys.readouterr().out
    line = not_run_line(out)
    assert line.startswith(f"not run: {reason}")
    assert "called" in words(line)
    [saved] = results(settings, "*.json")
    assert str(saved) in out
    if record(settings)["result"] == "sent":
        assert "sent" in words(out)
    assert results(settings, "*.md") == []


@pytest.mark.parametrize("failing", [(".json",), EVERY_FILE], ids=["record", "everything"])
@pytest.mark.parametrize(
    ("behaviour", "reason"),
    [
        ({"code": 1, "stderr": "You hit your usage limit."}, "usage limit"),
        ({"answer": "All fine."}, "missing or malformed verdict"),
    ],
    ids=["usage limit", "bad verdict"],
)
def test_a_record_that_cannot_be_updated_is_named_and_said_to_read_sent(
    make_settings: Make,
    codex: Any,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    behaviour: dict[str, Any],
    reason: str,
    failing: tuple[str, ...],
) -> None:
    codex.behave(**behaviour)
    settings = make_settings()
    break_results_after_the_call(monkeypatch, settings, failing)
    assert main(["7"], settings) == 1
    out = capsys.readouterr().out
    line = not_run_line(out)
    assert line.startswith(f"not run: {reason}")
    assert "called" in words(line)
    [saved] = results(settings, "*.json")
    assert record(settings)["result"] == "sent"
    assert str(saved) in out
    assert "sent" in words(out)


def test_an_interrupt_while_a_failed_run_is_recorded_still_says_codex_was_called(
    make_settings: Make,
    codex: Any,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    codex.behave(code=1, stderr="You hit your usage limit.")
    settings = make_settings()
    after_the_call(monkeypatch, lambda: interrupt_at_replace(monkeypatch, ".json", after=False))
    assert main(["7"], settings) == 130
    out = capsys.readouterr().out
    assert "called" in words(not_run_line(out))
    [saved] = results(settings, "*.json")
    assert str(saved) in out
    assert "sent" in words(out)


CLEANUP_ERRORS = pytest.mark.parametrize(
    ("error", "code"), [(KeyboardInterrupt, 130), (OSError, 1)], ids=["interrupt", "os error"]
)


def left_behind(work_parent: Path) -> Path:
    [work] = work_parent.resolve().iterdir()
    return work


@pytest.mark.parametrize("error", [KeyboardInterrupt, OSError], ids=["interrupt", "os error"])
def test_a_work_folder_left_after_success_is_named(
    make_settings: Make,
    codex: Any,
    work_parent: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    error: type[BaseException],
) -> None:
    codex.behave(answer=ANSWER)
    settings = make_settings()
    fail_in(monkeypatch, shutil, "rmtree", error, work_parent)
    code = main(["7"], settings)
    # The result is saved, so an OS error here does not make the run a failure.
    assert code == (130 if error is KeyboardInterrupt else 0)
    out = capsys.readouterr().out
    assert str(left_behind(work_parent)) in out
    assert_saved_findings_named(settings, out)


@CLEANUP_ERRORS
def test_a_work_folder_left_after_a_failed_call_is_named_beside_the_reason(
    make_settings: Make,
    codex: Any,
    work_parent: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    error: type[BaseException],
    code: int,
) -> None:
    codex.behave(code=1, stderr="You hit your usage limit.")
    fail_in(monkeypatch, shutil, "rmtree", error, work_parent)
    assert main(["7"], make_settings()) == code
    out = capsys.readouterr().out
    assert str(left_behind(work_parent)) in out
    assert any(line.startswith("not run: usage limit") for line in out.splitlines())
    assert "called" in words(out)


@CLEANUP_ERRORS
def test_a_work_folder_left_before_the_call_is_named(
    make_settings: Make,
    codex: Any,
    work_parent: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    error: type[BaseException],
    code: int,
) -> None:
    codex.behave(leaks=["control"])
    fail_in(monkeypatch, shutil, "rmtree", error, work_parent)
    assert main(["7"], make_settings()) == code
    out = capsys.readouterr().out
    assert codex.calls("exec") == []
    assert str(left_behind(work_parent)) in out
    assert "not run: sandbox proof failed: control read inside" in out
    assert "called" not in words(out)


@pytest.mark.parametrize(
    ("behaviour", "changes"),
    [({"leaks": ["control"]}, {}), ({}, {"codex": None}), ({}, {"ask": lambda question: "8"})],
    ids=["failed proof", "no codex", "not confirmed"],
)
def test_a_run_stopped_before_the_call_does_not_say_codex_was_called(
    make_settings: Make,
    codex: Any,
    capsys: pytest.CaptureFixture[str],
    behaviour: dict[str, Any],
    changes: dict[str, Any],
) -> None:
    codex.behave(**behaviour)
    assert main(["7"], make_settings(**changes)) == 1
    out = capsys.readouterr().out
    assert codex.calls("exec") == []
    assert not_run_line(out)
    assert "called" not in words(out)


@pytest.mark.parametrize(
    ("target", "error", "code"),
    [
        ("outside_review_codex._events", KeyboardInterrupt(), 130),
        ("outside_review.judge_answer", RecursionError(), 1),
    ],
    ids=["interrupt inside review", "unexpected error while judging"],
)
def test_an_answer_that_was_not_checked_is_kept_and_said_so(
    make_settings: Make,
    codex: Any,
    repo: Any,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    target: str,
    error: BaseException,
    code: int,
) -> None:
    codex.behave(answer=ANSWER)
    monkeypatch.setattr(target, raising(error))
    assert main(["7"], make_settings()) == code
    out = capsys.readouterr().out
    assert_answer_kept_and_reported(out, repo)
    assert "not checked" in out


def fail_record_reads(
    monkeypatch: pytest.MonkeyPatch, folder: Path, error: type[BaseException]
) -> None:
    """Make opening a record in `folder` for reading raise."""
    real = os.open

    def failing(path: Any, flags: int, *args: Any, **kwargs: Any) -> int:
        full = Path(os.fsdecode(named(path, kwargs.get("dir_fd"), folder)))
        reading = not flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT)
        if reading and full.parent == folder and full.suffix == ".json":
            raise error
        return real(path, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", failing)


@pytest.mark.parametrize("error", [KeyboardInterrupt, OSError], ids=["interrupt", "os error"])
def test_a_record_that_cannot_be_read_back_still_gives_a_message(
    make_settings: Make,
    codex: Any,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    error: type[BaseException],
) -> None:
    codex.behave(code=1, stderr="You hit your usage limit.")
    settings = make_settings()
    folder = settings.state / "results"
    after_the_call(monkeypatch, lambda: fail_record_reads(monkeypatch, folder, error))
    assert main(["7"], settings) == (130 if error is KeyboardInterrupt else 1)
    line = not_run_line(capsys.readouterr().out)
    assert line.startswith("not run: usage limit; codex was called")
    assert 'may still read "sent"' in line
    [saved] = results(settings, "*.json")
    assert str(saved) in line


def test_an_answer_is_kept_when_its_message_cannot_be_printed(
    make_settings: Make,
    codex: Any,
    repo: Any,
    work_parent: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    codex.behave(answer=ANSWER)
    settings = make_settings()
    break_results_after_the_call(monkeypatch, settings, (".md",))
    # A closed terminal: every print fails.
    monkeypatch.setattr(builtins, "print", raising(OSError(errno.EIO, "gone")))
    assert main(["7"], settings) == 1
    [kept] = [path for path in work_parent.rglob("*") if path.is_file()]
    assert kept.read_text() == ANSWER.replace("{head}", repo.head)


# A result file that cannot be completed leaves nothing half written behind.


@pytest.fixture
def held(tmp_path: Path) -> Iterator[int]:
    """The test's folder, opened before a test replaces any os call."""
    folder = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    yield folder
    os.close(folder)


def fail_the_save(
    monkeypatch: pytest.MonkeyPatch, folder: Path, stage: str, failure: BaseException
) -> None:
    """Make saving into `folder` fail: while writing, at the close or at the final rename."""
    if stage in ("write", "close"):
        break_disk(monkeypatch, folder, stage=stage, error=failure)
        return
    for name in ("replace", "rename", "link"):
        monkeypatch.setattr(os, name, raising(failure))


@pytest.mark.parametrize("before", [{}, {"run.json": b"old"}], ids=["new file", "over a file"])
@pytest.mark.parametrize(
    "failure",
    [OSError(errno.ENOSPC, "disk full"), KeyboardInterrupt()],
    ids=["disk full", "interrupt"],
)
@pytest.mark.parametrize("stage", ["write", "close", "rename"])
def test_a_failed_save_raises_its_error_and_leaves_no_partial_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    stage: str,
    failure: BaseException,
    before: dict[str, bytes],
    held: int,
) -> None:
    for name, data in before.items():
        (tmp_path / name).write_bytes(data)
    fail_the_save(monkeypatch, tmp_path, stage, failure)

    with pytest.raises(type(failure)) as caught:
        outside_review_store.write_private("run.json", b"new", held)

    monkeypatch.undo()
    assert caught.value is failure
    assert {path.name: path.read_bytes() for path in tmp_path.iterdir()} == before


@pytest.mark.parametrize("stage", ["write", "rename"])
def test_the_save_error_is_raised_when_the_partial_file_cannot_be_removed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stage: str, held: int
) -> None:
    failure = OSError(errno.ENOSPC, "disk full")
    tried: list[str] = []

    def refuse(path: Any, *args: Any, **kwargs: Any) -> None:
        tried.append(Path(os.fsdecode(path)).name)
        raise PermissionError(errno.EACCES, "cannot remove")

    fail_the_save(monkeypatch, tmp_path, stage, failure)
    for name in ("unlink", "remove"):
        monkeypatch.setattr(os, name, refuse)

    with pytest.raises(OSError) as caught:
        outside_review_store.write_private("run.json", b"new", held)

    assert caught.value is failure
    [name] = tried
    assert re.fullmatch(r"run\.json\.[0-9a-f]{16}\.partial", name)


def someone_elses_file(path: Path) -> Path:
    path.write_bytes(b"someone else")
    path.chmod(0o644)
    return path


def assert_left_as_it_was(path: Path) -> None:
    assert path.read_bytes() == b"someone else"
    assert stat.S_IMODE(path.stat().st_mode) == 0o644


def test_a_save_leaves_another_partial_file_as_it_was(tmp_path: Path, held: int) -> None:
    other = someone_elses_file(tmp_path / "run.json.partial")

    outside_review_store.write_private("run.json", b"new", held)

    assert (tmp_path / "run.json").read_bytes() == b"new"
    assert_left_as_it_was(other)


def test_a_save_whose_partial_name_is_taken_leaves_that_file_as_it_was(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, held: int
) -> None:
    monkeypatch.setattr(outside_review_store.secrets, "token_hex", lambda size: "ab" * size)
    other = someone_elses_file(tmp_path / f"run.json.{'ab' * 8}.partial")

    with pytest.raises(FileExistsError):
        outside_review_store.write_private("run.json", b"new", held)

    assert [path.name for path in tmp_path.iterdir()] == [other.name]
    assert_left_as_it_was(other)


@pytest.mark.parametrize("made", ["a file", "a link to the saved file"])
def test_cleanup_does_not_remove_a_partial_file_it_did_not_create(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, held: int, made: str
) -> None:
    others: list[Path] = []
    real = os.replace

    def renamed_then_interrupted(source: Any, target: Any, **folders: Any) -> None:
        real(source, target, **folders)
        # Someone else takes the partial name, free again, and the interrupt lands before the
        # save returns.
        other = tmp_path / os.fsdecode(source)
        if made == "a file":
            someone_elses_file(other)
        else:
            other.symlink_to(tmp_path / "run.json")
        others.append(other)
        raise KeyboardInterrupt

    monkeypatch.setattr(os, "replace", renamed_then_interrupted)

    with pytest.raises(KeyboardInterrupt):
        outside_review_store.write_private("run.json", b"new", held)

    [other] = others
    if made == "a file":
        assert_left_as_it_was(other)
    else:
        assert other.is_symlink()
        assert other.read_bytes() == b"new"


def test_an_interrupt_just_after_the_partial_file_is_created_leaves_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, held: int
) -> None:
    real = os.open

    def created_then_interrupted(path: Any, flags: int, *args: Any, **kwargs: Any) -> int:
        os.close(real(path, flags, *args, **kwargs))
        monkeypatch.setattr(os, "open", real)
        raise KeyboardInterrupt

    monkeypatch.setattr(os, "open", created_then_interrupted)

    with pytest.raises(KeyboardInterrupt):
        outside_review_store.write_private("run.json", b"new", held)

    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("ending", [".md", ".events.jsonl", ".stderr.txt", ".json"])
def test_guard_a_write_failure_for_one_ending_stops_before_the_rename(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ending: str, held: int
) -> None:
    # The stand-in disk also fails at the rename, so this shows the failure came at the write.
    break_disk(monkeypatch, tmp_path, only=(ending,))
    renamed: list[Any] = []
    monkeypatch.setattr(os, "replace", lambda source, target, **folders: renamed.append(target))

    with pytest.raises(OSError):
        outside_review_store.write_private(f"run{ending}", b"new", held)

    assert renamed == []


@pytest.mark.parametrize("ending", [".md", ".events.jsonl", ".stderr.txt", ".json"])
@pytest.mark.parametrize("stage", ["write", "rename"])
def test_a_run_that_cannot_save_a_result_file_leaves_no_partial_file(
    make_settings: Make,
    codex: Any,
    monkeypatch: pytest.MonkeyPatch,
    stage: str,
    ending: str,
) -> None:
    codex.behave(answer=ANSWER)
    settings = make_settings()
    if stage == "write":
        break_results_after_the_call(monkeypatch, settings, (ending,))
    else:
        after_the_call(monkeypatch, lambda: interrupt_at_replace(monkeypatch, ending, after=False))

    assert main(["7"], settings) == (1 if stage == "write" else 130)

    assert results(settings, "*.partial") == []


# The results folder is replaced after the "sent" record was made. The answer may end up saved
# in the folder that was moved, or kept in the temporary folder: either way it is named truly.


def replace_results(
    settings: Settings, target: Path | None, moved: Path | None = None
) -> tuple[Path, Path]:
    """Move the results folder away; put a link to `target`, or else a folder, in its place."""
    folder = settings.state / "results"
    moved = moved or settings.state / "moved"
    folder.rename(moved)
    if target is None:
        folder.mkdir()
        folder.chmod(0o755)
    else:
        folder.symlink_to(target)
    return folder, moved


def at_the_save_of(
    monkeypatch: pytest.MonkeyPatch,
    ending: str,
    then: Callable[[], None],
    *,
    after: bool = False,
    failure: BaseException | None = None,
) -> None:
    """Run `then` once, as the file with this ending gets its final name.

    Only the last part of the name is matched, so calls relative to a descriptor match too.
    """
    waiting = [True]

    def wrap(real: Callable[..., None]) -> Callable[..., None]:
        def fake(source: Any, target: Any, *args: Any, **kwargs: Any) -> None:
            if not (waiting and os.fsdecode(target).endswith(ending)):
                real(source, target, *args, **kwargs)
                return
            waiting.clear()
            if after:
                real(source, target, *args, **kwargs)
            then()
            if failure is not None:
                raise failure
            if not after:
                real(source, target, *args, **kwargs)

        return fake

    for name in ("replace", "rename", "link"):
        monkeypatch.setattr(os, name, wrap(getattr(os, name)))


def at_the_moment(monkeypatch: pytest.MonkeyPatch, moment: str, then: Callable[[], None]) -> None:
    if moment == "during the call":
        after_the_call(monkeypatch, then)
        return
    ending = {"findings": ".md", "event log": ".events.jsonl", "error output": ".stderr.txt"}
    at_the_save_of(monkeypatch, ending[moment.removeprefix("after the ")], then, after=True)


def a_target(parent: Path) -> Path:
    """A folder that a link can lead to, with a file and a mode that must both stay."""
    target = parent / "linked"
    target.mkdir()
    (target / "file").write_text("keep")
    target.chmod(0o755)
    return target


def assert_answer_truly_named(out: str, code: int, repo: Any, *not_in: Path) -> None:
    """A named file holds the answer, owner-only, in neither the checkout nor `not_in`."""
    assert "SECRET-FINDING-TEXT" not in out
    assert "not run" not in words(out)
    kept = [
        path
        for path in holding(out, ANSWER.replace("{head}", repo.head))
        if not any(path.resolve().is_relative_to(f.resolve()) for f in (repo.root, *not_in))
    ]
    assert kept, f"no named path holds the answer: {out!r}"
    assert stat.S_IMODE(kept[0].stat().st_mode) == 0o600
    # Success is only claimed by the line that says so.
    assert code != 0 or "result=completed" in out


MOMENTS = ["during the call", "after the findings", "after the event log", "after the error output"]


@pytest.mark.parametrize("moment", MOMENTS)
@pytest.mark.parametrize("where", ["into the checkout", "elsewhere"])
def test_a_link_put_at_the_results_folder_gets_nothing_and_the_answer_is_named(
    make_settings: Make,
    codex: Any,
    repo: Any,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    where: str,
    moment: str,
) -> None:
    codex.behave(answer=ANSWER)
    settings = make_settings()
    target = a_target(repo.root if where == "into the checkout" else tmp_path)
    before = everything_in(target)
    swapped: list[Path] = []
    at_the_moment(monkeypatch, moment, lambda: swapped.append(replace_results(settings, target)[0]))

    code = main(["7"], settings)

    out = capsys.readouterr().out
    assert [folder.is_symlink() for folder in swapped] == [True]  # The swap did happen.
    assert everything_in(target) == before
    assert_answer_truly_named(out, code, repo, target)


def test_a_state_folder_link_put_in_place_during_the_call_gets_nothing(
    make_settings: Make,
    codex: Any,
    repo: Any,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    codex.behave(answer=ANSWER)
    settings = make_settings()
    target = repo.root / "linked"
    (target / "results").mkdir(parents=True)
    (target / "results").chmod(0o755)
    before = everything_in(target)

    def replace_state() -> None:
        settings.state.rename(tmp_path / "moved_state")
        settings.state.symlink_to(target)

    after_the_call(monkeypatch, replace_state)

    code = main(["7"], settings)

    out = capsys.readouterr().out
    assert settings.state.is_symlink()  # The swap did happen.
    assert everything_in(target) == before
    assert_answer_truly_named(out, code, repo, target)


@pytest.mark.parametrize(
    "moment", ["after the findings", "after the event log", "after the error output"]
)
def test_a_plain_folder_put_in_place_between_saves_still_names_the_answer(
    make_settings: Make,
    codex: Any,
    repo: Any,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    moment: str,
) -> None:
    codex.behave(answer=ANSWER)
    settings = make_settings()
    swapped: list[Path] = []
    at_the_moment(monkeypatch, moment, lambda: swapped.append(replace_results(settings, None)[1]))

    code = main(["7"], settings)

    out = capsys.readouterr().out
    assert [moved.is_dir() for moved in swapped] == [True]  # The swap did happen.
    assert_answer_truly_named(out, code, repo)


def test_guard_a_plain_folder_put_in_place_during_the_call_still_names_the_answer(
    make_settings: Make,
    codex: Any,
    repo: Any,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    codex.behave(answer=ANSWER)
    settings = make_settings()
    swapped: list[Path] = []
    after_the_call(monkeypatch, lambda: swapped.append(replace_results(settings, None)[1]))

    code = main(["7"], settings)

    out = capsys.readouterr().out
    assert [moved.is_dir() for moved in swapped] == [True]  # The swap did happen.
    assert_answer_truly_named(out, code, repo)


def assert_only_the_sent_record(folder: Path) -> None:
    [saved] = folder.iterdir()
    assert saved.suffix == ".json"
    assert json.loads(saved.read_text())["result"] == "sent"


def test_guard_nothing_is_added_to_a_results_folder_moved_into_the_checkout(
    make_settings: Make,
    codex: Any,
    repo: Any,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    codex.behave(answer=ANSWER)
    settings = make_settings()
    moved = repo.root / "moved"
    after_the_call(monkeypatch, lambda: replace_results(settings, None, moved))

    code = main(["7"], settings)

    out = capsys.readouterr().out
    assert_only_the_sent_record(moved)
    assert_answer_truly_named(out, code, repo)


def test_a_results_folder_moved_into_the_checkout_and_linked_elsewhere_gets_nothing(
    make_settings: Make,
    codex: Any,
    repo: Any,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    codex.behave(answer=ANSWER)
    settings = make_settings()
    moved = repo.root / "moved"
    target = a_target(tmp_path)
    before = everything_in(target)
    after_the_call(monkeypatch, lambda: replace_results(settings, target, moved))

    code = main(["7"], settings)

    out = capsys.readouterr().out
    assert everything_in(target) == before
    assert_only_the_sent_record(moved)
    assert_answer_truly_named(out, code, repo, target)


@pytest.mark.parametrize(
    "failure",
    [None, OSError(errno.ENOSPC, "disk full"), KeyboardInterrupt()],
    ids=["no other fault", "disk full", "interrupt"],
)
@pytest.mark.parametrize("ending", [".md", ".events.jsonl", ".stderr.txt", ".json"])
def test_a_link_put_in_place_in_the_middle_of_a_save_leaves_no_partial_file(
    make_settings: Make,
    codex: Any,
    repo: Any,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    ending: str,
    failure: BaseException | None,
) -> None:
    codex.behave(answer=ANSWER)
    settings = make_settings()
    target = a_target(tmp_path)
    before = everything_in(target)
    swapped: list[Path] = []

    def swap() -> None:
        swapped.append(replace_results(settings, target)[1])

    after_the_call(monkeypatch, lambda: at_the_save_of(monkeypatch, ending, swap, failure=failure))

    code = main(["7"], settings)

    out = capsys.readouterr().out
    [moved] = swapped  # The swap did happen.
    assert list(moved.glob("*.partial")) == []
    assert everything_in(target) == before
    assert_answer_truly_named(out, code, repo, target)


@pytest.mark.parametrize("where", ["into the checkout", "elsewhere"])
def test_a_failed_call_writes_nothing_to_a_link_put_at_the_results_folder(
    make_settings: Make,
    codex: Any,
    repo: Any,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    where: str,
) -> None:
    codex.behave(code=1, stderr="You hit your usage limit.")
    settings = make_settings()
    target = a_target(repo.root if where == "into the checkout" else tmp_path)
    before = everything_in(target)
    swapped: list[Path] = []
    after_the_call(monkeypatch, lambda: swapped.append(replace_results(settings, target)[0]))

    assert main(["7"], settings) == 1

    out = capsys.readouterr().out
    assert [folder.is_symlink() for folder in swapped] == [True]  # The swap did happen.
    assert everything_in(target) == before
    line = not_run_line(out)
    assert line.startswith("not run: usage limit")
    assert "called" in words(line)


def test_a_failed_call_leaves_no_partial_file_in_the_moved_folder(
    make_settings: Make,
    codex: Any,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    codex.behave(code=1, stderr="You hit your usage limit.")
    settings = make_settings()
    target = a_target(tmp_path)
    before = everything_in(target)
    swapped: list[Path] = []

    def swap() -> None:
        swapped.append(replace_results(settings, target)[1])

    after_the_call(monkeypatch, lambda: at_the_save_of(monkeypatch, ".json", swap))

    assert main(["7"], settings) == 1

    [moved] = swapped  # The swap did happen.
    assert list(moved.glob("*.partial")) == []
    assert everything_in(target) == before
    assert not_run_line(capsys.readouterr().out).startswith("not run: usage limit")


@pytest.mark.parametrize(
    ("behaviour", "planted", "ending", "claim"),
    [
        ({"answer": ANSWER}, "completed", ".md", "result=completed"),
        ({"code": 1}, "not_run", ".json", "see the record"),
    ],
    ids=["answer", "failed call"],
)
def test_a_record_planted_behind_a_link_is_not_believed(
    make_settings: Make,
    codex: Any,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    behaviour: dict[str, Any],
    planted: str,
    ending: str,
    claim: str,
) -> None:
    codex.behave(**behaviour)
    settings = make_settings()
    target = a_target(tmp_path)
    swapped: list[Path] = []

    def swap_and_plant() -> None:
        [sent] = results(settings, "*.json")
        replace_results(settings, target)
        (target / sent.name).write_text(json.dumps({"result": planted}))
        swapped.append(target / sent.name)

    failure = OSError(errno.ENOSPC, "disk full")
    after_the_call(
        monkeypatch,
        lambda: at_the_save_of(monkeypatch, ending, swap_and_plant, failure=failure),
    )

    assert main(["7"], settings) == 1

    out = capsys.readouterr().out
    assert len(swapped) == 1  # The swap did happen.
    assert claim not in out


def test_a_failed_call_names_no_record_path_once_the_results_folder_is_replaced(
    make_settings: Make,
    codex: Any,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    codex.behave(code=1)
    settings = make_settings()
    target = a_target(tmp_path)
    after_the_call(monkeypatch, lambda: replace_results(settings, target))

    assert main(["7"], settings) == 1

    line = not_run_line(capsys.readouterr().out)
    assert "record=" not in line
    assert "no longer in place" in line


def test_an_interrupt_in_the_folder_check_still_reports_that_codex_was_called(
    make_settings: Make,
    codex: Any,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    codex.behave(code=1)
    interrupted = raising(KeyboardInterrupt())
    after_the_call(
        monkeypatch,
        lambda: monkeypatch.setattr(outside_review_store, "check_result_places", interrupted),
    )

    assert main(["7"], make_settings()) == 130

    assert "called" in words(not_run_line(capsys.readouterr().out))
