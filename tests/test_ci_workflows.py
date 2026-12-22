"""Guards for the GitHub Actions workflows that linters do not enforce."""

import json
import os
import re
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

WORKFLOWS = Path(__file__).resolve().parents[1] / ".github" / "workflows"
PINNED_USES = re.compile(r"uses:\s+\S+@[0-9a-f]{40}\s+# v\d+\.\d+\.\d+$")


def _workflow_files() -> list[Path]:
    return sorted([*WORKFLOWS.glob("*.yml"), *WORKFLOWS.glob("*.yaml")])


def _load(path: Path) -> dict[str, Any]:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def test_every_action_is_pinned_to_a_sha_with_a_version_comment() -> None:
    unpinned = [
        f"{path.name}: {line.strip()}"
        for path in _workflow_files()
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip().removeprefix("- ").startswith("uses:") and not PINNED_USES.search(line)
    ]
    assert unpinned == []


def test_every_workflow_defaults_to_read_only_contents() -> None:
    for path in _workflow_files():
        assert _load(path).get("permissions") == {"contents": "read"}, path.name


def test_every_checkout_drops_its_credentials() -> None:
    for path in _workflow_files():
        for job in _load(path)["jobs"].values():
            for step in job.get("steps", []):
                if step.get("uses", "").startswith("actions/checkout@"):
                    assert step["with"]["persist-credentials"] is False, path.name


# Report-only jobs, left out of the merge gate on purpose.
NOT_GATED = {"coverage"}
# The one step allowed to fail without failing its job: (workflow, job, action).
NON_BLOCKING_STEPS = {("ci.yml", "coverage", "codecov/codecov-action")}


def test_ci_green_needs_every_other_job_and_always_runs() -> None:
    jobs = _load(WORKFLOWS / "ci.yml")["jobs"]
    gate = jobs["ci-green"]
    assert gate["name"] == "CI green"
    assert gate["if"] == "always()"
    assert set(gate["needs"]) == set(jobs) - {"ci-green"} - NOT_GATED


def test_no_job_or_step_continues_on_error() -> None:
    for path in _workflow_files():
        for name, job in _load(path)["jobs"].items():
            assert "continue-on-error" not in job, f"{path.name}: {name}"
            for step in job.get("steps", []):
                action = step.get("uses", "").partition("@")[0]
                if (path.name, name, action) in NON_BLOCKING_STEPS:
                    continue
                assert "continue-on-error" not in step, f"{path.name}: {name}"


def _gate_step() -> dict[str, Any]:
    steps = _load(WORKFLOWS / "ci.yml")["jobs"]["ci-green"]["steps"]
    assert len(steps) == 1
    # No `if`, `shell` or other key that could skip or soften the check.
    assert set(steps[0]) == {"name", "env", "run"}
    return steps[0]


def _run_gate(needs: dict[str, dict[str, str]]) -> int:
    """Run the script from ci.yml the way the runner does and return its exit code."""
    command = ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", _gate_step()["run"]]
    env = {**os.environ, "NEEDS": json.dumps(needs)}
    return subprocess.run(command, env=env, capture_output=True, check=False).returncode


def test_ci_green_reads_the_results_of_its_needs() -> None:
    assert _gate_step()["env"] == {"NEEDS": "${{ toJSON(needs) }}"}


def test_ci_green_passes_when_every_job_succeeded() -> None:
    assert _run_gate({"a": {"result": "success"}, "b": {"result": "success"}}) == 0


@pytest.mark.parametrize("result", ["failure", "cancelled", "skipped", ""])
def test_ci_green_fails_when_any_job_did_not_succeed(result: str) -> None:
    assert _run_gate({"a": {"result": "success"}, "b": {"result": result}}) != 0
    assert _run_gate({"a": {"result": result}, "b": {"result": "success"}}) != 0


def test_ci_green_fails_with_no_results() -> None:
    assert _run_gate({}) != 0


def _ci_job(name: str) -> dict[str, Any]:
    return _load(WORKFLOWS / "ci.yml")["jobs"][name]


