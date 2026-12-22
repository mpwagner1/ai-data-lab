"""Tests for the dependency audit. Fake git, uv and pip-audit: no network."""

import subprocess
from collections import Counter
from pathlib import Path
from typing import Any

import pytest

from audit_dependencies import (
    AuditError,
    batches,
    build_pins,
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
            output = "".join(f"{name}\0" for name in self.files)
            return subprocess.CompletedProcess(command, 0, output)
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
    _write(tmp_path, "docs/requirements-docs.txt", "documented==1.0\n")
    _write(tmp_path, "requirements/base.txt", "based==2.0\n")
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
        ("notes.txt", False),
        ("docs/requirements.md", False),
    ],
)
def test_requirements_file_names(name: str, expected: bool) -> None:
    assert is_requirements_file(name) is expected
