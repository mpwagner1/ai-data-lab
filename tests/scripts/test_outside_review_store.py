"""Folders replaced around the write of the "sent" record. Stand-in codex only."""

import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from outside_review import Settings, main

Make = Callable[..., Settings]


def before_the_first_open(
    monkeypatch: pytest.MonkeyPatch,
    wanted: Callable[[Path, int], bool],
    act: Callable[[], None],
) -> None:
    """Run `act` once, just before the first matching os.open."""
    real = os.open
    waiting = [True]

    def acting(path: Any, flags: int, *args: Any, **kwargs: Any) -> int:
        if waiting and wanted(Path(os.fsdecode(path)), flags):
            waiting.clear()
            act()
        return real(path, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", acting)


def creates_a_record(path: Path, flags: int) -> bool:
    return bool(flags & os.O_CREAT) and path.name.endswith(".json")


@pytest.mark.parametrize(
    ("replacement", "where", "reason"),
    [
        ("link", "elsewhere", "the results folder is a link"),
        ("link", "into the checkout", "the results folder is a link"),
        ("folder", "elsewhere", "the results folder was replaced during the run"),
    ],
)
def test_a_results_folder_moved_aside_before_the_record_refuses(
    make_settings: Make,
    codex: Any,
    repo: Any,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    replacement: str,
    where: str,
    reason: str,
) -> None:
    # Moved, not removed: the open folder still takes the record.
    settings = make_settings()
    folder = settings.state / "results"
    folder.mkdir(parents=True)
    moved = settings.state / "moved"
    target = (repo.root if where == "into the checkout" else tmp_path) / "linked"
    target.mkdir()

    def replace() -> None:
        folder.rename(moved)
        if replacement == "link":
            folder.symlink_to(target)
        else:
            folder.mkdir()

    before_the_first_open(monkeypatch, creates_a_record, replace)

    assert main(["7"], settings) == 1

    assert capsys.readouterr().out == f"not run: {reason}\n"
    assert codex.calls("exec") == []
    assert list(moved.iterdir()) == []
    assert list(folder.iterdir()) == []
    assert list(target.iterdir()) == []


def test_a_state_folder_linked_into_the_checkout_before_it_is_opened_refuses(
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

    def replace() -> None:
        settings.state.rmdir()
        settings.state.symlink_to(target)

    before_the_first_open(monkeypatch, lambda path, flags: path == settings.state, replace)

    assert main(["7"], settings) == 1

    assert capsys.readouterr().out == "not run: the state folder is inside the repository\n"
    assert codex.calls("exec") == []
    assert settings.state.is_symlink()  # The swap did happen.
    assert list(target.iterdir()) == []