def _without_shas(job: dict[str, Any]) -> dict[str, Any]:
    """Drop each action's SHA, so a version bump does not have to edit the expected jobs."""
    steps = [
        {**step, "uses": step["uses"].partition("@")[0]} if "uses" in step else step
        for step in job["steps"]
    ]
    return {**job, "steps": steps}


CHECKOUT = {
    "name": "Checkout repository",
    "uses": "actions/checkout",
    "with": {"persist-credentials": False},
}
# Exact on purpose: any added step, input, env, condition or permission needs a change here.
PYTEST_JOB = {
    "name": "pytest",
    "runs-on": "ubuntu-latest",
    "timeout-minutes": 15,
    "steps": [
        CHECKOUT,
        {
            "name": "Set up uv",
            "uses": "astral-sh/setup-uv",
            "with": {
                "version": "0.13.7",
                "checksum": "c5221ff41b7892bfc223543883600125f6a47fe845093e0f5bdff4f359196d83",
                "python-version": "3.12",
            },
        },
        {"name": "Install locked dependencies", "run": "uv sync --locked"},
        {
            "name": "Run tests",
            "run": "uv run --locked pytest --cov --cov-report=term --cov-report=xml",
        },
        {
            "name": "Keep the coverage report for the upload job",
            "uses": "actions/upload-artifact",
            "with": {
                "name": "coverage-report",
                "path": "coverage.xml",
                "retention-days": 1,
                "overwrite": True,
            },
        },
    ],
}
COVERAGE_JOB = {
    "name": "coverage upload",
    "needs": "pytest",
    "runs-on": "ubuntu-latest",
    "timeout-minutes": 5,
    "permissions": {"contents": "read"},
    "steps": [
        CHECKOUT,
        {
            "name": "Fetch the coverage report",
            "uses": "actions/download-artifact",
            "with": {"name": "coverage-report", "path": "${{ runner.temp }}/coverage"},
        },
        {
            "name": "Upload to Codecov",
            "id": "codecov",
            "continue-on-error": True,
            "uses": "codecov/codecov-action",
            "with": {
                "token": "${{ secrets.CODECOV_TOKEN }}",
                "fail_ci_if_error": True,
                "files": "${{ runner.temp }}/coverage/coverage.xml",
                "disable_search": True,
                "plugins": "noop",
                "disable_telem": True,
                "version": "v11.3.2",
            },
        },
        {
            "name": "Warn when the upload failed",
            "if": "steps.codecov.outcome == 'failure'",
            "env": {"CC_TOKEN": ""},
            "run": (
                'echo "::warning::Coverage was not uploaded to Codecov. See the upload step log."'
            ),
        },
    ],
}


def test_pytest_job_is_exactly_as_expected_and_blocks_a_merge() -> None:
    assert _without_shas(_ci_job("pytest")) == PYTEST_JOB
    assert "pytest" in _ci_job("ci-green")["needs"]


def test_coverage_job_is_exactly_as_expected() -> None:
    assert _without_shas(_ci_job("coverage")) == COVERAGE_JOB


def test_ci_workflow_has_no_extra_top_level_settings() -> None:
    workflow = _load(WORKFLOWS / "ci.yml")
    # YAML 1.1 reads the `on` key as the boolean True. A workflow `env` would reach every job.
    assert set(workflow) == {"name", True, "permissions", "defaults", "jobs"}
    assert workflow["defaults"] == {"run": {"shell": "bash"}}


CLAUDE_PERMISSIONS = {"contents": "read", "pull-requests": "read", "issues": "read"}
JOB_PERMISSIONS = {
    ("ci.yml", "coverage"): {"contents": "read"},
    ("ci.yml", "ci-green"): {},
    ("claude.yml", "claude"): {**CLAUDE_PERMISSIONS, "id-token": "write", "actions": "read"},
    ("claude-code-review.yml", "claude-review"): {**CLAUDE_PERMISSIONS, "id-token": "write"},
}


def test_job_permissions_are_exactly_as_expected() -> None:
    found = {
        (path.name, name): job["permissions"]
        for path in _workflow_files()
        for name, job in _load(path)["jobs"].items()
        if "permissions" in job
    }
    assert found == JOB_PERMISSIONS


