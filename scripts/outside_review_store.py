"""Where the results of an outside review are kept: what a folder is, and the run record.

Used by outside_review.py.
"""

import json
import os
import secrets
import stat
from collections.abc import Mapping
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path

from outside_review_source import NotRun

# Far more than a run record holds.
MAX_RECORD_BYTES = 64 * 1024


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


def check_state_folder(state: Path, root: Path) -> None:
    """The first check of a run: a folder that cannot be looked at is refused with a reason."""
    try:
        check_result_places(state, root)
    except OSError:
        raise NotRun("the state folder cannot be checked") from None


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
        # Checked as opened, before anything about it is changed.
        if opened_within(folder, root):
            raise NotRun("the results folder is inside the repository")
        os.fchmod(folder, 0o700)
    except BaseException:
        os.close(folder)
        raise
    return folder


def write_private(name: str, data: bytes, folder: int) -> None:
    """Write owner-only into the open folder, and only show a complete file under the name."""
    partial = f"{name}.{secrets.token_hex(8)}.partial"
    created: os.stat_result | None = None
    try:
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        descriptor = os.open(partial, flags, 0o600, dir_fd=folder)
        created = os.fstat(descriptor)
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data)
        os.replace(partial, name, src_dir_fd=folder, dst_dir_fd=folder)
    except FileExistsError:  # the name was already taken: that file is not ours to remove
        raise
    except BaseException:
        remove_partial(partial, created, folder)
        raise


def remove_partial(name: str, created: os.stat_result | None, folder: int) -> None:
    """Remove the partial file of a save that failed, but never a file that is not that one.

    With `created` unknown, the save failed before anything else could take the name.
    """
    with suppress(OSError):
        if created is not None:
            found = os.stat(name, dir_fd=folder, follow_symlinks=False)
            if not os.path.samestat(created, found):
                return
        os.unlink(name, dir_fd=folder)


def read_bounded(name: str, folder: int, limit: int) -> bytes | None:
    """The content of a regular file of at most `limit` bytes in the open folder, else None.

    Follows no link and does not wait on a pipe. An interrupt is not caught.
    """
    try:
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        descriptor = os.open(name, flags, dir_fd=folder)
        try:
            if not stat.S_ISREG(os.fstat(descriptor).st_mode):
                return None
            with os.fdopen(descriptor, "rb", closefd=False) as handle:
                data = handle.read(limit + 1)
        finally:
            os.close(descriptor)
    except Exception:
        return None
    return data if len(data) <= limit else None


@dataclass(frozen=True)
class RunRecord:
    """The files of one run, in the results folder that the run holds open.

    Files are written and read through the open folder. The paths are for what is printed.
    The folder of a run that was reserved stays open until the process ends.
    """

    state: Path
    root: Path
    name: str
    facts: Mapping[str, object]
    held: int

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
        # Last, so that only a move after this walk can go unseen.
        if opened_within(self.held, self.root):
            raise NotRun("the results folder is inside the repository")

    def folder_problem(self) -> tuple[str | None, bool]:
        """What to say unless the folder is in place, and whether an interrupt cut that short.

        Never raises: the caller has yet to report.
        """
        files = f"files of this run, named {self.name}.*"
        try:
            self.confirm_folder()
        except (NotRun, FileNotFoundError):
            where, interrupted = self._where_held()
            moved = f"{files}, may be in the folder it was moved to; {where}; do not commit them"
            return f"the results folder is no longer in place; {moved}", interrupted
        except BaseException as error:
            unchecked = f"the results folder could not be checked; do not commit {files}"
            return unchecked, isinstance(error, KeyboardInterrupt)
        return None, False

    def _where_held(self) -> tuple[str, bool]:
        """Where the held folder is now, in words, and whether an interrupt cut that short."""
        try:
            inside = opened_within(self.held, self.root)
        except BaseException as error:
            unknown = "check yourself whether it is inside the checkout"
            return unknown, isinstance(error, KeyboardInterrupt)
        return f"that folder is {'inside' if inside else 'outside'} the checkout", False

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

    def keep_log(self, ending: str, source: Path, limit: int) -> None:
        """Keep what codex printed, cut at the size limit, so that a run can be checked later."""
        try:
            with source.open("rb") as handle:
                data = handle.read(limit)
        except FileNotFoundError:
            return
        self.write(ending, data)

    def save(
        self, outcome: Mapping[str, object], answer: str | None, out: Path, log_limit: int
    ) -> Path:
        """Save the findings if there are any, then the logs, then the record that says so."""
        saved = self.file(".json")
        if answer is not None:
            saved = self.file(".md")
            self.write(".md", answer.encode("utf-8"))
        for ending in (".events.jsonl", ".stderr.txt"):
            self.keep_log(ending, out / ending.removeprefix("."), log_limit)
        self.write(".json", encode_record(self.facts, outcome))
        # The path that is about to be printed must still lead to what was saved.
        self.require_in_place()
        return saved

    def holds(self, ending: str, data: bytes) -> bool:
        """Whether the held folder has a regular file of this name with exactly these bytes."""
        return read_bounded(self.named(ending), self.held, len(data)) == data

    def read_result(self) -> str:
        data = read_bounded(self.named(".json"), self.held, MAX_RECORD_BYTES)
        if data is None:
            raise OSError("the record cannot be read")
        return json.loads(data)["result"]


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
