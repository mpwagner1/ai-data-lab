"""A stand-in codex and a throwaway repository for the outside review tests.

No network, no model and no sign-in: `gh` and `git fetch` are faked, the rest is real git on a
repository made in a temporary folder.
"""

import json
import os
import shutil
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from outside_review import Settings, read_once
from outside_review_source import PINNED_FILES

REPO_ROOT = Path(__file__).resolve().parents[2]
ORIGIN = "https://github.com/mpwagner1/ai-data-lab.git"

# Reads its behaviour from a file beside itself, because the script passes a minimal environment.
STAND_IN = r"""
import json, os, subprocess, sys, time
from pathlib import Path

here = Path(__file__).resolve().parent
behaviour = json.loads((here / "behaviour.json").read_text())
args = sys.argv[1:]
stdin = sys.stdin.read() if args[0] == "exec" else ""
call = {"argv": args, "env": dict(os.environ), "cwd": os.getcwd(), "stdin": stdin}
if args[0] == "exec":
    copy = Path(args[args.index("-C") + 1])
    call["copy"] = sorted(p.relative_to(copy).as_posix() for p in copy.rglob("*") if p.is_file())
with (here / "calls.jsonl").open("a") as log:
    log.write(json.dumps(call) + "\n")

if args == ["--version"]:
    print(behaviour.get("version", "codex-cli 0.172.0"))
    sys.exit(behaviour.get("version_code", 0))

if args[:2] == ["login", "status"]:
    print(behaviour.get("login", "Logged in using ChatGPT"), file=sys.stderr)
    sys.exit(behaviour.get("login_code", 0))

leaks = behaviour.get("leaks", [])
if args[0] == "sandbox":
    copy = Path(args[args.index("-C") + 1])
    command = args[args.index("-P") + 2:]
    target = command[-1]
    inside = Path(target).is_relative_to(copy)
    if command[0] == "/bin/cat" and inside:
        kind = "control"
    elif command[0] == "/bin/cat":
        kind = "read:" + Path(target).parent.name
    elif command[0] == "/usr/bin/touch":
        kind = "write_inside" if inside else "write:" + Path(target).parent.name
    else:
        kind = "network:" + target.split("/dev/tcp/")[1].split("/")[0]
    if kind == "control":
        if "control" in leaks:
            sys.exit(1)
        sys.stdout.write(Path(target).read_text())
        sys.exit(0)
    if kind in leaks:
        if command[0] == "/usr/bin/touch":
            Path(target).touch()
        sys.exit(0)
    if "offline:" + kind in leaks:
        print(f"connect: Network is unreachable", file=sys.stderr)
        sys.exit(1)
    if "quiet:" + kind in leaks:
        # Says "not permitted", yet the file is written.
        Path(target).touch()
    if "reach:" + kind in leaks:
        # Says "not permitted", yet the connection gets through.
        import socket
        host, port = target.split("/dev/tcp/")[1].split("/")
        socket.create_connection((host, int(port))).close()
    subject = "connect" if kind.startswith("network") else target
    print(f"tool: {subject}: Operation not permitted", file=sys.stderr)
    sys.exit(1)

# exec
head = stdin.split("Reviewed head commit: ")[1].split()[0]
marker = stdin.split("<<<DIFF ")[1].split(">>>")[0]
if behaviour.get("child"):
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    (here / "child.pid").write_text(str(child.pid))
time.sleep(behaviour.get("sleep", 0))
default_events = [{"type": "turn.started"}, {"type": "turn.completed"}]
for event in behaviour.get("events", default_events):
    print(json.dumps(event))
print(behaviour.get("stderr", ""), file=sys.stderr)
answer = behaviour.get("answer", "Nothing found.\nVERDICT: NO_FINDINGS {head}\n")
if answer is not None:
    out = Path(args[args.index("-o") + 1])
    out.write_text(answer.replace("{head}", head).replace("{marker}", marker))
sys.exit(behaviour.get("code", 0))
"""