def _secret_uses(node: object, trail: tuple[str, ...] = ()) -> list[tuple[str, str]]:
    """Every (location, value) that names the secrets context or passes secrets on."""
    if isinstance(node, dict):
        return [
            use for key, value in node.items() for use in _secret_uses(value, (*trail, str(key)))
        ]
    if isinstance(node, list):
        return [use for item in node for use in _secret_uses(item, trail)]
    named = re.search(r"\bsecrets\b", str(node), re.IGNORECASE)
    passed_on = bool(trail) and trail[-1] == "secrets"
    return [(".".join(trail), str(node))] if named or passed_on else []


def test_each_secret_is_used_only_where_expected() -> None:
    found = {path.name: uses for path in _workflow_files() if (uses := _secret_uses(_load(path)))}
    claude = "${{ secrets.CLAUDE_CODE_OAUTH_TOKEN }}"
    assert found == {
        "ci.yml": [("jobs.coverage.steps.with.token", "${{ secrets.CODECOV_TOKEN }}")],
        "claude.yml": [("jobs.claude.steps.with.claude_code_oauth_token", claude)],
        "claude-code-review.yml": [
            ("jobs.claude-review.steps.with.claude_code_oauth_token", claude)
        ],
    }


def test_codecov_statuses_cannot_fail_a_pull_request() -> None:
    status = _load(WORKFLOWS.parents[1] / "codecov.yml")["coverage"]["status"]
    assert status["project"]["default"]["informational"] is True
    assert status["patch"]["default"]["informational"] is True


TRIGGER_PAYLOADS = {
    "issue_comment": "comment",
    "pull_request_review_comment": "comment",
    "pull_request_review": "review",
    "issues": "issue",
}


def test_claude_job_requires_a_trusted_author_on_every_trigger() -> None:
    workflow = _load(WORKFLOWS / "claude.yml")
    # YAML 1.1 reads the `on` key as the boolean True.
    assert set(workflow[True]) == set(TRIGGER_PAYLOADS)
    clauses = workflow["jobs"]["claude"]["if"].strip().splitlines()
    assert len(clauses) == len(TRIGGER_PAYLOADS)
    for event, payload in TRIGGER_PAYLOADS.items():
        guarded_start = (
            f"(github.event_name == '{event}' && "
            """contains(fromJSON('["OWNER","MEMBER","COLLABORATOR"]'), """
            f"github.event.{payload}.author_association) && "
        )
        assert sum(clause.startswith(guarded_start) for clause in clauses) == 1, event


def test_claude_review_skips_pull_requests_opened_by_dependabot() -> None:
    job = _load(WORKFLOWS / "claude-code-review.yml")["jobs"]["claude-review"]
    # The PR author, not `github.actor`: a re-run by a human must still skip.
    assert job["if"] == "github.event.pull_request.user.login != 'dependabot[bot]'"


AUDIT_COMMAND = "uv run --locked --only-group ci python scripts/audit_dependencies.py"
# Accepted advisories may follow the command; the risk register test checks each one.
ACCEPTED = re.compile(r"(?: --ignore-vuln (?:GHSA|PYSEC|CVE)-[A-Za-z0-9-]+)*")
AUDIT_JOB = {
    "name": "dependency audit",
    "runs-on": "ubuntu-latest",
    "timeout-minutes": 10,
    "steps": [
        CHECKOUT,
        PYTEST_JOB["steps"][1],
        {"name": "Audit dependency files for known vulnerabilities", "run": AUDIT_COMMAND},
    ],
}


def test_dependency_audit_job_is_exactly_as_expected_and_blocks_a_merge() -> None:
    job = _without_shas(_ci_job("dependency-audit"))
    *setup, audit = job["steps"]
    accepted = audit["run"].removeprefix(AUDIT_COMMAND)
    assert ACCEPTED.fullmatch(accepted)
    expected = {**audit, "run": audit["run"].removesuffix(accepted)}
    assert {**job, "steps": [*setup, expected]} == AUDIT_JOB
    assert "dependency-audit" in _ci_job("ci-green")["needs"]
