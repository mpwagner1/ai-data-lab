"""Where the results of an outside review are kept: what a folder is, and the run record.

Used by outside_review.py.
"""

import json
import os
import secrets
from collections.abc import Mapping
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Self

from outside_review_source import NotRun


def lies_within(path: Path, root: Path) -> bool:
    """Whether the path, links followed, is the root folder or lies inside it."""
    real = path.resolve()
    # By identity, not by name: a disk that ignores case has one folder under several spellings.
    return any(folder.exists() and folder.samefile(root) for folder in (real, *real.parents))


def opened_within(folder: int, root: Path) -> bool:
    """The same question for an open folder, whatever its path leads to by now."""
    up = "."
    while True:
        current = os.stat(up, dir_fd=folder)
        if root.exists() and os.path.samestat(current, root.stat()):
            return True
        up = f"{up}/.."
        # Only the top of the file system is its own parent.
        if os.path.samestat(os.stat(up, dir_fd=folder), current):
            return False


def check_result_places(state: Path, root: Path) -> None:
    """Refuse a place for the results that is, or leads into, the repository."""
    if lies_within(state, root):
        raise NotRun("the state folder is inside the repository")
    results = state / "results"
    if results.is_symlink():
        raise NotRun("the results folder is a link")
    if lies_within(results, root):
        raise NotRun("the results folder is inside the repository")


def results_folder(state: Path, root: Path) -> int:
    """Make the results folder if needed, owner-only, and open it. The caller closes it."""
    # Checked again here: the folder can have been replaced since the run started.
    check_result_places(state, root)
    state.mkdir(parents=True, exist_ok=True)
    # Opened once, links followed, and checked as opened. What follows is relative to it, so a
    # link put at its path from here on is not followed.
    parent = os.open(state, os.O_RDONLY | os.O_DIRECTORY)
    try:
        if opened_within(parent, root):
            raise NotRun("the state folder is inside the repository")
        with suppress(FileExistsError):
            os.mkdir("results", 0o700, dir_fd=parent)
        # Follows no link, so a link put here since the check is refused.
        folder = os.open("results", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
    finally:
        os.close(parent)
    try:
        os.fchmod(folder, 0o700)
    except BaseException:
        os.close(folder)
        raise
    return folder


def write_private(name: str, data: bytes, folder: int) -> None:
    """Write owner-only into the open folder, and only show a complete file under the name."""
    partial = f"{name}.{secrets.token_hex(8)}.partial"
    try:
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        descriptor = os.open(partial, flags, 0o600, dir_fd=folder)
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data)
        os.replace(partial, name, src_dir_fd=folder, dst_dir_fd=folder)
    except FileExistsError:  # the name was already taken: that file is not ours to remove
        raise
    except BaseException:
        with suppress(OSError):
            os.unlink(partial, dir_fd=folder)
        raise


@dataclass(frozen=True)
class RunRecord:
    """The files of one run, in the results folder that the run holds open.

    Files are written and read through the open folder. The paths are for what is printed.
    Leaving a `with` block closes the folder.
    """

    state: Path
    root: Path
    name: str
    facts: Mapping[str, object]
    held: int

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *args: object) -> None:
        os.close(self.held)

    def named(self, ending: str) -> str:
        return f"{self.name}{ending}"

    def file(self, ending: str) -> Path:
        return self.state / "results" / self.named(ending)

    def taken(self, ending: str) -> bool:
        """Whether the folder already has anything under this name."""
        try:
            os.stat(self.named(ending), dir_fd=self.held, follow_symlinks=False)
        except FileNotFoundError:
            return False
        return True

    def confirm_folder(self) -> None:
        """Refuse unless the results path still leads, outside the checkout, to the held folder."""
        check_result_places(self.state, self.root)
        if not os.path.samestat(os.fstat(self.held), os.stat(self.state / "results")):
            raise NotRun("the results folder was replaced during the run")

    def in_place(self) -> bool:
        """The same as a yes or no. Never raises: the caller has yet to report."""
        try:
            self.confirm_folder()
        except BaseException:
            return False
        return True

    def require_in_place(self) -> None:
        """Stop a save unless the folder is in place. An interrupt stays an interrupt."""
        try:
            self.confirm_folder()
        except NotRun as error:
            # NotRun would mean the answer was refused, and it would not be kept.
            raise OSError(str(error)) from None

    def confirm_or_remove_record(self) -> None:
        """Refuse, and remove the record just made, unless the folder is still in place."""
        try:
            self.confirm_folder()
        except BaseException:
            with suppress(OSError):
                os.unlink(self.named(".json"), dir_fd=self.held)
            raise

    def write(self, ending: str, data: bytes) -> None:
        self.require_in_place()
        write_private(self.named(ending), data, self.held)

    def read_result(self) -> str:
        descriptor = os.open(self.named(".json"), os.O_RDONLY | os.O_NOFOLLOW, dir_fd=self.held)
        with os.fdopen(descriptor, "rb") as handle:
            return json.loads(handle.read())["result"]


def encode_record(facts: Mapping[str, object], outcome: Mapping[str, object]) -> bytes:
    """The run record as it is written."""
    return (json.dumps({**facts, **outcome}, indent=2) + "\n").encode("utf-8")


def create_record(name: str, data: bytes, folder: int) -> None:
    """Create a new owner-only file in the open folder and have it on disk, or leave none."""
    # O_EXCL: a file that another run made is never opened, so never removed below.
    descriptor = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=folder)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
    except BaseException:
        with suppress(OSError):
            os.unlink(name, dir_fd=folder)
        raise
