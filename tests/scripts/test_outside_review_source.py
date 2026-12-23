"""What is allowed to be sent: repository, pinned files, PR, copy and secrets."""

import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from outside_review import Settings, build_prompt, main
from outside_review_source import (
    PINNED_FILES,
    Diff,
    NotRun,
    PullRequest,
    Source,
    is_excluded,
    pr_diff,
    safe_path,
    secret_names,
    tree_entries,
    write_copy,
)

Make = Callable[..., Settings]
REPO_ROOT = Path(__file__).resolve().parents[2]
PROMPT = (REPO_ROOT / "scripts" / "prompts" / "outside_review.md").read_text(encoding="utf-8")


def refused(
    make_settings: Make, codex: Any, capsys: pytest.CaptureFixture[str], **changes: Any
) -> str:
    """Run, check that nothing was sent or recorded, and return the reason."""
    settings = make_settings(**changes)
    assert main(["7"], settings) == 1
    assert codex.calls("exec") == []
    assert list((settings.state / "results").glob("*")) == []
    line = capsys.readouterr().out.strip()
    assert line.startswith("not run: ")
    return line.removeprefix("not run: ")


@pytest.mark.parametrize(
    "url",
    [
        "https://github.com/mpwagner1/ai-data-lab",
        "https://github.com/mpwagner1/ai-data-lab.git",
        "git@github.com:mpwagner1/ai-data-lab.git",
        "ssh://git@github.com/mpwagner1/ai-data-lab.git",
    ],
)
def test_accepts_the_repository(make_settings: Make, repo: Any, url: str) -> None:
    repo.git("remote", "set-url", "origin", url)
    assert main(["7"], make_settings()) == 0


@pytest.mark.parametrize(
    "url",
    [
        "https://github.com/mpwagner1/ai-data-lab-private",
        "https://github.com/mpwagner1/ai-data-lab.git.evil",
        "https://github.com/mpwagner1/ai-data-lab/../other",
        "https://github.com/mpwagner1x/ai-data-lab",
        "https://github.com/someone/ai-data-lab",
        "https://github.com.example.test/mpwagner1/ai-data-lab",
        "https://evil-github.com/mpwagner1/ai-data-lab",
        "https://githubxcom/mpwagner1/ai-data-lab",
        "https://github.com@example.test/mpwagner1/ai-data-lab",
        "https://example.test/github.com/mpwagner1/ai-data-lab",
        "http://github.com/mpwagner1/ai-data-lab",
        "git@github.com.example.test:mpwagner1/ai-data-lab.git",
        "/srv/mpwagner1/ai-data-lab",
    ],
)
def test_refuses_another_origin_before_any_fetch(
    make_settings: Make,
    repo: Any,
    codex: Any,
    capsys: pytest.CaptureFixture[str],
    url: str,
) -> None:
    repo.git("remote", "set-url", "origin", url)
    reason = refused(make_settings, codex, capsys)
    assert reason == "origin is not mpwagner1/ai-data-lab on github.com"
    assert not [c for c in repo.commands if "fetch" in c or c[0] == "gh"]


