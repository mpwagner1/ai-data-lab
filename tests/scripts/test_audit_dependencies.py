"""Tests for the dependency audit. Fake git, uv and pip-audit: no network."""

import runpy
import shutil
import subprocess
import sys
from collections import Counter
from pathlib import Path
from typing import Any

import pytest

from audit_dependencies import (
    AuditError,
    batches,
    build_pins,
    export_lock,
    is_lock_file,
    is_requirements_file,
    main,
    requirement_pins,
)
from risk_register import scan_text

PYPROJECT = """
[build-system]
requires = ["build-tool==1.0"]

[tool.uv]
build-constraint-dependencies = ["build-helper==2.0"]
"""

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "audit_dependencies.py"
HASH = "--hash=sha256:abc"
WORKSPACE = """
[project]
name = "root-proj"
version = "0"
requires-python = ">=3.12"

[tool.uv.workspace]
members = ["pkgs/*"]
"""
MEMBER = '[project]\nname = "member"\nversion = "0"\nrequires-python = ">=3.12"\n'
WORKSPACE_LOCK = """
version = 1
revision = 5
requires-python = ">=3.12"

[manifest]
members = ["member", "root-proj"]

[[package]]
name = "member"
version = "0"
source = { virtual = "pkgs/member" }

[[package]]
name = "root-proj"
version = "0"
source = { virtual = "." }
"""
LOCK = """
[[package]]
name = "the-project"
version = "0"
source = { editable = "." }

[[package]]
name = "a-member"
version = "0"
source = { virtual = "member" }

[[package]]
name = "Kept_Pkg"
version = "1.0"
source = { registry = "https://example.test/simple" }

[[package]]
name = "other"
version = "2.0"
source = { registry = "https://example.test/simple" }
"""


class FakeRun:
    """Stands in for git, uv export and pip-audit, and records what each was asked."""

    def __init__(
        self,
        files: list[str],
        exports: dict[str, str] | None = None,
        audit_codes: dict[str, int] | None = None,
        export_code: int = 0,
    ) -> None:
        self.files = files
        self.exports = exports or {}
        self.audit_codes = audit_codes or {}
        self.export_code = export_code
        self.export_folders: list[Path] = []
        self.audited: list[list[str]] = []
        self.audit_commands: list[list[str]] = []
        self.audit_environments: list[dict[str, str]] = []

    def __call__(self, command: list[str], **options: Any) -> subprocess.CompletedProcess[str]:
        if command[0] == "git":
            # A tracked lock file exists on disk; an empty one locks nothing.
            for name in self.files:
                lock = Path(options["cwd"]) / name
                if lock.name == "uv.lock" and not lock.exists():
                    lock.parent.mkdir(parents=True, exist_ok=True)
                    lock.touch()
            output = "".join(f"{name}\0" for name in self.files)
            return subprocess.CompletedProcess(command, 0, output)
        if command[:3] == ["uv", "workspace", "dir"]:
            return subprocess.CompletedProcess(command, 0, f"{options['cwd']}\n")
        if command[0] == "uv":
            folder = Path(options["cwd"])
            self.export_folders.append(folder)
            output = self.exports.get(folder.name, "root-package==1.0\n")
            return subprocess.CompletedProcess(command, self.export_code, output)
        requirements = Path(command[command.index("--requirement") + 1])
        pins = requirements.read_text(encoding="utf-8").split()
        self.audited.append(pins)
        self.audit_commands.append(command)
        self.audit_environments.append(options["env"])
        code = max((self.audit_codes.get(pin, 0) for pin in pins), default=0)
        return subprocess.CompletedProcess(command, code)


