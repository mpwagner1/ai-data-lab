"""The whole run: owner start, daily limit, saving and cleanup. Stand-in codex only."""

import json
import os
import stat
import subprocess
import sys
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from outside_review import Settings, claim_run, default_settings, main
from outside_review_source import NotRun

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "outside_review.py"
Make = Callable[..., Settings]


def results(settings: Settings, pattern: str) -> list[Path]:
    return sorted((settings.state / "results").glob(pattern))


def record(settings: Settings) -> dict[str, Any]:
    [path] = results(settings, "*.json")
    return json.loads(path.read_text())


def slots(settings: Settings) -> list[str]:
    runs = settings.state / "runs"
    return sorted(path.name for path in runs.iterdir()) if runs.exists() else []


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
    assert len(slots(settings)) == 1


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


def test_run_without_a_terminal_is_refused() -> None:
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "7"],
        input="7\n",
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert result.returncode == 1
    assert result.stdout == "not run: an interactive terminal is needed\n"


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
    assert len(slots(settings)) == 1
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


def test_fourth_run_of_a_day_is_refused_before_the_call(
    make_settings: Make, codex: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    settings = make_settings()
    assert [main(["7"], settings) for _ in range(3)] == [0, 0, 0]
    capsys.readouterr()
    assert main(["7"], settings) == 1
    assert capsys.readouterr().out == "not run: daily limit of 3 runs reached\n"
    assert len(codex.calls("exec")) == 3


def test_limit_is_per_local_day(make_settings: Make) -> None:
    first = make_settings(now=lambda: datetime(2030, 1, 1, 23, 59).astimezone())
    assert [main(["7"], first) for _ in range(4)] == [0, 0, 0, 1]
    assert main(["7"], make_settings(now=lambda: datetime(2030, 1, 2).astimezone())) == 0


def test_runs_that_stop_before_the_call_are_not_counted(make_settings: Make, codex: Any) -> None:
    codex.behave(leaks=["control"])
    settings = make_settings()
    assert main(["7"], settings) == 1
    assert slots(settings) == []


def test_only_three_of_many_simultaneous_claims_succeed(tmp_path: Path) -> None:
    def claim(_: int) -> bool:
        try:
            claim_run(tmp_path, "2030-01-01")
        except NotRun:
            return False
        return True

    with ThreadPoolExecutor(max_workers=16) as pool:
        assert sum(pool.map(claim, range(64))) == 3


def test_an_unreadable_counter_refuses(
    make_settings: Make, codex: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    settings = make_settings()
    settings.state.mkdir(parents=True)
    (settings.state / "runs").write_text("not a folder")
    assert main(["7"], settings) == 1
    assert "the run counter cannot be read or written" in capsys.readouterr().out
    assert codex.calls("exec") == []


def test_default_state_is_in_the_home_folder_not_the_repository() -> None:
    settings = default_settings()
    assert not settings.state.is_relative_to(settings.root)
    assert settings.state.is_relative_to(Path.home())
    assert {Path("/tmp"), Path("/var/tmp"), Path.home()} <= set(settings.outside)