def test_refuses_a_second_origin_url(
    make_settings: Make, repo: Any, codex: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    repo.git("remote", "set-url", "--add", "origin", "https://example.test/other")
    assert "origin is not" in refused(make_settings, codex, capsys)


def test_git_redirect_variables_are_dropped(make_settings: Make, repo: Any) -> None:
    seen: list[dict[str, str]] = []

    def run(command: list[str], **kwargs: Any) -> Any:
        seen.append(kwargs["env"])
        return repo.run(command, **kwargs)

    extra = {"GIT_DIR": "/nowhere", "GH_REPO": "other/repo", "GH_HOST": "example.test"}
    environ = {"PATH": os.environ["PATH"], "HOME": "/h", **extra}
    assert main(["7"], make_settings(environ=environ, run=run)) == 0
    assert seen
    assert not [env for env in seen if set(extra) & set(env)]


@pytest.mark.parametrize("name", PINNED_FILES)
def test_refuses_a_file_that_differs_from_main(
    make_settings: Make,
    repo: Any,
    codex: Any,
    capsys: pytest.CaptureFixture[str],
    name: str,
) -> None:
    with (repo.root / name).open("a", encoding="utf-8") as handle:
        handle.write("changed\n")
    assert refused(make_settings, codex, capsys) == f"{name} differs from origin/main"
    assert not [c for c in repo.commands if c[0] == "gh"]


def test_main_is_fetched_before_the_comparison(make_settings: Make, repo: Any) -> None:
    assert main(["7"], make_settings()) == 0
    first_fetch = next(i for i, c in enumerate(repo.commands) if "fetch" in c)
    first_read = next(i for i, c in enumerate(repo.commands) if "cat-file" in c)
    assert repo.commands[first_fetch][-1] == "+refs/heads/main:refs/remotes/origin/main"
    assert first_fetch < first_read


def test_a_failed_fetch_refuses(
    make_settings: Make, repo: Any, codex: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    def run(command: list[str], **kwargs: Any) -> Any:
        if "fetch" in command:
            return repo.run(["git", "no-such-command"], **kwargs)
        return repo.run(command, **kwargs)

    assert refused(make_settings, codex, capsys, run=run).startswith("command failed: git")


@pytest.mark.parametrize(
    ("data", "reason"),
    [
        ({"state": "MERGED"}, "the pull request is not open"),
        ({"state": "CLOSED"}, "the pull request is not open"),
        ({"isCrossRepository": True}, "the pull request comes from a fork"),
        ({"isCrossRepository": None}, "the pull request comes from a fork"),
        ({"headRefOid": "--upload-pack=x"}, "unreadable pull request data"),
        ({"baseRefOid": None}, "unreadable pull request data"),
        ({"number": 8}, "unreadable pull request data"),
    ],
)
def test_refuses_the_wrong_pull_request(
    make_settings: Make,
    repo: Any,
    codex: Any,
    capsys: pytest.CaptureFixture[str],
    data: dict[str, Any],
    reason: str,
) -> None:
    repo.pr = data
    assert refused(make_settings, codex, capsys) == reason


def test_gh_is_asked_about_this_repository_only(make_settings: Make, repo: Any) -> None:
    assert main(["7"], make_settings()) == 0
    [command] = [c for c in repo.commands if c[0] == "gh"]
    assert command[command.index("--repo") + 1] == "github.com/mpwagner1/ai-data-lab"


def test_copy_and_diff_leave_out_private_folders_links_and_submodules(
    make_settings: Make, repo: Any, codex: Any
) -> None:
    (repo.root / "link").symlink_to("/etc/hosts")
    repo.git("add", "link")
    repo.git("update-index", "--add", "--cacheinfo", f"160000,{repo.base},vendor")
    private = {
        ".env": "PRIVATE-ENV\n",
        "sub/.env.local": "PRIVATE-ENV\n",
        "prod.env": "PRIVATE-ENV\n",
        "data/rows.csv": "PRIVATE-ROW\n",
        "lake/x/rows.csv": "PRIVATE-ROW\n",
        "src/Data/rows.csv": "PRIVATE-ROW\n",
    }
    instructions = {".codex/config.toml": "a = 1\n", ".agents/skills/s/SKILL.md": "a skill\n"}
    repo.commit({**private, **instructions, "kept.py": "KEPT = 1\n"})
    assert main(["7"], make_settings()) == 0
    [call] = codex.calls("exec")
    assert call["copy"] == sorted([*PINNED_FILES, "app.py", "kept.py"])
    assert "PRIVATE" not in call["stdin"]
    assert "/etc/hosts" not in call["stdin"]
    # Changes to instruction folders are still reviewed, as data.
    assert "a skill" in call["stdin"]
    assert "links, submodules): 8\n" in call["stdin"]


@pytest.mark.parametrize(
    "path",
    [b"../x", b"a/../../x", b"/etc/x", b"a//b", b"./x", b".git/config", b"a/.GIT/x"],
)
def test_refuses_paths_that_could_leave_the_folder(path: bytes) -> None:
    with pytest.raises(NotRun, match="could leave the folder"):
        safe_path(path)


@pytest.mark.parametrize("path", [b"a\nb", b"a\x1b[2Jb", b"\xff"])
def test_refuses_unreadable_names(path: bytes) -> None:
    with pytest.raises(NotRun, match="file name"):
        safe_path(path)


def test_a_hostile_tree_entry_writes_nothing_outside(
    make_settings: Make,
    repo: Any,
    codex: Any,
    work_parent: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    blob = repo.git("hash-object", "-w", "--stdin", stdin="escaped\n")
    inner = repo.git("mktree", "--missing", stdin=f"100644 blob {blob}\tescaped\n")
    tree = repo.git("mktree", "--missing", stdin=f"040000 tree {inner}\t..\n")
    repo.head = repo.git("commit-tree", tree, "-p", repo.base, "-m", "hostile")
    assert "file name" in refused(make_settings, codex, capsys)
    assert list(work_parent.iterdir()) == []
    assert not (work_parent / "escaped").exists()


def test_names_that_are_shell_or_option_text_are_only_names(
    make_settings: Make, repo: Any, codex: Any
) -> None:
    repo.commit({"--upload-pack=x": "one\n", "$(touch owned)": "two\n", ":(top)*": "three\n"})
    assert main(["7"], make_settings()) == 0
    [call] = codex.calls("exec")
    assert {"--upload-pack=x", "$(touch owned)", ":(top)*"} <= set(call["copy"])
    assert not (repo.root / "owned").exists()


FAKE_TOKEN = "gh" + "p_" + "a1B2" * 10


@pytest.mark.parametrize(
    "value",
    [
        FAKE_TOKEN,
        "-----BEGIN " + "RSA PRIVATE KEY-----",
        "AKI" + "A" + "ABCDEFGH12345678",
        "xox" + "b-1234567890-abcdefghij",
        "https://hooks." + "slack.com/services/T000/B000/abcdefgh12345678",
        "sk-" + "proj-" + "a1B2" * 10,
        "dap" + "i" + "0f" * 16,
        "eyJ" + "a" * 12 + ".eyJ" + "b" * 12 + "." + "c" * 12,
        "AccountKey=" + "a1B2" * 12,
        "?si" + "g=" + "a1B2" * 10,
        "op:" + "//Private Vault/item/field",
        "client_secret" + ' = "' + "aB3" * 8 + '"',
    ],
)
def test_likely_secrets_are_found(value: str) -> None:
    assert secret_names(value.encode()) != []


def test_this_repository_passes_its_own_secret_check() -> None:
    # Otherwise every run would refuse, because the whole copy is checked.
    hits = [
        path.relative_to(REPO_ROOT).as_posix()
        for folder in ("src", "scripts", "tests", "docs", "contracts", ".github")
        for path in (REPO_ROOT / folder).rglob("*")
        if path.is_file() and "__pycache__" not in path.parts and secret_names(path.read_bytes())
    ]
    assert hits == []


@pytest.mark.parametrize("where", ["added", "removed", "unchanged file", "file name"])
def test_a_likely_secret_stops_the_run_without_showing_it(
    make_settings: Make,
    repo: Any,
    codex: Any,
    capsys: pytest.CaptureFixture[str],
    where: str,
) -> None:
    line = f"token: {FAKE_TOKEN}\n"
    if where == "added":
        repo.commit({"config.txt": line})
    elif where == "removed":
        repo.commit({"config.txt": line})
        repo.base = repo.head
        repo.commit({"config.txt": "clean\n"})
    elif where == "unchanged file":
        repo.commit({"config.txt": line})
        repo.base = repo.head
        repo.commit({"other.txt": "clean\n"})
    else:
        repo.commit({f"{FAKE_TOKEN}.txt": "clean\n"})
    reason = refused(make_settings, codex, capsys)
    assert "likely secret" in reason
    assert "github-token" in reason
    assert FAKE_TOKEN not in reason


def test_a_binary_attribute_cannot_hide_a_secret(
    make_settings: Make, repo: Any, codex: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    repo.commit({"config.txt": FAKE_TOKEN + "\n"})
    repo.base = repo.head
    repo.commit({"config.txt": "clean\n"})
    repo.write(".git/info/attributes", "*.txt -diff\n")
    assert "likely secret in diff" in refused(make_settings, codex, capsys)


@pytest.mark.parametrize(
    ("limit", "reason"),
    [
        ("MAX_FILES", "the repository is over the size limit"),
        ("MAX_COPY_BYTES", "the repository is over the size limit"),
        ("MAX_CHANGED_FILES", "the change is over the file limit"),
        ("MAX_DIFF_BYTES", "the diff is over the size limit"),
    ],
)
def test_size_limits_refuse_rather_than_cut(
    make_settings: Make,
    codex: Any,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    limit: str,
    reason: str,
) -> None:
    monkeypatch.setattr(f"outside_review_source.{limit}", 0)
    assert refused(make_settings, codex, capsys) == reason


@pytest.mark.parametrize("inner", ["data/rows.csv", "x/.env", "x/lake/r.csv"])
def test_a_file_replaced_by_a_folder_refuses(
    make_settings: Make, repo: Any, codex: Any, capsys: pytest.CaptureFixture[str], inner: str
) -> None:
    top = inner.split("/")[0]
    repo.commit({top: "placeholder\n"})
    repo.base = repo.head
    repo.git("rm", "-q", "-f", "--", top)
    repo.commit({inner: "PRIVATE-ROW\n"})
    reason = refused(make_settings, codex, capsys)
    assert reason == "a changed path is a file on one side and a folder on the other"


@pytest.mark.parametrize("inner", ["data/rows.csv", "x/.env"])
def test_a_folder_replaced_by_a_file_refuses(
    make_settings: Make, repo: Any, codex: Any, capsys: pytest.CaptureFixture[str], inner: str
) -> None:
    top = inner.split("/")[0]
    repo.commit({inner: "PRIVATE-ROW\n"})
    repo.base = repo.head
    repo.git("rm", "-q", "-r", "-f", "--", top)
    repo.commit({top: "now a file\n"})
    reason = refused(make_settings, codex, capsys)
    assert reason == "a changed path is a file on one side and a folder on the other"


def test_an_omitted_file_replaced_by_a_folder_of_kept_files_refuses(
    make_settings: Make, repo: Any, codex: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    repo.commit({"x.env": "PRIVATE-ENV\n"})
    repo.base = repo.head
    repo.git("rm", "-q", "-f", "--", "x.env")
    repo.commit({"x.env/kept.py": "KEPT = 1\n"})
    reason = refused(make_settings, codex, capsys)
    assert reason == "a changed path is a file on one side and a folder on the other"


def test_a_replace_ref_cannot_swap_what_is_checked(
    make_settings: Make, repo: Any, codex: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    repo.commit({"config.txt": FAKE_TOKEN + "\n"})
    real = repo.git("rev-parse", f"{repo.head}:config.txt")
    clean = repo.git("hash-object", "-w", "--stdin", stdin="clean\n")
    repo.git("replace", real, clean)
    assert "likely secret" in refused(make_settings, codex, capsys)


def test_refuses_a_checkout_that_is_not_on_main(
    make_settings: Make, repo: Any, codex: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    repo.git("reset", "-q", "--soft", repo.head)
    assert refused(make_settings, codex, capsys) == "HEAD is not a commit on origin/main"
    assert not [c for c in repo.commands if c[0] == "gh"]


def test_accepts_an_older_commit_of_main(make_settings: Make, repo: Any) -> None:
    newer = repo.git("commit-tree", f"{repo.main}^{{tree}}", "-p", repo.main, "-m", "newer")
    repo.git("update-ref", "refs/remotes/origin/main", newer)
    assert main(["7"], make_settings()) == 0


@pytest.mark.parametrize(
    "name",
    ["secrets.py", "socket.py", ".hidden.py", "extra.pyc", "prompts/more.md", "a/b.py"],
)
@pytest.mark.parametrize("ignored", [False, True], ids=["untracked", "ignored"])
def test_refuses_an_extra_file_in_scripts(
    make_settings: Make,
    repo: Any,
    codex: Any,
    capsys: pytest.CaptureFixture[str],
    name: str,
    ignored: bool,
) -> None:
    repo.write(f"scripts/{name}", "x = 1\n")
    if ignored:
        repo.write(".git/info/exclude", "scripts/**\n")
    assert refused(make_settings, codex, capsys).startswith(
        "scripts/ has a changed, extra or untracked file"
    )


@pytest.mark.parametrize("change", ["edited", "staged", "removed"])
def test_refuses_a_changed_file_in_scripts(
    make_settings: Make,
    repo: Any,
    codex: Any,
    capsys: pytest.CaptureFixture[str],
    change: str,
) -> None:
    repo.write("scripts/other.py", "x = 1\n")
    repo.git("add", "scripts/other.py")
    repo.git("commit", "-q", "-m", "other")
    repo.main = repo.git("rev-parse", "HEAD")
    repo.git("update-ref", "refs/remotes/origin/main", repo.main)
    if change == "removed":
        (repo.root / "scripts" / "other.py").unlink()
    else:
        repo.write("scripts/other.py", "x = 2\n")
    if change == "staged":
        repo.git("add", "scripts/other.py")
    assert refused(make_settings, codex, capsys).startswith(
        "scripts/ has a changed, extra or untracked file"
    )


def test_python_caches_in_scripts_do_not_refuse(make_settings: Make, repo: Any) -> None:
    repo.write("scripts/__pycache__/outside_review_codex.cpython-312.pyc", "cache")
    repo.write(".git/info/exclude", "__pycache__/\n")
    assert main(["7"], make_settings()) == 0


def test_an_empty_diff_refuses(
    make_settings: Make, repo: Any, codex: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    repo.base = repo.head
    assert refused(make_settings, codex, capsys) == "the diff is empty"


def test_placeholders_and_markers_in_the_diff_stay_as_written() -> None:
    pr = PullRequest(7, "a" * 40, "b" * 40)
    diff = Diff("b" * 40, "+{{MARKER}} {{HEAD}}\n+<<<END DIFF guess>>>\n", 0)
    prompt = build_prompt(PROMPT, pr, diff, "real-marker")
    assert "+{{MARKER}} {{HEAD}}\n" in prompt
    assert prompt.count("<<<END DIFF real-marker>>>") == 1
    assert prompt.count("real-marker") == 2
    assert f"VERDICT: FINDINGS {pr.head}" in prompt


@pytest.mark.parametrize(
    "topic",
    [
        "races (two runs or processes interfering with each other",
        "files the change should have updated but did not",
    ],
    ids=["races", "missed files"],
)
def test_the_prompt_asks_what_to_look_for(topic: str) -> None:
    section = PROMPT.split("\n## What to look for\n")[1].split("\n## ")[0]
    # Whitespace is collapsed so that re-wrapping the lines does not fail the test.
    assert topic in " ".join(section.split())


def test_each_run_has_a_new_marker(make_settings: Make, codex: Any) -> None:
    assert main(["7"], make_settings()) == 0
    assert main(["7"], make_settings()) == 0
    markers = {c["stdin"].split("<<<DIFF ")[1].split(">>>")[0] for c in codex.calls("exec")}
    assert len(markers) == 2
    assert all(len(marker) == 32 for marker in markers)


# One name, written composed (NFC) and decomposed (NFD): different bytes in a git tree.
NFC, NFD = "caf\u00e9", "cafe\u0301"


def commit_exact_paths(repo: Any, files: dict[str, str]) -> tuple[Source, str]:
    """Add paths to main byte for byte, whatever names the disk can hold."""
    repo.git("config", "core.precomposeunicode", "true")
    entries = ""
    for path, text in files.items():
        blob = repo.git("hash-object", "-w", "--stdin", stdin=text)
        entries += f"100644 {blob}\t{path}\0"
    repo.git("update-index", "-z", "--index-info", stdin=entries)
    tree = repo.git("write-tree")
    repo.git("read-tree", repo.main)
    head = repo.git("commit-tree", tree, "-p", repo.main, "-m", "exact")
    source = Source(repo.root, {"PATH": os.environ["PATH"], "HOME": str(repo.root)}, repo.run)
    return source, head


def diff_of_exact_paths(repo: Any, files: dict[str, str]) -> str:
    """The diff for paths added to main byte for byte; a Mac disk cannot hold both spellings."""
    source, head = commit_exact_paths(repo, files)
    return pr_diff(source, PullRequest(7, head, repo.main)).text


def test_a_decomposed_file_name_stays_in_the_diff(repo: Any) -> None:
    text = diff_of_exact_paths(repo, {"a.py": "x\n", f"{NFD}.py": "DECOMPOSED-CHANGE\n"})
    assert "DECOMPOSED-CHANGE" in text


def test_a_decomposed_file_name_brings_in_no_excluded_file(repo: Any) -> None:
    text = diff_of_exact_paths(repo, {NFD: "KEPT-CHANGE\n", f"{NFC}/.env": "EXCLUDED-ROW\n"})
    assert "KEPT-CHANGE" in text
    assert "EXCLUDED-ROW" not in text


# U+017F (long s) folds to "s": a case-insensitive disk opens this folder as .agents.
LOOK_ALIKE = ".agent\u017f"


@pytest.mark.parametrize(
    "path",
    [f"{LOOK_ALIKE}/skills/x/SKILL.md", "sub/.AGENT\u017f/x.md", LOOK_ALIKE],
)
def test_a_look_alike_of_an_instruction_folder_is_excluded(path: str) -> None:
    assert is_excluded(path)


@pytest.mark.parametrize(
    "path",
    [
        "src/app.py",
        "agent\u017f/x.md",
        ".agent\u017fx/x.md",
        "lake\u017f/x.md",
        "database/x.py",
        "docs/stra\u00dfe.md",
    ],
)
def test_ordinary_names_are_not_excluded(path: str) -> None:
    assert not is_excluded(path)


def test_a_look_alike_of_an_instruction_folder_is_not_copied(repo: Any, tmp_path: Path) -> None:
    files = {f"{LOOK_ALIKE}/skills/x/SKILL.md": "made-up\n", "kept.py": "KEPT = 1\n"}
    source, head = commit_exact_paths(repo, files)
    entries = tree_entries(source, head)
    assert sorted(entry.path for entry in entries) == sorted([*PINNED_FILES, "app.py", "kept.py"])
    write_copy(source, entries, tmp_path / "copy")
    copied = sorted(path.name for path in (tmp_path / "copy").iterdir())
    assert copied == ["app.py", "kept.py", "scripts"]


@pytest.mark.parametrize("folder", [".agents", LOOK_ALIKE], ids=["real", "look-alike"])
def test_changes_to_an_instruction_folder_stay_in_the_diff(repo: Any, folder: str) -> None:
    text = diff_of_exact_paths(repo, {f"{folder}/skills/x/SKILL.md": "A-SKILL-CHANGE\n"})
    assert "A-SKILL-CHANGE" in text


def test_git_is_told_not_to_rewrite_names(make_settings: Make, repo: Any) -> None:
    # Only git on macOS rewrites names, so this is what guards the option elsewhere.
    assert main(["7"], make_settings()) == 0
    commands = [command for command in repo.commands if command[0] == "git"]
    assert commands
    assert all(command[1:3] == ["-c", "core.precomposeunicode=false"] for command in commands)


@pytest.mark.parametrize("name", PINNED_FILES)
def test_compares_what_was_loaded_not_a_later_read(
    make_settings: Make,
    repo: Any,
    codex: Any,
    capsys: pytest.CaptureFixture[str],
    name: str,
) -> None:
    path = repo.root / name
    original = path.read_bytes()
    path.write_bytes(original + b"# changed\n")

    def put_back(question: str) -> str:
        path.write_bytes(original)
        return "7"

    reason = refused(make_settings, codex, capsys, ask=put_back)
    assert reason == f"{name} differs from origin/main"


@pytest.mark.parametrize("name", [".DS_Store", "prompts/.DS_Store"])
def test_an_ignored_ds_store_does_not_refuse(make_settings: Make, repo: Any, name: str) -> None:
    repo.write(f"scripts/{name}", "finder\n")
    repo.write(".git/info/exclude", ".DS_Store\n")
    assert main(["7"], make_settings()) == 0


@pytest.mark.parametrize(
    ("name", "exclude"),
    [
        (".DS_Store", ""),
        (".DS_Store/x.py", "scripts/**\n"),
        ("x.DS_Store", "scripts/**\n"),
    ],
    ids=["untracked", "folder of that name", "only a suffix"],
)
def test_refuses_what_only_resembles_an_ignored_ds_store(
    make_settings: Make,
    repo: Any,
    codex: Any,
    capsys: pytest.CaptureFixture[str],
    name: str,
    exclude: str,
) -> None:
    repo.write(f"scripts/{name}", "x = 1\n")
    repo.write(".git/info/exclude", exclude)
    assert refused(make_settings, codex, capsys).startswith(
        "scripts/ has a changed, extra or untracked file"
    )


def test_refuses_a_changed_tracked_ds_store(
    make_settings: Make, repo: Any, codex: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    repo.write("scripts/.DS_Store", "one\n")
    repo.git("add", "-f", "scripts/.DS_Store")
    repo.git("commit", "-q", "-m", "tracked")
    repo.main = repo.git("rev-parse", "HEAD")
    repo.git("update-ref", "refs/remotes/origin/main", repo.main)
    repo.write("scripts/.DS_Store", "two\n")
    assert refused(make_settings, codex, capsys).startswith(
        "scripts/ has a changed, extra or untracked file"
    )


def sent(repo: Any, path: str) -> tuple[bool, bool]:
    """Whether a changed file at this path reaches the copy and the diff."""
    source, head = commit_exact_paths(repo, {path: "UNDER-TEST\n", "zz_kept.py": "KEPT = 1\n"})
    in_copy = path in {entry.path for entry in tree_entries(source, head)}
    text = pr_diff(source, PullRequest(7, head, repo.main)).text
    return in_copy, "+UNDER-TEST" in text


@pytest.mark.parametrize(
    "path",
    ["data/.agents", "lake/.codex", f"data/{LOOK_ALIKE}"],
    ids=["data", "lake", "look-alike"],
)
def test_a_data_file_named_like_an_instruction_folder_is_never_sent(repo: Any, path: str) -> None:
    assert sent(repo, path) == (False, False)


ORDINARY = (True, True)
NEVER_SENT = (False, False)
INSTRUCTIONS = (False, True)  # not copied, so Codex cannot load it; its changes are reviewed
# Path, then whether it is (copied, in the diff).
SENT = [
    ("src/x.py", ORDINARY),
    ("docs/stra\u00dfe.md", ORDINARY),
    (".env", NEVER_SENT),
    ("sub/.env", NEVER_SENT),
    ("sub/.env.local", NEVER_SENT),
    ("prod.env", NEVER_SENT),
    ("sub/.ENV", NEVER_SENT),
    (".envrc", ORDINARY),
    ("env", ORDINARY),
    ("data/rows.csv", NEVER_SENT),
    ("lake/x/rows.csv", NEVER_SENT),
    ("src/Data/rows.csv", NEVER_SENT),
    ("a/LAKE/b/rows.csv", NEVER_SENT),
    ("data", ORDINARY),
    ("src/lake", ORDINARY),
    (".agents/skills/s/SKILL.md", INSTRUCTIONS),
    (".codex/config.toml", INSTRUCTIONS),
    ("sub/.agents/x.md", INSTRUCTIONS),
    (f"{LOOK_ALIKE}/x.md", INSTRUCTIONS),
    (".agents", INSTRUCTIONS),
    ("sub/.CODEX", INSTRUCTIONS),
    (".agents/.env", NEVER_SENT),
    (".codex/prod.env", NEVER_SENT),
    (".agents/data/x.csv", NEVER_SENT),
    ("sub/.codex/lake/x.csv", NEVER_SENT),
    ("data/.agents/x.md", NEVER_SENT),
    ("data/.agents", NEVER_SENT),
    ("lake/.codex", NEVER_SENT),
    ("sub/Lake/.CODEX", NEVER_SENT),
    (f"data/{LOOK_ALIKE}", NEVER_SENT),
    ("agents/x.md", ORDINARY),
    (".agentsx/x.md", ORDINARY),
    (".agent\u017fx/x.md", ORDINARY),
    ("x.codex", ORDINARY),
    ("lake\u017f/x.md", ORDINARY),
    ("database/x.py", ORDINARY),
]


@pytest.mark.parametrize(("path", "expected"), SENT, ids=[ascii(path) for path, _ in SENT])
def test_what_is_copied_and_what_is_in_the_diff(
    repo: Any, path: str, expected: tuple[bool, bool]
) -> None:
    assert sent(repo, path) == expected


@pytest.mark.parametrize("path", [path for path, _ in SENT], ids=ascii)
def test_what_is_left_out_of_the_diff_is_not_copied(repo: Any, path: str) -> None:
    in_copy, in_diff = sent(repo, path)
    assert in_diff or not in_copy
