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


def _step_using(job: str, action: str) -> dict[str, Any]:
    steps = [s for s in _ci_job(job)["steps"] if s.get("uses", "").startswith(f"{action}@")]
    assert len(steps) == 1, action
    return steps[0]


def test_only_the_coverage_job_can_request_an_oidc_token() -> None:
    jobs = _load(WORKFLOWS / "ci.yml")["jobs"]
    with_token = [
        name for name, job in jobs.items() if "id-token" in (job.get("permissions") or {})
    ]
    assert with_token == ["coverage"]
    assert jobs["coverage"]["permissions"] == {"contents": "read", "id-token": "write"}


def test_coverage_job_runs_no_project_code() -> None:
    run_scripts = [step["run"] for step in _ci_job("coverage")["steps"] if "run" in step]
    assert len(run_scripts) == 1
    assert run_scripts[0].startswith('echo "::warning::')


def test_coverage_upload_is_keyless() -> None:
    step = _step_using("coverage", "codecov/codecov-action")
    assert step["with"]["use_oidc"] is True
    assert "token" not in step["with"]
    assert "secrets." not in json.dumps(_ci_job("coverage"))


def test_pytest_job_still_blocks_a_merge() -> None:
    job = _ci_job("pytest")
    assert "pytest" in _ci_job("ci-green")["needs"]
    assert "if" not in job and "permissions" not in job
    tests = [step for step in job["steps"] if step.get("name") == "Run tests"]
    assert len(tests) == 1
    # One plain command: no `if`, and nothing after it that could swallow a failure.
    assert set(tests[0]) == {"name", "run"}
    assert tests[0]["run"] == "uv run --locked pytest --cov --cov-report=term --cov-report=xml"


def test_coverage_report_is_handed_over_as_a_short_lived_artifact() -> None:
    sent = _step_using("pytest", "actions/upload-artifact")["with"]
    received = _step_using("coverage", "actions/download-artifact")["with"]
    assert sent["path"] == "coverage.xml"
    assert sent["retention-days"] == 1
    assert received["name"] == sent["name"]
    assert _ci_job("coverage")["needs"] == "pytest"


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
