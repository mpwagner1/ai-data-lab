"""Where the results of an outside review are kept: what a folder is, and the run record.

Used by outside_review.py.
"""

import json
import os
from collections.abc import Mapping
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path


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


@dataclass(frozen=True)
class RunRecord:
    """The one name of a run's files, and what every version of its record says."""

    folder: Path
    name: str
    facts: Mapping[str, object]

    def file(self, ending: str) -> Path:
        return self.folder / f"{self.name}{ending}"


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