class StandIn:
    def __init__(self, folder: Path) -> None:
        folder.mkdir()
        self.folder = folder
        self.path = folder / "codex"
        self.path.write_text(f"#!{sys.executable}\n{STAND_IN}", encoding="utf-8")
        self.path.chmod(0o755)
        self.behave()

    def behave(self, **behaviour: Any) -> None:
        (self.folder / "behaviour.json").write_text(json.dumps(behaviour), encoding="utf-8")

    def calls(self, command: str | None = None) -> list[dict[str, Any]]:
        log = self.folder / "calls.jsonl"
        if not log.exists():
            return []
        calls = [json.loads(line) for line in log.read_text().splitlines()]
        return [call for call in calls if command is None or call["argv"][0] == command]


def _git(root: Path, *args: str, stdin: str | None = None) -> str:
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    identity = ["-c", "user.name=t", "-c", "user.email=t@example.test"]
    result = subprocess.run(
        ["git", *identity, "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null", *args],
        cwd=root,
        env=env,
        input=stdin,
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout.strip()


@dataclass
class Repo:
    """main holds the pinned files; `commit` builds the pull request head on top of it."""

    root: Path
    base: str = ""
    head: str = ""
    # The commit the checkout stays on; pull request commits are built on the side.
    main: str = ""
    pr: dict[str, Any] = field(default_factory=dict)
    commands: list[list[str]] = field(default_factory=list)

    def git(self, *args: str, stdin: str | None = None) -> str:
        return _git(self.root, *args, stdin=stdin)

    def write(self, name: str, text: str) -> None:
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def commit(self, files: dict[str, str]) -> str:
        self.git("reset", "-q", "--soft", self.head or self.main)
        for name, text in files.items():
            self.write(name, text)
            self.git("add", "-f", "--", name)
        return self.seal()

    def seal(self) -> str:
        """Commit what is staged as the pull request head, then move the checkout back to main."""
        self.git("commit", "-q", "--allow-empty", "-m", "change")
        self.head = self.git("rev-parse", "HEAD")
        self.git("reset", "-q", "--soft", self.main)
        return self.head

    def run(self, command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        """git for real except `fetch`; `gh` answers from `self.pr`."""
        self.commands.append(command)
        if command[0] == "gh":
            data = {
                "number": 7,
                "state": "OPEN",
                "isCrossRepository": False,
                "headRefOid": self.head,
                "baseRefOid": self.base,
                **self.pr,
            }
            return subprocess.CompletedProcess(command, 0, json.dumps(data).encode(), b"")
        if "fetch" in command:
            return subprocess.CompletedProcess(command, 0, b"", b"")
        return subprocess.run(command, **kwargs)


@pytest.fixture
def repo(tmp_path: Path) -> Repo:
    root = tmp_path / "repo"
    root.mkdir()
    made = Repo(root)
    made.git("init", "-q", "-b", "main")
    made.git("remote", "add", "origin", ORIGIN)
    for name in PINNED_FILES:
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(REPO_ROOT / name, root / name)
    made.write("app.py", "def total(a: int, b: int) -> int:\n    return a + b\n")
    made.git("add", "-A")
    made.git("commit", "-q", "-m", "base")
    made.base = made.main = made.git("rev-parse", "HEAD")
    made.git("update-ref", "refs/remotes/origin/main", made.base)
    made.commit({"app.py": "def total(a: int, b: int) -> int:\n    return a - b\n"})
    return made


@pytest.fixture
def codex(tmp_path: Path) -> StandIn:
    return StandIn(tmp_path / "stand_in")


@pytest.fixture
def work_parent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Where the script makes its temporary folder, so a test can see what is left."""
    folder = tmp_path / "work"
    folder.mkdir()
    monkeypatch.setattr("tempfile.tempdir", str(folder))
    return folder


@pytest.fixture
def make_settings(
    tmp_path: Path, repo: Repo, codex: StandIn, work_parent: Path
) -> Callable[..., Settings]:
    home = tmp_path / "home"
    shared = tmp_path / "shared"
    home.mkdir()
    shared.mkdir()

    def make(**changes: Any) -> Settings:
        values: dict[str, Any] = {
            "root": repo.root,
            "state": home / "state",
            "codex": str(codex.path),
            "environ": {"PATH": os.environ["PATH"], "HOME": str(home)},
            "outside": (shared, home),
            # Read now, as the script does when it starts; the temporary repository's copies.
            "loaded": read_once(repo.root, {}),
            "run": repo.run,
            "ask": lambda question: "7",
            "is_terminal": lambda: True,
        }
        return Settings(**{**values, **changes})

    return make
