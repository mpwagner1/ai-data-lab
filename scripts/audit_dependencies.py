"""Audit every tracked dependency file for known vulnerabilities with pip-audit.

Fails closed: anything that cannot be read or audited makes the run exit non-zero.
"""

import argparse
import os
import re
import subprocess
import sys
import tempfile
import tomllib
from collections.abc import Callable
from pathlib import Path, PurePosixPath

from packaging.requirements import InvalidRequirement, Requirement
from packaging.utils import canonicalize_name

Runner = Callable[..., subprocess.CompletedProcess[str]]
# (canonical name, version)
Pin = tuple[str, str]

AUDITABLE_LOCKS = {"uv.lock"}
# Lock files whose names do not end in ".lock".
OTHER_LOCK_NAMES = {
    ".terraform.lock.hcl",
    "bun.lockb",
    "conda-lock.yml",
    "go.sum",
    "npm-shrinkwrap.json",
    "package-lock.json",
    "packages.lock.json",
    "pnpm-lock.yaml",
}
PYLOCK_NAME = re.compile(r"pylock(\..+)?\.toml")
ADVISORY_ID = re.compile(r"(GHSA|PYSEC|CVE)-[A-Za-z0-9-]+")
HASH_OPTION = re.compile(r"\s--hash[=\s]\S+")
COMMENT = re.compile(r"(^|\s)#.*")
# pip decodes a requirements file with the encoding such a comment names.
CODING_COMMENT = re.compile(rb"#.*coding[=:]")


class AuditError(Exception):
    """A dependency file that cannot be audited as it stands."""


def tracked_files(root: Path, run: Runner) -> list[str]:
    command = ["git", "ls-files", "-z"]
    result = run(command, cwd=root, stdout=subprocess.PIPE, text=True, check=True)
    return [name for name in result.stdout.split("\0") if name]


def is_lock_file(name: str) -> bool:
    base = PurePosixPath(name).name.lower()
    return base.endswith(".lock") or base in OTHER_LOCK_NAMES or bool(PYLOCK_NAME.fullmatch(base))


def is_requirements_file(name: str) -> bool:
    path = PurePosixPath(name.lower())
    if path.suffix not in {".txt", ".in"}:
        return False
    # "requirements" counts anywhere in the path, "constraints" only in the file name.
    return "requirements" in str(path) or "constraints" in path.name


def is_uv_config(name: str) -> bool:
    return PurePosixPath(name).name.lower() == "uv.toml"


def exact_pin(text: str, where: str) -> Pin:
    """The name and version of one requirement; the marker is dropped so it is always audited."""
    # The text is never echoed: a URL requirement can carry a credential.
    try:
        requirement = Requirement(text)
    except InvalidRequirement:
        raise AuditError(f"{where}: not a plain requirement") from None
    specifiers = list(requirement.specifier)
    if (
        requirement.url
        or len(specifiers) != 1
        or specifiers[0].operator != "=="
        or "*" in specifiers[0].version
    ):
        raise AuditError(f"{where}: no exact version")
    return canonicalize_name(requirement.name), specifiers[0].version


def requirement_pins(text: str, name: str, *, hashed: bool = False) -> list[Pin]:
    pins: list[Pin] = []
    # As pip does, a full-line comment never continues onto the next line.
    lines = ("" if line.lstrip().startswith("#") else line for line in text.splitlines())
    joined = "\n".join(lines).replace("\\\n", " ")
    for number, raw in enumerate(joined.splitlines(), start=1):
        entry = COMMENT.sub("", raw)
        line = HASH_OPTION.sub("", entry).strip()
        if not line:
            continue
        # Includes and index options could pull in packages that are never audited.
        if line.startswith("-"):
            raise AuditError(f"{name!r} entry {number}: option lines are not supported")
        pins.append(exact_pin(line, f"{name!r} entry {number}"))
        # With --no-deps, only hashes make pip refuse a dependency that is not listed.
        if hashed and not HASH_OPTION.search(entry):
            raise AuditError(f"{name!r} entry {number}: no --hash")
    return pins


def file_pins(root: Path, name: str) -> list[Pin]:
    data = (root / name).read_bytes()
    if not data.isascii() or any(map(CODING_COMMENT.search, data.split(b"\n")[:2])):
        raise AuditError(f"{name!r}: not plain ASCII with no coding comment")
    return requirement_pins(data.decode("ascii"), name, hashed=True)


def build_pins(text: str, name: str) -> list[Pin]:
    """Build tools are not in uv.lock, so read them from pyproject.toml."""
    project = tomllib.loads(text)
    if "extra-build-dependencies" in project.get("tool", {}).get("uv", {}):
        raise AuditError(f"{name!r}: tool.uv.extra-build-dependencies is not supported")
    tables = {
        "build-system.requires": project.get("build-system", {}).get("requires", []),
        "tool.uv.build-constraint-dependencies": project.get("tool", {})
        .get("uv", {})
        .get("build-constraint-dependencies", []),
    }
    return [
        exact_pin(entry, f"{name!r} {table} entry {number}")
        for table, entries in tables.items()
        for number, entry in enumerate(entries, start=1)
    ]


def locked_pins(path: Path) -> set[Pin]:
    """Every package in a uv.lock except the project's own editable and virtual ones."""
    lock = tomllib.loads(path.read_text(encoding="utf-8"))
    return {
        (canonicalize_name(package["name"]), package["version"])
        for package in lock.get("package", [])
        if not {"editable", "virtual"} & package["source"].keys()
    }