def _write(root: Path, name: str, text: str) -> None:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_a_second_lock_file_in_a_subfolder_is_found_and_audited(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run = FakeRun(["uv.lock", "tools/extra/uv.lock"], exports={"extra": "nested==3.0\n"})

    assert main([], tmp_path, run) == 0
    assert run.export_folders == [tmp_path, tmp_path / "tools" / "extra"]
    assert run.audited == [["root-package==1.0"], ["nested==3.0"]]
    assert "found file='tools/extra/uv.lock'" in capsys.readouterr().out


def test_requirements_files_anywhere_are_audited(tmp_path: Path) -> None:
    _write(tmp_path, "docs/requirements-docs.txt", f"documented==1.0 {HASH}\n")
    _write(tmp_path, "requirements/base.txt", f"based==2.0 {HASH}\n")
    run = FakeRun(["docs/requirements-docs.txt", "requirements/base.txt"])

    assert main([], tmp_path, run) == 0
    assert run.audited == [["documented==1.0"], ["based==2.0"]]


@pytest.mark.parametrize(
    "name", ["poetry.lock", "web/package-lock.json", "go.sum", "pylock.toml", "Gemfile.lock"]
)
def test_an_unsupported_lock_type_fails(
    name: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run = FakeRun(["uv.lock", name])

    assert main([], tmp_path, run) == 1
    assert f"error={name!r}: unsupported lock file type" in capsys.readouterr().out
    assert run.audited == [["root-package==1.0"]]


@pytest.mark.parametrize("name", ["uv.toml", "tools/extra/uv.toml", "UV.toml"])
def test_a_uv_toml_anywhere_fails(
    name: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # The file is never written: it is refused by name, not read.
    run = FakeRun(["uv.lock", name])

    assert main([], tmp_path, run) == 1
    output = capsys.readouterr().out
    assert f"found file={name!r}" in output
    assert f"error={name!r}: uv.toml is not supported" in output
    assert "pyproject.toml" in output
    assert run.audited == [["root-package==1.0"]]


@pytest.mark.parametrize("name", ["docs/uv.toml.md", "my-uv.toml", "uv.toml/notes.md"])
def test_a_name_that_only_resembles_uv_toml_passes(name: str, tmp_path: Path) -> None:
    assert main([], tmp_path, FakeRun(["uv.lock", name])) == 0


@pytest.mark.parametrize("files", [[], ["README.md"], ["pyproject.toml"]])
def test_an_empty_dependency_file_list_fails(files: list[str], tmp_path: Path) -> None:
    _write(tmp_path, "pyproject.toml", PYPROJECT)

    assert main([], tmp_path, FakeRun(files)) == 1


def test_a_failed_audit_fails_and_the_other_files_are_still_audited(tmp_path: Path) -> None:
    run = FakeRun(
        ["a/uv.lock", "b/uv.lock"],
        exports={"a": "vulnerable==1.0\n", "b": "fine==1.0\n"},
        audit_codes={"vulnerable==1.0": 1},
    )

    assert main([], tmp_path, run) == 1
    assert run.audited == [["vulnerable==1.0"], ["fine==1.0"]]


def test_a_tool_that_errors_fails(tmp_path: Path) -> None:
    run = FakeRun(["uv.lock"], audit_codes={"root-package==1.0": 2})

    assert main([], tmp_path, run) == 1


def test_a_tool_that_cannot_start_raises(tmp_path: Path) -> None:
    def missing(command: list[str], **options: Any) -> subprocess.CompletedProcess[str]:
        if command[0] == "git":
            return subprocess.CompletedProcess(command, 0, "uv.lock\0")
        raise FileNotFoundError(command[0])

    with pytest.raises(FileNotFoundError):
        main([], tmp_path, missing)


def test_a_failed_export_fails_even_with_output(tmp_path: Path) -> None:
    run = FakeRun(["uv.lock"], export_code=2)

    assert main([], tmp_path, run) == 1
    assert run.audited == []


@pytest.mark.parametrize("text", ["", "# nothing here\n"])
def test_a_requirements_file_with_no_requirements_fails(text: str, tmp_path: Path) -> None:
    _write(tmp_path, "requirements.txt", text)

    assert main([], tmp_path, FakeRun(["requirements.txt"])) == 1


def test_build_pins_are_audited(tmp_path: Path) -> None:
    _write(tmp_path, "pyproject.toml", PYPROJECT)
    _write(tmp_path, "sub/pyproject.toml", '[build-system]\nrequires = ["other-tool==3.0"]\n')
    run = FakeRun(["uv.lock", "pyproject.toml", "sub/pyproject.toml"])

    assert main([], tmp_path, run) == 0
    assert run.audited == [
        ["root-package==1.0"],
        ["build-helper==2.0", "build-tool==1.0"],
        ["other-tool==3.0"],
    ]


def test_a_vulnerable_build_pin_fails(tmp_path: Path) -> None:
    _write(tmp_path, "pyproject.toml", PYPROJECT)
    run = FakeRun(["uv.lock", "pyproject.toml"], audit_codes={"build-helper==2.0": 1})

    assert main([], tmp_path, run) == 1


@pytest.mark.parametrize(
    "text",
    [
        '[build-system]\nrequires = ["build-tool>=1.0"]\n',
        '[tool.uv]\nbuild-constraint-dependencies = ["build-helper"]\n',
    ],
)
def test_an_unpinned_build_tool_fails(text: str, tmp_path: Path) -> None:
    _write(tmp_path, "pyproject.toml", text)

    assert main([], tmp_path, FakeRun(["uv.lock", "pyproject.toml"])) == 1


def test_a_pyproject_with_no_build_pins_says_so(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _write(tmp_path, "pyproject.toml", '[project]\nname = "x"\n')

    assert main([], tmp_path, FakeRun(["uv.lock", "pyproject.toml"])) == 0
    assert "reason=no_build_pins" in capsys.readouterr().out
    assert build_pins("", "pyproject.toml") == []


@pytest.mark.parametrize(
    "line",
    [
        "package",
        "package>=1.0",
        "package~=1.0",
        "package==1.*",
        "package===1.0",
        "package>=1.0,==1.5",
        "package @ https://user:hidden-token@example.test/p.whl",
        "https://example.test/p.whl",
        "-r other.txt",
        "-e .",
        "--index-url https://example.test/simple",
    ],
)
def test_a_requirement_without_an_exact_version_is_refused(line: str) -> None:
    with pytest.raises(AuditError) as error:
        requirement_pins(f"good==1.0\n{line}\n", "requirements.txt")

    assert "entry 2" in str(error.value)
    assert "hidden-token" not in str(error.value)


def test_markers_hashes_extras_and_comments_do_not_hide_a_requirement() -> None:
    text = (
        "# header\n"
        "Win_Only==1.0 ; sys_platform == 'win32'  # why\n"
        "hashed[extra]==2.0 \\\n    --hash=sha256:abc \\\n    --hash=sha256:def\n"
    )

    assert requirement_pins(text, "requirements.txt") == [("win-only", "1.0"), ("hashed", "2.0")]


def test_two_versions_of_one_package_go_into_separate_batches() -> None:
    pins = [("a", "1"), ("a", "2"), ("b", "1"), ("a", "1")]

    assert batches(pins) == [[("a", "1"), ("b", "1")], [("a", "2")]]


def test_every_batch_is_audited_after_one_fails(tmp_path: Path) -> None:
    exports = {tmp_path.name: "a==1\na==2\n"}
    run = FakeRun(["uv.lock"], exports=exports, audit_codes={"a==1": 1})

    assert main([], tmp_path, run) == 1
    assert run.audited == [["a==1"], ["a==2"]]


def test_pip_audit_runs_strict_with_no_ignores_and_a_clean_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PIP_AUDIT_VULNERABILITY_SERVICE", "osv")
    run = FakeRun(["uv.lock"])

    assert main([], tmp_path, run) == 0
    [command] = run.audit_commands
    assert command[1:4] == ["-I", "-m", "pip_audit"]
    assert {"--strict", "--no-deps", "--disable-pip", "--cache-dir"} <= set(command)
    assert "--ignore-vuln" not in command
    assert not [key for key in run.audit_environments[0] if key.startswith("PIP_AUDIT_")]


def test_an_accepted_advisory_is_passed_on(tmp_path: Path) -> None:
    run = FakeRun(["uv.lock"])

    assert main(["--ignore-vuln", "GHSA-aaaa-bbbb"], tmp_path, run) == 0
    assert run.audit_commands[0][-2:] == ["--ignore-vuln", "GHSA-aaaa-bbbb"]


@pytest.mark.parametrize(
    "argv",
    [["--ignore-v", "GHSA-aaaa"], ["--ignore-vuln", "anything"], ["--skip-editable"]],
)
def test_no_other_way_to_ignore_is_accepted(argv: list[str], tmp_path: Path) -> None:
    with pytest.raises(SystemExit) as stopped:
        main(argv, tmp_path, FakeRun(["uv.lock"]))

    assert stopped.value.code != 0


def test_an_accepted_advisory_in_the_workflow_needs_a_register_entry() -> None:
    name = ".github/workflows/ci.yml"
    text = "run: python scripts/audit_dependencies.py --ignore-vuln GHSA-aaaa-bbbb\n"

    assert scan_text(name, text) == Counter({(name, "ignore-vuln", "GHSA-aaaa-bbbb"): 1})


@pytest.mark.parametrize("name", ["uv.lock", "a/poetry.lock", "package-lock.json", "pylock.x.toml"])
def test_lock_file_names(name: str) -> None:
    assert is_lock_file(name)


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("requirements.txt", True),
        ("a/dev-requirements.in", True),
        ("constraints.txt", True),
        ("requirements/prod.txt", True),
        ("requirements-dev/base.txt", True),
        ("a/Dev_Requirements/x/base.in", True),
        ("notes.txt", False),
        ("docs/requirements.md", False),
    ],
)
def test_requirements_file_names(name: str, expected: bool) -> None:
    assert is_requirements_file(name) is expected


def test_a_comment_ending_in_a_backslash_does_not_hide_the_next_line() -> None:
    text = "good==1.0\n# note \\\nhidden==2.0\n  # indented \\\r\nlast==3.0\n"

    assert requirement_pins(text, "requirements.txt") == [
        ("good", "1.0"),
        ("hidden", "2.0"),
        ("last", "3.0"),
    ]


@pytest.mark.parametrize("folder", ["bare", "pkgs/member"])
def test_a_lock_file_that_uv_would_swap_for_a_parents_fails(
    folder: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Real uv: only it can show which lock file it reads.
    monkeypatch.setenv("UV_OFFLINE", "1")
    _write(tmp_path, "pyproject.toml", WORKSPACE)
    _write(tmp_path, "pkgs/member/pyproject.toml", MEMBER)
    _write(tmp_path, "uv.lock", WORKSPACE_LOCK)
    _write(tmp_path, f"{folder}/uv.lock", WORKSPACE_LOCK)

    with pytest.raises(AuditError, match="not the project uv would export"):
        export_lock(tmp_path, f"{folder}/uv.lock", subprocess.run)


def test_a_folder_uv_finds_no_project_for_fails(tmp_path: Path) -> None:
    def no_project(command: list[str], **options: Any) -> subprocess.CompletedProcess[str]:
        code = 2 if command[1] == "workspace" else 0
        return subprocess.CompletedProcess(command, code, f"{options['cwd']}\n")

    with pytest.raises(AuditError, match="not the project uv would export"):
        export_lock(tmp_path, "uv.lock", no_project)


@pytest.mark.parametrize(
    "export", ["kept-pkg==1.0\n", "kept-pkg==1.0\nother==9.9\n"], ids=["name", "version"]
)
def test_an_export_that_leaves_out_a_locked_package_fails(
    export: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _write(tmp_path, "uv.lock", LOCK)
    run = FakeRun(["uv.lock"], exports={tmp_path.name: export})

    assert main([], tmp_path, run) == 1
    assert "uv export left out 1 locked packages" in capsys.readouterr().out
    assert run.audited == []


def test_editable_and_virtual_packages_need_not_be_exported(tmp_path: Path) -> None:
    _write(tmp_path, "uv.lock", LOCK)
    run = FakeRun(["uv.lock"], exports={tmp_path.name: "kept-pkg==1.0\nother==2.0\n"})

    assert main([], tmp_path, run) == 0


@pytest.mark.parametrize(
    "text",
    [
        f"# coding: utf-7\nsafe==1.0 {HASH}\n",
        f"# first\n# -*- coding=utf-7 -*-\nsafe==1.0 {HASH}\n",
        f"safe==1.0 {HASH}  # caf\u00e9\n",
        f"\ufeffsafe==1.0 {HASH}\n",
    ],
    ids=["coding-line-1", "coding-line-2", "non-ascii", "byte-order-mark"],
)
def test_a_requirements_file_pip_could_decode_differently_fails(
    text: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _write(tmp_path, "requirements.txt", text)
    run = FakeRun(["requirements.txt"])

    assert main([], tmp_path, run) == 1
    assert "plain ASCII with no coding comment" in capsys.readouterr().out
    assert run.audited == []


@pytest.mark.parametrize("line", ["unhashed==1.0", f"unhashed==1.0  # {HASH}"])
def test_a_requirements_file_entry_without_a_hash_fails(
    line: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _write(tmp_path, "requirements.txt", f"hashed==1.0 {HASH}\n{line}\n")
    run = FakeRun(["requirements.txt"])

    assert main([], tmp_path, run) == 1
    assert "entry 2: no --hash" in capsys.readouterr().out
    assert run.audited == []


def test_extra_build_dependencies_fail(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    text = '[tool.uv.extra-build-dependencies]\nsome-package = ["extra-tool==0.1"]\n'
    _write(tmp_path, "pyproject.toml", text)

    assert main([], tmp_path, FakeRun(["uv.lock", "pyproject.toml"])) == 1
    assert "extra-build-dependencies is not supported" in capsys.readouterr().out


@pytest.mark.parametrize("code", [0, 1])
def test_the_script_exits_with_the_audit_result(
    code: int, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A copy, so that the script's own root is the temporary folder.
    script = tmp_path / "scripts" / SCRIPT.name
    script.parent.mkdir()
    shutil.copy(SCRIPT, script)
    run = FakeRun(["uv.lock"], audit_codes={"root-package==1.0": code})
    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(sys, "argv", [str(script)])

    with pytest.raises(SystemExit) as stopped:
        runpy.run_path(str(script), run_name="__main__")

    assert stopped.value.code == code
    assert run.audited == [["root-package==1.0"]]
