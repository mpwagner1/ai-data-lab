"""What an outside review is allowed to send: checks on the repository, the PR and the files.

Used by outside_review.py. Every problem raises NotRun, so nothing is sent.
"""

import json
import os
import re
import subprocess
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

Runner = Callable[..., subprocess.CompletedProcess[bytes]]

REPOSITORY = "mpwagner1/ai-data-lab"
ORIGIN_URL = re.compile(
    r"(https://github\.com/|git@github\.com:|ssh://git@github\.com/)"
    + re.escape(REPOSITORY)
    + r"(\.git)?"
)
# Each of these must equal origin/main: they decide what is sent and how.
PINNED_FILES = (
    "scripts/outside_review.py",
    "scripts/outside_review_source.py",
    "scripts/outside_review_codex.py",
    "scripts/outside_review_store.py",
    "scripts/outside_review_report.py",
    "scripts/prompts/outside_review.md",
)
PROMPT_FILE = PINNED_FILES[-1]
# macOS git rewrites a decomposed (NFD) name given as an argument, so it would match other files
# than the one in the tree.
NAMES_AS_GIVEN = ("-c", "core.precomposeunicode=false")
SHA = re.compile(r"[0-9a-f]{40}")
LINK_MODES = {"120000", "160000"}
# Instruction and config folders Codex could load by itself; changes to them stay in the diff.
HIDDEN_FOLDERS = {".codex", ".agents"}
DATA_FOLDERS = {"data", "lake"}
MAX_FILES = 3000
MAX_COPY_BYTES = 20_000_000
MAX_CHANGED_FILES = 300
MAX_DIFF_BYTES = 400_000
COMMAND_TIMEOUT = 120

# Written so that no pattern matches its own source text: this file is scanned too.
SECRET_PATTERNS = {
    "private-key": rb"BEGIN [A-Z ]{0,30}PRIVATE KEY-----",
    "github-token": rb"(gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{40,})",
    "slack-token": rb"xox[abposr]-[A-Za-z0-9-]{10,}",
    "slack-webhook": rb"hooks\.slack\.com/services/[A-Za-z0-9/]{20,}",
    "aws-key-id": rb"(AKIA|ASIA)[0-9A-Z]{16}",
    "openai-key": rb"\bsk-(proj-|svcacct-|ant-)?[A-Za-z0-9_-]{32,}",
    "databricks-token": rb"\bdapi[0-9a-f]{32}",
    "jwt": rb"eyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}",
    "azure-storage-key": rb"AccountKey=[A-Za-z0-9+/]{40,}",
    "azure-sas": rb"[?&]sig=[A-Za-z0-9%+/]{30,}",
    "secret-reference": rb"op:/{2}(?!<|vaults*/)[\w.-][\w .-]*/[\w .-]+/[\w.-]+",
    "assigned-secret": (
        rb"(?i:password|passwd|secret|token|api_?key)[A-Za-z_]{0,20}[\"']?\s{0,5}[:=]\s{0,5}"
        rb"[\"'](?=[^\"'\s]*[a-z])(?=[^\"'\s]*[A-Z])(?=[^\"'\s]*[0-9])[^\"'\s]{20,}[\"']"
    ),
}
_COMPILED = {name: re.compile(pattern) for name, pattern in SECRET_PATTERNS.items()}


class NotRun(Exception):
    """A reason the review did not happen. The message never carries file content."""


@dataclass(frozen=True)
class PullRequest:
    number: int
    head: str
    base: str


@dataclass(frozen=True)
class TreeEntry:
    mode: str
    sha: str
    size: int
    path: str


@dataclass(frozen=True)
class Diff:
    base: str
    text: str
    omitted: int