def export_lock(root: Path, name: str, run: Runner) -> list[Pin]:
    folder = (root / name).parent
    # uv searches parent folders, so it can export another lock file than this one.
    found = run(
        ["uv", "workspace", "dir"], cwd=folder, stdout=subprocess.PIPE, text=True, check=False
    )
    if found.returncode != 0 or Path(found.stdout.strip()).resolve() != folder.resolve():
        raise AuditError(f"{name!r}: not the project uv would export from its folder")
    command = [
        "uv",
        "export",
        "--locked",
        "--all-packages",
        "--all-extras",
        "--all-groups",
        "--no-hashes",
        "--no-header",
        "--no-annotate",
        "--no-emit-workspace",
    ]
    result = run(command, cwd=folder, stdout=subprocess.PIPE, text=True, check=False)
    if result.returncode != 0:
        raise AuditError(f"{name!r}: uv export failed with exit code {result.returncode}")
    pins = requirement_pins(result.stdout, name)
    # UV_* variables and uv settings can drop packages from an export that still succeeds.
    if missing := locked_pins(root / name) - set(pins):
        raise AuditError(f"{name!r}: uv export left out {len(missing)} locked packages")
    return pins


def batches(pins: list[Pin]) -> list[list[Pin]]:
    """Split so that no batch names a package twice, which pip-audit rejects."""
    result: list[dict[str, str]] = []
    for name, version in sorted(set(pins)):
        batch = next((batch for batch in result if name not in batch), None)
        if batch is None:
            batch = {}
            result.append(batch)
        batch[name] = version
    return [list(batch.items()) for batch in result]


def audit_batch(pins: list[Pin], ignored: list[str], run: Runner) -> bool:
    # PIP_AUDIT_* variables can change the service or output, so none are passed on.
    env = {key: value for key, value in os.environ.items() if not key.startswith("PIP_AUDIT_")}
    with tempfile.TemporaryDirectory() as folder:
        requirements = Path(folder) / "requirements.txt"
        requirements.write_text("".join(f"{n}=={v}\n" for n, v in pins), encoding="utf-8")
        command = [
            sys.executable,
            "-I",
            "-m",
            "pip_audit",
            "--requirement",
            str(requirements),
            "--no-deps",
            "--disable-pip",
            "--strict",
            "--progress-spinner",
            "off",
            # An empty cache, so an unreachable service cannot be hidden by an old answer.
            "--cache-dir",
            str(Path(folder) / "cache"),
        ]
        for advisory in ignored:
            command += ["--ignore-vuln", advisory]
        return run(command, cwd=folder, env=env, check=False).returncode == 0


def audit_source(label: str, pins: list[Pin], ignored: list[str], run: Runner) -> bool:
    print(f"audit source={label} packages={len(set(pins))}", flush=True)
    # A list, not a generator: every batch is audited even after one fails.
    passed = all([audit_batch(batch, ignored, run) for batch in batches(pins)])
    print(f"audit source={label} result={'passed' if passed else 'failed'}", flush=True)
    return passed


def collect_pins(root: Path, name: str, run: Runner) -> list[Pin]:
    # uv reads build settings from it that are never audited, so it is refused unread.
    if is_uv_config(name):
        raise AuditError(f"{name!r}: uv.toml is not supported; put its settings in pyproject.toml")
    base = PurePosixPath(name).name
    if base == "pyproject.toml":
        return build_pins((root / name).read_text(encoding="utf-8"), name)
    if is_lock_file(name):
        if base not in AUDITABLE_LOCKS:
            raise AuditError(f"{name!r}: unsupported lock file type")
        pins = export_lock(root, name, run)
    else:
        pins = file_pins(root, name)
    if not pins:
        raise AuditError(f"{name!r}: no requirements found")
    return pins


def audit_repository(root: Path, ignored: list[str], run: Runner) -> int:
    names = tracked_files(root, run)
    dependency_files = [n for n in names if is_lock_file(n) or is_requirements_file(n)]
    if not dependency_files:
        print("error=no_lock_or_requirements_files", flush=True)
        return 1
    projects = [n for n in names if PurePosixPath(n).name == "pyproject.toml"]
    sources = dependency_files + projects + [n for n in names if is_uv_config(n)]
    for name in sources:
        print(f"found file={name!r}", flush=True)

    failed = 0
    for name in sources:
        try:
            pins = collect_pins(root, name, run)
            if not pins:
                print(f"audit source={name!r} packages=0 reason=no_build_pins", flush=True)
            elif not audit_source(repr(name), pins, ignored, run):
                failed += 1
        except AuditError as error:
            print(f"error={error}", flush=True)
            failed += 1
    print(f"summary sources={len(sources)} failed={failed}", flush=True)
    return 1 if failed else 0


def advisory_id(value: str) -> str:
    if not ADVISORY_ID.fullmatch(value):
        raise argparse.ArgumentTypeError("not a GHSA, PYSEC or CVE id")
    return value


def main(argv: list[str], root: Path, run: Runner = subprocess.run) -> int:
    # No abbreviations: the risk register test only finds the option spelled in full.
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument(
        "--ignore-vuln",
        action="append",
        default=[],
        type=advisory_id,
        help="accepted advisory; needs an entry in docs/risk-register.toml",
    )
    arguments = parser.parse_args(argv)
    return audit_repository(root, arguments.ignore_vuln, run)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], Path(__file__).resolve().parents[1]))
