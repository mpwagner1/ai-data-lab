"""The whole run: owner start, results folder, saving and cleanup. Stand-in codex only."""

import builtins
import errno
import io
import json
import os
import py_compile
import shutil
import stat
import subprocess
import sys
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from outside_review import Settings, default_settings, main
from outside_review_source import PINNED_FILES

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "outside_review.py"
Make = Callable[..., Settings]


def results(settings: Settings, pattern: str) -> list[Path]:
    return sorted((settings.state / "results").glob(pattern))


def record(settings: Settings) -> dict[str, Any]:
    [path] = results(settings, "*.json")
    return json.loads(path.read_text())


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


@pytest.mark.parametrize("name", ["outside_review_source", "outside_review_codex"])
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
    assert capsys.readouterr().out.splitlines()[-1] == "not run: events is over the size limit"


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
    assert capsys.readouterr().out.splitlines()[-1] == f"not run: {reason}"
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
        if inside(path) and flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT):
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