def _command(command: list[str], root: Path, environ: Mapping[str, str], run: Runner) -> bytes:
    # GIT_* and GH_* redirections could point these commands at another repository.
    env = {
        key: value
        for key, value in environ.items()
        if not key.startswith("GIT_") and key not in {"GH_REPO", "GH_HOST"}
    }
    env["GIT_TERMINAL_PROMPT"] = "0"
    label = " ".join([part for part in command if part not in NAMES_AS_GIVEN][:3])
    try:
        result = run(
            command,
            cwd=root,
            env=env,
            capture_output=True,
            check=False,
            timeout=COMMAND_TIMEOUT,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise NotRun(f"command failed: {label}: {type(error).__name__}") from None
    if result.returncode != 0:
        raise NotRun(f"command failed: {label}: exit {result.returncode}")
    return result.stdout


@dataclass(frozen=True)
class Source:
    """Read-only access to the checkout's git objects and to the PR on GitHub."""

    root: Path
    environ: Mapping[str, str]
    run: Runner

    def git(self, *args: str) -> bytes:
        """Run git in the checkout, without replace refs and with names passed on unchanged."""
        command = ["git", *NAMES_AS_GIVEN, "--no-replace-objects", *args]
        return _command(command, self.root, self.environ, self.run)

    def gh(self, *args: str) -> bytes:
        """Run gh in the checkout."""
        return _command(["gh", *args], self.root, self.environ, self.run)


def check_origin(source: Source) -> None:
    """Refuse unless origin is this repository; call before anything is fetched."""
    urls = source.git("remote", "get-url", "--all", "origin").decode("utf-8", "replace")
    found = urls.strip("\n").split("\n")
    if len(found) != 1 or not ORIGIN_URL.fullmatch(found[0]):
        raise NotRun(f"origin is not {REPOSITORY} on github.com")


def check_checkout(source: Source) -> None:
    """HEAD is a commit of origin/main, and scripts/ holds exactly what HEAD does."""
    try:
        source.git("merge-base", "--is-ancestor", "HEAD", "refs/remotes/origin/main")
    except NotRun:
        raise NotRun("HEAD is not a commit on origin/main") from None
    options = ("--porcelain=v1", "-z", "--untracked-files=all", "--ignored")
    for record in source.git("status", *options, "--", "scripts").split(b"\0"):
        # Python's own caches: the script compiles its modules from source and never reads them.
        ignored = record.startswith(b"!! ")
        if not record or (ignored and b"/__pycache__/" in record):
            continue
        # Finder's folder settings file: that exact name, and only when git ignores it.
        if ignored and record.rsplit(b"/", 1)[-1] == b".DS_Store":
            continue
        name = record[3:].decode("utf-8", "replace")
        raise NotRun(f"scripts/ has a changed, extra or untracked file: {name!r}")


def pinned_prompt(source: Source, loaded: Mapping[str, bytes]) -> str:
    """Check what this run loaded against a freshly fetched main and return the prompt.

    `loaded` holds the bytes that were compiled or will be used; the files are not read again.
    """
    source.git("fetch", "--no-tags", "origin", "+refs/heads/main:refs/remotes/origin/main")
    for name in PINNED_FILES:
        pinned = source.git("cat-file", "blob", f"refs/remotes/origin/main:{name}")
        if name not in loaded:
            raise NotRun(f"cannot read {name}")
        if loaded[name] != pinned:
            raise NotRun(f"{name} differs from origin/main")
    check_checkout(source)
    return loaded[PROMPT_FILE].decode("utf-8")


def pull_request(source: Source, number: int) -> PullRequest:
    """Read an open, same-repository PR from GitHub and fetch its two commits."""
    fields = "number,state,isCrossRepository,headRefOid,baseRefOid"
    repository = f"github.com/{REPOSITORY}"
    raw = source.gh("pr", "view", str(number), "--repo", repository, "--json", fields)
    try:
        data = json.loads(raw)
        head, base = data["headRefOid"], data["baseRefOid"]
        state, forked, found = data["state"], data["isCrossRepository"], data["number"]
        valid = bool(SHA.fullmatch(head) and SHA.fullmatch(base)) and found == number
    except (ValueError, KeyError, TypeError):
        raise NotRun("unreadable pull request data") from None
    if not valid:
        raise NotRun("unreadable pull request data")
    if state != "OPEN":
        raise NotRun("the pull request is not open")
    if forked is not False:
        raise NotRun("the pull request comes from a fork")
    source.git("fetch", "--no-tags", "origin", head, base)
    return PullRequest(number, head, base)


def fold(name: str) -> str:
    """The form of a name to compare with the excluded names, ignoring case as a Mac disk does."""
    # Not lower(): it keeps U+017F (long s), which a case-insensitive disk opens as "s".
    return name.casefold()


def is_never_sent(path: str) -> bool:
    """Whether a path must not reach the outside model at all: .env files, data/ and lake/."""
    parts = fold(path).split("/")
    name = parts[-1]
    if name == ".env" or name.startswith(".env.") or name.endswith(".env"):
        return True
    return bool(DATA_FOLDERS & set(parts[:-1]))


def is_excluded(path: str) -> bool:
    """Whether a tracked path is left out of the copy: never sent, or an instruction folder."""
    return is_never_sent(path) or bool(HIDDEN_FOLDERS & set(fold(path).split("/")))


def safe_path(raw: bytes) -> str:
    """Decode a tracked path and refuse any name that could leave the folder or mislead."""
    try:
        path = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise NotRun("a file name is not UTF-8") from None
    parts = path.split("/")
    if any(part in {"", ".", ".."} or fold(part) == ".git" for part in parts):
        raise NotRun("a file name could leave the folder")
    if not path.isprintable():
        raise NotRun("a file name has control characters")
    return path


def tree_entries(source: Source, head: str) -> list[TreeEntry]:
    """The regular files at head that may be copied; links and submodules are left out."""
    entries: list[TreeEntry] = []
    for record in source.git("ls-tree", "-r", "-z", "-l", "--full-tree", head).split(b"\0"):
        if not record:
            continue
        meta, _, raw_path = record.partition(b"\t")
        mode, kind, sha, size = meta.decode("ascii").split()
        path = safe_path(raw_path)
        if kind != "blob" or mode in LINK_MODES or is_excluded(path):
            continue
        entries.append(TreeEntry(mode, sha, int(size), path))
    if len(entries) > MAX_FILES or sum(entry.size for entry in entries) > MAX_COPY_BYTES:
        raise NotRun("the repository is over the size limit")
    return entries


def secret_names(data: bytes) -> list[str]:
    """The names of the secret patterns found in the data."""
    return [name for name, pattern in _COMPILED.items() if pattern.search(data)]


def check_secrets(label: str, path: str, data: bytes) -> None:
    """Refuse on a likely secret, naming only the file and the pattern."""
    if found := secret_names(path.encode("utf-8")):
        raise NotRun(f"likely secret in a file name, pattern={found[0]}")
    if found := secret_names(data):
        raise NotRun(f"likely secret in {label} file={path!r} pattern={found[0]}")


def write_copy(source: Source, entries: list[TreeEntry], folder: Path) -> None:
    """Write the files into a new folder, never through a link or over another file."""
    folder.mkdir(mode=0o700)
    for entry in entries:
        data = source.git("cat-file", "blob", entry.sha)
        check_secrets("copy", entry.path, data)
        target = folder.joinpath(*entry.path.split("/"))
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            # "x" refuses two names that are the same file on a case-insensitive disk.
            descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(descriptor, "wb") as handle:
                handle.write(data)
        except OSError:
            raise NotRun("a file could not be written to the copy") from None


def _changed_paths(source: Source, base: str, head: str) -> tuple[list[str], int]:
    raw = source.git("diff", "--raw", "-z", "--no-renames", "--no-abbrev", base, head)
    fields = raw.split(b"\0")[:-1]
    paths: list[str] = []
    changed: set[str] = set()
    omitted = 0
    for meta, raw_path in zip(fields[0::2], fields[1::2], strict=True):
        old_mode, new_mode = meta.decode("ascii").lstrip(":").split()[:2]
        path = safe_path(raw_path)
        changed.add(path)
        if {old_mode, new_mode} & LINK_MODES or is_never_sent(path):
            omitted += 1
            continue
        paths.append(path)
    if len(paths) > MAX_CHANGED_FILES:
        raise NotRun("the change is over the file limit")
    check_no_nesting(changed, set(paths))
    return paths, omitted


def check_no_nesting(changed: set[str], kept: set[str]) -> None:
    """A path given to git also matches all under a folder of that name, excluded files too."""
    pairs = ((str(parent), path) for path in changed for parent in PurePosixPath(path).parents)
    if any(up in changed and (up in kept or path in kept) for up, path in pairs):
        raise NotRun("a changed path is a file on one side and a folder on the other")


def pr_diff(source: Source, pr: PullRequest) -> Diff:
    """The PR's diff without excluded paths, checked for secrets and size."""
    base = source.git("merge-base", pr.base, pr.head).decode("ascii").strip()
    paths, omitted = _changed_paths(source, base, pr.head)
    pieces: list[bytes] = []
    size = 0
    for path in paths:
        # --text, so no attribute or stray byte can hide content from the secret check.
        options = ("--no-ext-diff", "--no-textconv", "--no-color", "--no-renames", "--text")
        piece = source.git("--literal-pathspecs", "diff", *options, base, pr.head, "--", path)
        check_secrets("diff", path, piece)
        size += len(piece)
        if size > MAX_DIFF_BYTES:
            raise NotRun("the diff is over the size limit")
        pieces.append(piece)
    if not pieces:
        raise NotRun("the diff is empty")
    return Diff(base, b"".join(pieces).decode("utf-8", "replace"), omitted)
