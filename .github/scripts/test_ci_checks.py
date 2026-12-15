"""Tests for the CI job, two Workflow Hardening checks, the dependency audit's gate and setup-uv.

The gate tests read the workflows and the local actions: no `if:` or `continue-on-error`
may skip the audit action's gate step or the steps and jobs that run the action, but for
test.yml's audit job in a release, and no workflow but the release workflow may read
RELEASE_SKIP_AUDIT_GATE. The release must build only after its branch check
(test_check_release_branch.py runs it) and after test.yml, to which it grants every
permission test.yml's jobs ask for and passes PERMITIO_SDK_CI_PROJECT_API_KEY by name.

The CI job, the job-list check and the local actions' shellcheck are bash in a workflow
`run:` block, and so is the dependency-audit action's gate step. These tests read each
block and its `env:` with yq, and run it the way GitHub runs a `shell: bash` step,
against planted job results, workflows, actions and gate exit codes. They need bash, jq, yq
(mikefarah v4) and shellcheck on PATH, as GitHub's ubuntu-24.04 runners have them.
On a Dependabot pull request the `pytest` job runs the offline tests only, and a test that
hangs gets its stack printed before any job that runs the SDK's tests times out. A push to a PR
cancels its older runs, and only the CI job, the cleanup steps, and the Slack notify jobs and
each of their steps call always(). The last tests read every workflow: each Slack post must be
a Slack script that fails its job when Slack rejects it, and no other step may read a Slack
webhook; each Slack notify job must end with the step that posts that the run failed (which
they run with a stand-in for curl); outside-prs.yml, which runs on pull_request_target with a
secret, must run only the steps they list and nothing from the pull request (they run its step
that reads the author's access with a stand-in for gh); and the workflows, the local actions
and dependabot.yml must read no secret but those CONTRIBUTING.md lists under "Organization
secrets".

Run with:
uv run --only-dev pytest -c .github/scripts/pytest.ini .github/scripts/test_ci_checks.py
"""

from __future__ import annotations

import copy
import json
import os
import re
import shutil
import subprocess
import tomllib
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "test.yml"
CI_STEP = ("ci", "Check the needed jobs")
NEEDS_CHECK_STEP = ("workflow-hardening", "Check that CI needs every job")
SHELLCHECK_STEP = ("workflow-hardening", "Shellcheck the local actions")
SHELL_SCRIPTS_STEP = ("audit-scripts-test", "Shellcheck the shell scripts")
UNPINNED_PDP_JOB = "e2e-unpinned-pdp"
COVERAGE_JOB = "coverage-report"
# The jobs CI does not need, sorted, as the job-list check sorts them.
ADVISORY_JOBS = (COVERAGE_JOB, UNPINNED_PDP_JOB)


def tool(name: str) -> str:
    path = shutil.which(name)
    if path is None:
        msg = f"{name} is not on PATH; these tests run the workflow's bash, which needs it"
        raise FileNotFoundError(msg)
    return path


def read_workflow(path: Path) -> dict[str, Any]:
    completed = subprocess.run(  # noqa: S603 - yq reads the workflow file under test
        [tool("yq"), "-o=json", ".", str(path)],
        capture_output=True,
        text=True,
        check=True,
    )
    workflow: dict[str, Any] = json.loads(completed.stdout)
    return workflow


def find_step(workflow: dict[str, Any], job_and_step: tuple[str, str]) -> dict[str, Any]:
    job, name = job_and_step
    steps: list[dict[str, Any]] = [
        step for step in workflow["jobs"][job]["steps"] if step.get("name") == name
    ]
    assert len(steps) == 1, f"expected one step named {name!r} in job {job!r}, found {len(steps)}"
    return steps[0]


def run_step(
    step: dict[str, Any], tmp_path: Path, env: dict[str, str], *, cwd: Path = REPO_ROOT
) -> subprocess.CompletedProcess[str]:
    """Runs a step's `run:` block as `shell: bash` does, with its env and `env` on top."""
    assert step["shell"] == "bash"
    script = tmp_path / "step.sh"
    script.write_text(step["run"], encoding="utf-8")
    step_env = {key: str(value) for key, value in step.get("env", {}).items()}
    return subprocess.run(  # noqa: S603 - bash runs the workflow's own step script
        [tool("bash"), "--noprofile", "--norc", "-eo", "pipefail", str(script)],
        env={"PATH": os.environ["PATH"], **step_env, **env},
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.fixture(scope="module")
def workflow() -> dict[str, Any]:
    return read_workflow(WORKFLOW)


@pytest.fixture(scope="module")
def needed(workflow: dict[str, Any]) -> list[str]:
    needs: list[str] = workflow["jobs"]["ci"]["needs"]
    return needs


# --- the CI job ---------------------------------------------------------------


def results(needed: list[str], overrides: dict[str, str] | None = None) -> dict[str, Any]:
    """`toJSON(needs)` for the given jobs, each a success unless `overrides` gives its result."""
    overrides = overrides or {}
    return {job: {"result": overrides.get(job, "success"), "outputs": {}} for job in needed}


def run_ci(
    workflow: dict[str, Any], tmp_path: Path, needs: dict[str, Any] | str, event: str
) -> subprocess.CompletedProcess[str]:
    raw = needs if isinstance(needs, str) else json.dumps(needs)
    return run_step(find_step(workflow, CI_STEP), tmp_path, {"NEEDS": raw, "EVENT": event})


def test_ci_is_named_ci_and_runs_whatever_happened_to_its_needs(workflow: dict[str, Any]) -> None:
    # The main ruleset requires this one check, by its name (CONTRIBUTING.md, "CI").
    ci = workflow["jobs"]["ci"]
    assert ci["name"] == "CI"
    assert ci["if"] == "always()"


def test_ci_does_not_need_the_advisory_jobs(needed: list[str]) -> None:
    assert not set(ADVISORY_JOBS) & set(needed)


def test_a_failed_audit_comment_post_warns_and_does_not_fail_ci(
    workflow: dict[str, Any], needed: list[str]
) -> None:
    # The audit job is the gate. CI needs the comment job too, so a post that GitHub's
    # API fails must leave a warning rather than fail the job.
    assert {"audit", "comment"} <= set(needed)
    steps: list[dict[str, Any]] = workflow["jobs"]["comment"]["steps"]
    (post,) = [s for s in steps if str(s.get("uses", "")).startswith("actions/github-script@")]
    assert post.get("continue-on-error") is True
    warnings = [s for s in steps if s.get("if") == f"steps.{post.get('id')}.outcome == 'failure'"]
    assert len(warnings) == 1, "expected one step that warns when the post fails"
    assert "::warning " in warnings[0]["run"]


@pytest.mark.parametrize("event", ["pull_request", "push"])
def test_ci_passes_when_every_needed_job_succeeded(
    workflow: dict[str, Any], needed: list[str], tmp_path: Path, event: str
) -> None:
    completed = run_ci(workflow, tmp_path, results(needed), event)
    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert "::error" not in completed.stdout


@pytest.mark.parametrize("event", ["pull_request", "push"])
@pytest.mark.parametrize("result", ["failure", "cancelled", "skipped"])
def test_ci_fails_when_a_needed_job_did_not_succeed(
    workflow: dict[str, Any], needed: list[str], tmp_path: Path, result: str, event: str
) -> None:
    completed = run_ci(workflow, tmp_path, results(needed, {"pytest": result}), event)
    assert completed.returncode == 1
    assert f"::error title=CI::Jobs that did not succeed: pytest {result}" in completed.stdout


def test_ci_names_every_job_that_did_not_succeed(
    workflow: dict[str, Any], needed: list[str], tmp_path: Path
) -> None:
    needs = results(needed, {"audit": "failure", "comment": "skipped"})
    completed = run_ci(workflow, tmp_path, needs, "pull_request")
    assert completed.returncode == 1
    assert "Jobs that did not succeed: audit failure, comment skipped" in completed.stdout


def test_ci_lets_dependency_review_be_skipped_on_a_push(
    workflow: dict[str, Any], needed: list[str], tmp_path: Path
) -> None:
    completed = run_ci(
        workflow, tmp_path, results(needed, {"dependency-review": "skipped"}), "push"
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr


@pytest.mark.parametrize("event", ["pull_request", "workflow_dispatch", "schedule"])
def test_ci_fails_when_dependency_review_is_skipped_on_any_other_event(
    workflow: dict[str, Any], needed: list[str], tmp_path: Path, event: str
) -> None:
    completed = run_ci(workflow, tmp_path, results(needed, {"dependency-review": "skipped"}), event)
    assert completed.returncode == 1
    assert "Jobs that did not succeed: dependency-review skipped" in completed.stdout


@pytest.mark.parametrize("result", ["failure", "cancelled"])
def test_ci_fails_when_dependency_review_does_not_succeed_on_a_push(
    workflow: dict[str, Any], needed: list[str], tmp_path: Path, result: str
) -> None:
    completed = run_ci(workflow, tmp_path, results(needed, {"dependency-review": result}), "push")
    assert completed.returncode == 1
    assert f"Jobs that did not succeed: dependency-review {result}" in completed.stdout


def test_ci_fails_when_another_job_is_skipped_on_a_push(
    workflow: dict[str, Any], needed: list[str], tmp_path: Path
) -> None:
    needs = results(needed, {"dependency-review": "skipped", "comment": "skipped"})
    completed = run_ci(workflow, tmp_path, needs, "push")
    assert completed.returncode == 1
    assert "Jobs that did not succeed: comment skipped" in completed.stdout


# The jobs a release skips: it has its own audit gate, no pull request to comment on or
# review, and docs-deploy.yml builds the docs.
RELEASE_SKIPS = {"audit", "comment", "dependency-review", "docs"}


def test_ci_lets_a_release_skip_what_it_replaces(
    workflow: dict[str, Any], needed: list[str], tmp_path: Path
) -> None:
    needs = results(needed, dict.fromkeys(RELEASE_SKIPS, "skipped"))
    completed = run_ci(workflow, tmp_path, needs, "release")
    assert completed.returncode == 0, completed.stdout + completed.stderr


@pytest.mark.parametrize("job", sorted(RELEASE_SKIPS))
@pytest.mark.parametrize("event", ["pull_request", "workflow_dispatch"])
def test_ci_fails_when_a_job_a_release_skips_is_skipped_on_another_event(
    workflow: dict[str, Any], needed: list[str], tmp_path: Path, job: str, event: str
) -> None:
    completed = run_ci(workflow, tmp_path, results(needed, {job: "skipped"}), event)
    assert completed.returncode == 1
    assert f"Jobs that did not succeed: {job} skipped" in completed.stdout


@pytest.mark.parametrize("job", ["pytest", "gitleaks", "api-coverage", "workflow-hardening"])
def test_ci_fails_when_another_job_is_skipped_in_a_release(
    workflow: dict[str, Any], needed: list[str], tmp_path: Path, job: str
) -> None:
    needs = results(needed, {**dict.fromkeys(RELEASE_SKIPS, "skipped"), job: "skipped"})
    completed = run_ci(workflow, tmp_path, needs, "release")
    assert completed.returncode == 1
    assert f"Jobs that did not succeed: {job} skipped" in completed.stdout


@pytest.mark.parametrize("job", sorted(RELEASE_SKIPS))
def test_ci_fails_when_a_job_a_release_skips_fails_in_one(
    workflow: dict[str, Any], needed: list[str], tmp_path: Path, job: str
) -> None:
    completed = run_ci(workflow, tmp_path, results(needed, {job: "failure"}), "release")
    assert completed.returncode == 1
    assert f"Jobs that did not succeed: {job} failure" in completed.stdout


def test_ci_exits_2_when_a_job_result_is_missing(
    workflow: dict[str, Any], needed: list[str], tmp_path: Path
) -> None:
    completed = run_ci(workflow, tmp_path, results(needed[1:]), "pull_request")
    assert completed.returncode == 2
    assert f"{len(needed) - 1} job results, expected {len(needed)}" in completed.stdout


def test_ci_exits_2_on_an_extra_job_result(
    workflow: dict[str, Any], needed: list[str], tmp_path: Path
) -> None:
    completed = run_ci(workflow, tmp_path, results([*needed, "extra"]), "pull_request")
    assert completed.returncode == 2
    assert f"{len(needed) + 1} job results, expected {len(needed)}" in completed.stdout


@pytest.mark.parametrize("raw", ["not json", "[1]"])
def test_ci_exits_2_when_the_results_cannot_be_read(
    workflow: dict[str, Any], tmp_path: Path, raw: str
) -> None:
    completed = run_ci(workflow, tmp_path, raw, "pull_request")
    assert completed.returncode == 2
    assert "Could not read the job results" in completed.stdout


@pytest.mark.parametrize("raw", ["", "{}", "[]"])
def test_ci_exits_2_when_no_job_result_arrives(
    workflow: dict[str, Any], needed: list[str], tmp_path: Path, raw: str
) -> None:
    completed = run_ci(workflow, tmp_path, raw, "pull_request")
    assert completed.returncode == 2
    assert f"0 job results, expected {len(needed)}" in completed.stdout


# --- the job-list check in Workflow Hardening ---------------------------------


def set_expected_jobs(planted: dict[str, Any], value: object) -> None:
    find_step(planted, CI_STEP)["env"]["EXPECTED_JOBS"] = value


def run_needs_check(
    workflow: dict[str, Any],
    tmp_path: Path,
    planted: dict[str, Any] | None,
    advisory: str | None = None,
) -> subprocess.CompletedProcess[str]:
    """Runs the check against `planted` (JSON is YAML), or a missing file when it is None."""
    path = tmp_path / "planted.yml"
    if planted is not None:
        path.write_text(json.dumps(planted), encoding="utf-8")
    env = {"WORKFLOW": str(path)}
    if advisory is not None:
        env["ADVISORY_JOBS"] = advisory
    return run_step(find_step(workflow, NEEDS_CHECK_STEP), tmp_path, env)


def test_needs_check_passes_on_the_committed_workflow(
    workflow: dict[str, Any], needed: list[str], tmp_path: Path
) -> None:
    completed = run_step(find_step(workflow, NEEDS_CHECK_STEP), tmp_path, {})
    assert completed.returncode == 0, completed.stdout + completed.stderr
    advisory = ", ".join(ADVISORY_JOBS)
    assert f"({advisory}): {', '.join(sorted(needed))}." in completed.stdout


def test_expected_jobs_is_the_number_of_needed_jobs(
    workflow: dict[str, Any], needed: list[str]
) -> None:
    assert int(find_step(workflow, CI_STEP)["env"]["EXPECTED_JOBS"]) == len(needed)


def test_the_advisory_list_holds_the_e2e_and_coverage_report_jobs_only(
    workflow: dict[str, Any],
) -> None:
    advisory = find_step(workflow, NEEDS_CHECK_STEP)["env"]["ADVISORY_JOBS"]
    assert advisory == " ".join(ADVISORY_JOBS)


def test_needs_check_fails_when_ci_does_not_need_a_job(
    workflow: dict[str, Any], tmp_path: Path
) -> None:
    planted = copy.deepcopy(workflow)
    planted["jobs"]["ci"]["needs"].remove("compatibility")
    set_expected_jobs(planted, len(planted["jobs"]["ci"]["needs"]))
    completed = run_needs_check(workflow, tmp_path, planted)
    assert completed.returncode == 1
    assert "CI's needs must list every job" in completed.stdout
    assert "< compatibility" in completed.stdout
    assert "EXPECTED_JOBS in the CI job" not in completed.stdout


def test_needs_check_fails_on_a_new_job_ci_does_not_need(
    workflow: dict[str, Any], tmp_path: Path
) -> None:
    planted = copy.deepcopy(workflow)
    planted["jobs"]["new-job"] = {"runs-on": "ubuntu-24.04", "steps": [{"run": "true"}]}
    completed = run_needs_check(workflow, tmp_path, planted)
    assert completed.returncode == 1
    assert "< new-job" in completed.stdout


def test_needs_check_fails_when_ci_needs_a_job_that_does_not_exist(
    workflow: dict[str, Any], tmp_path: Path
) -> None:
    planted = copy.deepcopy(workflow)
    planted["jobs"]["ci"]["needs"].append("no-such-job")
    set_expected_jobs(planted, len(planted["jobs"]["ci"]["needs"]))
    completed = run_needs_check(workflow, tmp_path, planted)
    assert completed.returncode == 1
    assert "> no-such-job" in completed.stdout
    assert "EXPECTED_JOBS in the CI job" not in completed.stdout


def test_needs_check_fails_when_ci_needs_a_job_twice(
    workflow: dict[str, Any], tmp_path: Path
) -> None:
    planted = copy.deepcopy(workflow)
    planted["jobs"]["ci"]["needs"].append("pytest")
    set_expected_jobs(planted, len(planted["jobs"]["ci"]["needs"]))
    completed = run_needs_check(workflow, tmp_path, planted)
    assert completed.returncode == 1
    assert "> pytest" in completed.stdout


def test_needs_check_fails_when_an_advisory_job_is_not_a_job(
    workflow: dict[str, Any], tmp_path: Path
) -> None:
    planted = copy.deepcopy(workflow)
    del planted["jobs"][UNPINNED_PDP_JOB]
    completed = run_needs_check(workflow, tmp_path, planted)
    assert completed.returncode == 1
    assert f"ADVISORY_JOBS lists {UNPINNED_PDP_JOB}, which is not a job" in completed.stdout
    assert "CI's needs must list" not in completed.stdout


def test_needs_check_fails_on_a_stale_advisory_entry(
    workflow: dict[str, Any], tmp_path: Path
) -> None:
    advisory = f"{' '.join(ADVISORY_JOBS)} gone-job"
    completed = run_needs_check(workflow, tmp_path, copy.deepcopy(workflow), advisory)
    assert completed.returncode == 1
    assert "ADVISORY_JOBS lists gone-job, which is not a job" in completed.stdout
    assert "CI's needs must list" not in completed.stdout


def test_needs_check_fails_on_an_advisory_entry_listed_twice(
    workflow: dict[str, Any], tmp_path: Path
) -> None:
    advisory = f"{' '.join(ADVISORY_JOBS)} {UNPINNED_PDP_JOB}"
    completed = run_needs_check(workflow, tmp_path, copy.deepcopy(workflow), advisory)
    assert completed.returncode == 1
    assert f"ADVISORY_JOBS lists {UNPINNED_PDP_JOB} twice" in completed.stdout
    assert "CI's needs must list" not in completed.stdout


def test_needs_check_fails_when_ci_needs_an_advisory_job(
    workflow: dict[str, Any], tmp_path: Path
) -> None:
    planted = copy.deepcopy(workflow)
    planted["jobs"]["ci"]["needs"].append(UNPINNED_PDP_JOB)
    set_expected_jobs(planted, len(planted["jobs"]["ci"]["needs"]))
    completed = run_needs_check(workflow, tmp_path, planted)
    assert completed.returncode == 1
    assert f"CI needs {UNPINNED_PDP_JOB}, which ADVISORY_JOBS" in completed.stdout


def test_needs_check_fails_when_a_job_is_neither_needed_nor_advisory(
    workflow: dict[str, Any], tmp_path: Path
) -> None:
    completed = run_needs_check(workflow, tmp_path, copy.deepcopy(workflow), "")
    assert completed.returncode == 1
    for job in ADVISORY_JOBS:
        assert f"< {job}" in completed.stdout


@pytest.mark.parametrize("delta", [-1, 1])
def test_needs_check_fails_on_a_wrong_expected_jobs(
    workflow: dict[str, Any], needed: list[str], tmp_path: Path, delta: int
) -> None:
    planted = copy.deepcopy(workflow)
    set_expected_jobs(planted, len(needed) + delta)
    completed = run_needs_check(workflow, tmp_path, planted)
    assert completed.returncode == 1
    assert (
        f"EXPECTED_JOBS in the CI job is {len(needed) + delta}, but CI needs {len(needed)} jobs"
    ) in completed.stdout
    assert "CI's needs must list" not in completed.stdout


def test_needs_check_fails_when_ci_has_no_expected_jobs(
    workflow: dict[str, Any], needed: list[str], tmp_path: Path
) -> None:
    planted = copy.deepcopy(workflow)
    find_step(planted, CI_STEP)["name"] = "Renamed"
    completed = run_needs_check(workflow, tmp_path, planted)
    assert completed.returncode == 1
    assert f"EXPECTED_JOBS in the CI job is not set, but CI needs {len(needed)}" in (
        completed.stdout
    )


@pytest.mark.parametrize("value", [True, "true", "${{ matrix.experimental }}"])
def test_needs_check_fails_when_a_needed_job_sets_continue_on_error(
    workflow: dict[str, Any], tmp_path: Path, value: object
) -> None:
    # A failed job that sets continue-on-error reports success to the jobs that need it.
    planted = copy.deepcopy(workflow)
    planted["jobs"]["audit-scripts-test"]["continue-on-error"] = value
    completed = run_needs_check(workflow, tmp_path, planted)
    assert completed.returncode == 1
    assert "continue-on-error is set on audit-scripts-test, which CI needs" in completed.stdout
    assert "CI's needs must list" not in completed.stdout


def test_needs_check_names_every_needed_job_that_sets_continue_on_error(
    workflow: dict[str, Any], tmp_path: Path
) -> None:
    planted = copy.deepcopy(workflow)
    planted["jobs"]["workflow-hardening"]["continue-on-error"] = True
    planted["jobs"]["pytest"]["continue-on-error"] = True
    completed = run_needs_check(workflow, tmp_path, planted)
    assert completed.returncode == 1
    assert "continue-on-error is set on pytest, workflow-hardening, which CI" in completed.stdout


@pytest.mark.parametrize(("job", "value"), [("pytest", False), (UNPINNED_PDP_JOB, True)])
def test_needs_check_passes_on_a_continue_on_error_that_cannot_hide_a_failure(
    workflow: dict[str, Any], tmp_path: Path, job: str, value: object
) -> None:
    planted = copy.deepcopy(workflow)
    planted["jobs"][job]["continue-on-error"] = value
    completed = run_needs_check(workflow, tmp_path, planted)
    assert completed.returncode == 0, completed.stdout + completed.stderr


@pytest.mark.parametrize(
    "planted",
    [
        None,
        {},
        {"on": "push"},
        {"jobs": {"ci": {"runs-on": "ubuntu-24.04", "steps": [{"run": "true"}]}}},
    ],
    ids=["missing file", "empty", "no jobs", "only ci"],
)
def test_needs_check_exits_2_when_no_job_is_read(
    workflow: dict[str, Any], tmp_path: Path, planted: dict[str, Any] | None
) -> None:
    completed = run_needs_check(workflow, tmp_path, planted)
    assert completed.returncode == 2
    assert "No jobs read from" in completed.stdout


# --- the dependency audit's gate ----------------------------------------------

AUDIT_ACTION = "./.github/actions/dependency-audit"
AUDIT_ACTION_FILE = REPO_ROOT / AUDIT_ACTION / "action.yml"
AUDIT_GATE_STEP = "Gate on HIGH/CRITICAL"
# CI reads job results, and a job whose gate step is skipped or allowed to fail succeeds.
UNGATING_KEYS = {"if", "continue-on-error"}
# Lets a maintainer release past the release workflow's own gate when it equals the
# release's tag. No other event has a tag, and GitHub's expressions treat an unset
# variable and a missing tag as equal, so outside that workflow the same condition
# would skip the gate on every run while the variable is unset.
RELEASE_SKIP_VARIABLE = "RELEASE_SKIP_AUDIT_GATE"


def workflow_files() -> list[Path]:
    workflows = REPO_ROOT / ".github" / "workflows"
    return sorted([*workflows.glob("*.yml"), *workflows.glob("*.yaml")])


def action_files() -> list[Path]:
    actions = REPO_ROOT / ".github" / "actions"
    return sorted([*actions.glob("*/action.yml"), *actions.glob("*/action.yaml")])


def test_the_audit_gate_step_has_no_condition() -> None:
    steps = read_workflow(AUDIT_ACTION_FILE)["runs"]["steps"]
    gates = [step for step in steps if step.get("name") == AUDIT_GATE_STEP]
    assert len(gates) == 1, f"expected one {AUDIT_GATE_STEP!r} step in the action"
    assert not UNGATING_KEYS & gates[0].keys(), f"{AUDIT_GATE_STEP!r} must always run"


def test_every_audit_runs_the_action_with_no_condition() -> None:
    callers: list[tuple[str, str]] = []
    for path in workflow_files():
        for job_id, job in read_workflow(path)["jobs"].items():
            for step in job.get("steps", []):
                if ".github/actions/dependency-audit" not in str(step.get("uses", "")):
                    continue
                where = f"{path.name}: {job_id}"
                callers.append((path.name, job_id))
                assert step["uses"] == AUDIT_ACTION, f"{where} runs {step['uses']}"
                assert not UNGATING_KEYS & step.keys(), f"{where}: the audit step must always run"
                # A release runs test.yml and skips its audit there, as the release's own
                # Security Gate audits it; CI lets the audit skip in a release only.
                job_keys = dict(job)
                if (path.name, job_id) == ("test.yml", "audit"):
                    assert job_keys.pop("if") == "github.event_name != 'release'", where
                assert not UNGATING_KEYS & job_keys.keys(), (
                    f"{where}: the audit job must always run"
                )
    # The pull request and push audit, and the weekly one.
    assert sorted(callers) == [("security.yml", "audit"), ("test.yml", "audit")]


def test_only_the_release_workflow_reads_the_release_skip_variable() -> None:
    # Parsed, so a comment that names the variable does not count. GitHub reads
    # context property names in any case.
    readers = [
        path.relative_to(REPO_ROOT).as_posix()
        for path in [*workflow_files(), *action_files()]
        if RELEASE_SKIP_VARIABLE in json.dumps(read_workflow(path)).upper()
    ]
    assert readers == [".github/workflows/python-sdk-publish.yml"]


def run_audit_gate_step(tmp_path: Path, gate_exit: int) -> subprocess.CompletedProcess[str]:
    """Runs the step with a `python` on PATH that exits as `format_audit.py --gate` would."""
    steps = [
        step
        for step in read_workflow(AUDIT_ACTION_FILE)["runs"]["steps"]
        if step.get("name") == AUDIT_GATE_STEP
    ]
    assert len(steps) == 1, f"expected one step named {AUDIT_GATE_STEP!r} in {AUDIT_ACTION_FILE}"
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    python = bin_dir / "python"
    python.write_text(f"#!/bin/sh\nexit {gate_exit}\n", encoding="utf-8")
    python.chmod(0o755)
    return run_step(steps[0], tmp_path, {"PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}"})


def test_audit_gate_step_passes_when_the_gate_passes(tmp_path: Path) -> None:
    completed = run_audit_gate_step(tmp_path, 0)
    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert "::error" not in completed.stdout


@pytest.mark.parametrize(
    ("gate_exit", "message"),
    [
        (
            1,
            (
                "::error title=Dependency audit failed::A fixable HIGH/CRITICAL advisory, a "
                "scanner report that could not be read, or an expired or stale entry in "
                ".github/scripts/audit_exceptions.json."
            ),
        ),
        (
            2,
            (
                "::error title=Dependency audit failed::.github/scripts/audit_exceptions.json "
                "cannot be used, so it accepted no advisory."
            ),
        ),
        (3, "::error title=Dependency audit failed::The gate exited 3 without a result."),
    ],
    ids=["exit 1", "exit 2", "exit 3"],
)
def test_audit_gate_step_names_why_the_gate_failed(
    tmp_path: Path, gate_exit: int, message: str
) -> None:
    completed = run_audit_gate_step(tmp_path, gate_exit)
    assert completed.returncode == gate_exit
    errors = [line for line in completed.stdout.splitlines() if line.startswith("::error")]
    assert len(errors) == 1, completed.stdout
    assert errors[0].startswith(message)


# --- the uv that setup-uv installs --------------------------------------------

SETUP_UV = "astral-sh/setup-uv@"


def setup_uv_steps() -> list[tuple[str, dict[str, Any]]]:
    steps: list[tuple[str, dict[str, Any]]] = []
    for path in workflow_files():
        for job_id, job in read_workflow(path)["jobs"].items():
            steps.extend(
                (f"{path.name}: {job_id}: {step.get('name')}", step)
                for step in job.get("steps", [])
            )
    for path in action_files():
        steps.extend(
            (f"{path.parent.name}: {step.get('name')}", step)
            for step in read_workflow(path)["runs"].get("steps", [])
        )
    return [
        (where, step) for where, step in steps if str(step.get("uses", "")).startswith(SETUP_UV)
    ]


def test_every_setup_uv_step_requires_a_bundled_checksum() -> None:
    # Without require-checksums, setup-uv checks a uv newer than the checksums bundled in its
    # pinned release only against a checksum it downloads at run time.
    steps = setup_uv_steps()
    assert steps, "found no setup-uv step"
    unchecked = [
        where for where, step in steps if step.get("with", {}).get("require-checksums") is not True
    ]
    assert unchecked == []


# --- the local actions' shellcheck in Workflow Hardening ----------------------


def bash_step(name: str, script: str) -> dict[str, str]:
    return {"name": name, "shell": "bash", "run": script}


def run_shellcheck_step(
    workflow: dict[str, Any], tmp_path: Path, actions: dict[str, list[dict[str, str]]]
) -> subprocess.CompletedProcess[str]:
    """Runs the step against planted actions, each a list of composite steps (JSON is YAML)."""
    actions_dir = tmp_path / "actions"
    actions_dir.mkdir()
    for name, steps in actions.items():
        (actions_dir / name).mkdir()
        action = {"name": name, "runs": {"using": "composite", "steps": steps}}
        (actions_dir / name / "action.yml").write_text(json.dumps(action), encoding="utf-8")
    tool("shellcheck")
    return run_step(
        find_step(workflow, SHELLCHECK_STEP), tmp_path, {"ACTIONS_DIR": str(actions_dir)}
    )


def test_shellcheck_step_passes_on_the_committed_actions(
    workflow: dict[str, Any], tmp_path: Path
) -> None:
    tool("shellcheck")
    completed = run_step(find_step(workflow, SHELLCHECK_STEP), tmp_path, {})
    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert "Shellcheck found nothing" in completed.stdout


def test_shellcheck_step_fails_on_a_finding_and_names_its_step(
    workflow: dict[str, Any], tmp_path: Path
) -> None:
    actions = {
        "clean": [bash_step("Clean", 'echo "clean"')],
        "mixed": [
            {"name": "Checkout", "uses": "actions/checkout@v7"},
            bash_step("Quoted", 'echo "$HOME"'),
            bash_step("Unquoted", "echo $HOME"),
        ],
    }
    completed = run_shellcheck_step(workflow, tmp_path, actions)
    assert completed.returncode == 1
    assert "SC2086" in completed.stdout
    assert 'Step "Unquoted" has the shellcheck findings above' in completed.stdout
    assert 'Step "Quoted"' not in completed.stdout
    assert 'Step "Clean"' not in completed.stdout


def test_shellcheck_step_reads_expressions_as_placeholders(
    workflow: dict[str, Any], tmp_path: Path
) -> None:
    actions = {"expressions": [bash_step("Expression", 'echo "${{ inputs.python-version }}"')]}
    completed = run_shellcheck_step(workflow, tmp_path, actions)
    assert completed.returncode == 0, completed.stdout + completed.stderr


def test_shellcheck_step_leaves_off_the_checks_actionlint_turns_off(
    workflow: dict[str, Any], tmp_path: Path
) -> None:
    actions = {"env": [bash_step("Variable from env", 'echo "$set_by_env"')]}
    completed = run_shellcheck_step(workflow, tmp_path, actions)
    assert completed.returncode == 0, completed.stdout + completed.stderr


@pytest.mark.parametrize(
    ("actions", "error"),
    [
        ({}, "Could not read"),
        ({"uses-only": [{"name": "Checkout", "uses": "actions/checkout@v7"}]}, "No bash step read"),
    ],
    ids=["no action", "no bash step"],
)
def test_shellcheck_step_exits_2_when_no_bash_step_is_read(
    workflow: dict[str, Any],
    tmp_path: Path,
    actions: dict[str, list[dict[str, str]]],
    error: str,
) -> None:
    completed = run_shellcheck_step(workflow, tmp_path, actions)
    assert completed.returncode == 2
    assert f"title=Shellcheck::{error}" in completed.stdout


# --- the shell scripts' shellcheck ------------------------------------------------

# Writes its arguments, one per line, to SHELLCHECK_ARGS.
RECORDING_SHELLCHECK = """\
#!/bin/sh
printf '%s\\n' "$@" > "$SHELLCHECK_ARGS"
"""


def test_the_shell_scripts_step_passes_on_the_committed_scripts(
    workflow: dict[str, Any], tmp_path: Path
) -> None:
    tool("shellcheck")
    completed = run_step(find_step(workflow, SHELL_SCRIPTS_STEP), tmp_path, {})
    assert completed.returncode == 0, completed.stdout + completed.stderr


def test_the_shell_scripts_step_checks_every_tracked_script(
    workflow: dict[str, Any], tmp_path: Path
) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    shellcheck = bin_dir / "shellcheck"
    shellcheck.write_text(RECORDING_SHELLCHECK, encoding="utf-8")
    shellcheck.chmod(0o755)
    args = tmp_path / "args"
    tracked = subprocess.run(  # noqa: S603 - git lists the scripts the step must check
        [tool("git"), "ls-files", "--", "*.sh"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()

    completed = run_step(
        find_step(workflow, SHELL_SCRIPTS_STEP),
        tmp_path,
        {"PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "SHELLCHECK_ARGS": str(args)},
    )

    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert ".github/scripts/trufflehog-verified.sh" in tracked
    assert args.read_text(encoding="utf-8").split() == tracked


def test_the_shell_scripts_step_fails_when_no_script_is_tracked(
    workflow: dict[str, Any], tmp_path: Path
) -> None:
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    git = tool("git")
    subprocess.run([git, "init", "-q", str(checkout)], check=True)  # noqa: S603 - a planted repo

    completed = run_step(find_step(workflow, SHELL_SCRIPTS_STEP), tmp_path, {}, cwd=checkout)

    assert completed.returncode == 1
    assert completed.stdout.startswith("::error title=Shellcheck::git ls-files lists no *.sh")


# --- cancelled runs stop, in every workflow and local action ------------------

# The standard concurrency block: a push to a PR cancels the PR's older runs, and
# every other run (main, a release) has a group of its own and is never cancelled.
CONCURRENCY = {
    "group": (
        "${{ github.workflow }}-${{ github.event_name == 'pull_request' "
        "&& github.ref || github.sha }}"
    ),
    "cancel-in-progress": "${{ github.event_name == 'pull_request' }}",
}
ALWAYS = re.compile(r"(?<![\w.])always\s*\(\s*\)")
# On a cancel GitHub evaluates `if:` again and always() is true, so these keep running.
# CI must, so that a cancelled run fails it rather than skipping it, and so must the
# steps that release a scratch environment or a container. So must the jobs that post a
# run's outcome to Slack, so that a cancelled scheduled check or release is not silent.
RUN_AFTER_A_CANCEL = {
    "api-coverage.yml: jobs.notify",
    "outside-prs.yml: jobs.notify",
    "python-sdk-publish.yml: jobs.notify",
    "schema-drift.yml: jobs.notify",
    "scratch-env-sweep.yml: jobs.notify",
    "security.yml: jobs.notify",
    "test.yml: jobs.ci",
    "test.yml: jobs.pytest: Stop the PDP",
    "test.yml: jobs.pytest: Delete env ${{ env.ENV_KEY }}",
    "test.yml: jobs.pytest: Delete the environment-copy test's environments",
    "test.yml: jobs.e2e-unpinned-pdp: Stop the PDP",
    "test.yml: jobs.e2e-unpinned-pdp: Delete the scratch environment",
}


def always_conditions(path: Path) -> set[str]:
    """The jobs and steps of a workflow or local action whose `if:` calls always()."""
    document = read_workflow(path)
    found: set[str] = set()
    steps: list[tuple[str, dict[str, Any]]] = [
        (f"{path.name}: runs", step) for step in document.get("runs", {}).get("steps", [])
    ]
    for job_id, job in document.get("jobs", {}).items():
        if ALWAYS.search(str(job.get("if", ""))):
            found.add(f"{path.name}: jobs.{job_id}")
        steps.extend((f"{path.name}: jobs.{job_id}", step) for step in job.get("steps", []))
    for where, step in steps:
        if ALWAYS.search(str(step.get("if", ""))):
            found.add(f"{where}: {step.get('name', step.get('uses'))}")
    return found


def test_only_ci_and_cleanup_steps_run_after_a_cancel() -> None:
    found: set[str] = set()
    for path in [*workflow_files(), *action_files()]:
        found |= always_conditions(path)
    # Every step of a Slack notify job calls always(); the tests of those jobs check them.
    notify_steps = tuple(f"{name}: jobs.notify: " for name in slack_notify_jobs())
    assert {entry for entry in found if not entry.startswith(notify_steps)} == RUN_AFTER_A_CANCEL


@pytest.mark.parametrize(
    "condition", ["always()", "${{ always() && x }}", "!cancelled() || always ( )"]
)
def test_always_conditions_finds_always_in_any_form(tmp_path: Path, condition: str) -> None:
    planted = {"jobs": {"job": {"if": condition, "steps": [{"name": "s", "if": condition}]}}}
    path = tmp_path / "planted.yml"
    path.write_text(json.dumps(planted), encoding="utf-8")
    assert always_conditions(path) == {"planted.yml: jobs.job", "planted.yml: jobs.job: s"}


@pytest.mark.parametrize("condition", ["${{ !cancelled() }}", "success() && steps.always.outcome"])
def test_always_conditions_ignores_other_conditions(tmp_path: Path, condition: str) -> None:
    planted = {"runs": {"steps": [{"name": "s", "if": condition}]}}
    path = tmp_path / "action.yml"
    path.write_text(json.dumps(planted), encoding="utf-8")
    assert always_conditions(path) == set()


def test_a_push_to_a_pr_cancels_its_older_test_runs(workflow: dict[str, Any]) -> None:
    assert workflow["concurrency"] == CONCURRENCY


def test_every_pull_request_workflow_cancels_superseded_pr_runs() -> None:
    checked = []
    for path in workflow_files():
        document = read_workflow(path)
        if "pull_request" not in document["on"]:
            continue
        checked.append(path.name)
        assert document["concurrency"]["cancel-in-progress"] == CONCURRENCY["cancel-in-progress"]
        assert "github.ref" in document["concurrency"]["group"], path.name
    assert "test.yml" in checked


def test_test_runs_on_pushes_to_main_only(workflow: dict[str, Any]) -> None:
    # A PR's commits run as a pull_request event; a push trigger on its branch would run
    # them a second time.
    assert workflow["on"]["push"] == {"branches": ["main"]}


# --- zizmor's version -----------------------------------------------------------


def test_workflow_hardening_runs_a_pinned_zizmor(workflow: dict[str, Any]) -> None:
    # zizmor-action's `version` defaults to `latest`, the newest zizmor release.
    steps = workflow["jobs"]["workflow-hardening"]["steps"]
    (zizmor,) = [s for s in steps if str(s.get("uses", "")).startswith("zizmorcore/zizmor-action@")]
    assert re.fullmatch(r"\d+\.\d+\.\d+", str(zizmor["with"]["version"]))
    assert zizmor["with"]["persona"] == "regular"
    assert zizmor["with"].get("online-audits", True) in (True, "true")


# --- Dependabot pull requests ---------------------------------------------------

# A run GitHub starts for Dependabot gets Dependabot's secrets, so PROJECT_API_KEY
# (PERMITIO_SDK_CI_PROJECT_API_KEY) is empty there. github.actor alone is whoever acted
# last, so the pull request's author must be Dependabot too.
DEPENDABOT_PR = (
    "github.actor == 'dependabot[bot]' && github.event.pull_request.user.login == 'dependabot[bot]'"
)
WITH_E2E = "env.RUN_E2E == 'true'"
NOT_CANCELLED = "${{ !cancelled() }}"
OFFLINE_STEP = "Offline tests (Dependabot pull request)"
# What a step needs a key, the PDP container or the e2e run for.
E2E_PART = re.compile(r"PROJECT_API_KEY|ENV_API_KEY|permit-pdp|localhost:7766|api-coverage|pdp-log")


def test_the_e2e_parts_skip_on_a_dependabot_pull_request_only(workflow: dict[str, Any]) -> None:
    assert workflow["jobs"]["pytest"]["env"] == {"RUN_E2E": f"${{{{ !({DEPENDABOT_PR}) }}}}"}
    assert workflow["jobs"][UNPINNED_PDP_JOB]["if"] == (
        f"${{{{ github.event_name != 'release' && !({DEPENDABOT_PR}) }}}}"
    )


def test_each_pytest_step_that_needs_a_key_or_the_pdp_runs_only_with_the_e2e_tests(
    workflow: dict[str, Any],
) -> None:
    gated: list[str] = []
    for step in workflow["jobs"]["pytest"]["steps"]:
        condition = str(step.get("if", ""))
        if step.get("name") == OFFLINE_STEP:
            assert condition == "env.RUN_E2E != 'true'"
        elif not E2E_PART.search(json.dumps(step)):
            # Runs on every pull request, the skipped-test check included; the coverage
            # data upload runs after a failed step too.
            assert condition in {"", NOT_CANCELLED}, step["name"]
        elif ALWAYS.search(condition):
            # Cleanup: it finds nothing to remove when nothing was made.
            assert "RUN_E2E" not in condition, step["name"]
        else:
            assert WITH_E2E in condition, step["name"]
            gated.append(step["name"])
    assert len(gated) == 10, gated


def sdk_suite_jobs(workflow: dict[str, Any]) -> dict[str, int]:
    """Each job with a step that runs pytest with pyproject.toml's config, and its timeout.

    The skills' and the CI scripts' tests name their own pytest.ini.
    """
    timeouts: dict[str, int] = {}
    for name, job in workflow["jobs"].items():
        runs = [str(step.get("run", "")) for step in job.get("steps", [])]
        if any("pytest" in run and "pytest.ini" not in run for run in runs):
            timeouts[name] = job["timeout-minutes"]
    return timeouts


def test_a_test_that_hangs_is_named_before_its_job_times_out(workflow: dict[str, Any]) -> None:
    """Once a test has run for faulthandler_timeout, pytest prints every thread's stack.

    That has to come before the job's timeout cancels the run, which names no test.
    """
    with (REPO_ROOT / "pyproject.toml").open("rb") as file:
        settings: dict[str, Any] = tomllib.load(file)["tool"]["pytest"]
    timeout = settings.get("faulthandler_timeout")
    jobs = sdk_suite_jobs(workflow)

    assert set(jobs) == {"pytest", UNPINNED_PDP_JOB, "api-coverage", "compatibility"}
    assert isinstance(timeout, int | float), "set faulthandler_timeout in [tool.pytest]"
    for job, minutes in jobs.items():
        assert 0 < timeout < minutes * 60, job


def test_a_dependabot_pull_request_runs_the_offline_tests_and_says_why(
    workflow: dict[str, Any], tmp_path: Path
) -> None:
    step = find_step(workflow, ("pytest", OFFLINE_STEP))
    assert "env" not in step
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    uv = bin_dir / "uv"
    uv.write_text('#!/bin/sh\nprintf "%s\\n" "$@" > "$UV_ARGS"\n', encoding="utf-8")
    uv.chmod(0o755)
    script = tmp_path / "step.sh"
    script.write_text(step["run"], encoding="utf-8")
    summary = tmp_path / "summary.md"
    args = tmp_path / "uv-args"

    completed = subprocess.run(  # noqa: S603 - bash runs the workflow's own step script
        [tool("bash"), "--noprofile", "--norc", "-e", str(script)],
        env={
            "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
            "GITHUB_STEP_SUMMARY": str(summary),
            "RUNNER_TEMP": str(tmp_path),
            "UV_ARGS": str(args),
        },
        capture_output=True,
        text=True,
        check=False,
    )

    assert completed.returncode == 0, completed.stdout + completed.stderr
    said = " ".join(summary.read_text(encoding="utf-8").split())
    assert "e2e tests skipped" in said
    assert "Dependabot" in said
    assert args.read_text(encoding="utf-8").splitlines() == [
        "run",
        "--no-sync",
        "coverage",
        "run",
        "-m",
        "pytest",
        "-s",
        "--cache-clear",
        "-m",
        "not e2e",
        f"--junitxml={tmp_path}/junit.xml",
        "tests/",
    ]


# --- the release runs the tests on a commit on its release branch ----------------

PUBLISH_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "python-sdk-publish.yml"
NOT_IN_A_RELEASE = "github.event_name != 'release'"
LEVELS = {"none": 0, "read": 1, "write": 2}


@pytest.fixture(scope="module")
def publish() -> dict[str, Any]:
    return read_workflow(PUBLISH_WORKFLOW)


def test_the_release_builds_only_after_the_branch_check_and_the_tests(
    publish: dict[str, Any], workflow: dict[str, Any]
) -> None:
    jobs = publish["jobs"]
    assert jobs["build"]["needs"] == ["branch-check", "test"]
    assert jobs["scan"]["needs"] == ["build"]
    assert jobs["publish"]["needs"] == ["scan"]
    assert not {"if", "continue-on-error"} & (jobs["branch-check"].keys() | jobs["test"].keys())
    assert jobs["test"]["uses"] == "./.github/workflows/test.yml"
    # By name: `secrets: inherit` would hand test.yml every secret the release can read.
    key = "PERMITIO_SDK_CI_PROJECT_API_KEY"
    assert jobs["test"]["secrets"] == {key: f"${{{{ secrets.{key} }}}}"}
    assert workflow["on"]["workflow_call"] == {"secrets": {key: {"required": True}}}
    # A called workflow gets only the secrets passed to it, so test.yml reads no other.
    read = {name for _, name in secret_reads(workflow["jobs"], "")} - {"GITHUB_TOKEN"}
    assert read == {key}


def test_a_second_release_waits_rather_than_cancelling_the_first(publish: dict[str, Any]) -> None:
    assert publish["concurrency"] == {"group": "release", "cancel-in-progress": False}


def permissions_asked(workflow: dict[str, Any]) -> dict[str, int]:
    """The highest level of each permission the workflow or any of its jobs asks for."""
    asked: dict[str, int] = {}
    blocks = [
        workflow.get("permissions", {}),
        *(j.get("permissions", {}) for j in workflow["jobs"].values()),
    ]
    for block in blocks:
        for scope, level in block.items():
            asked[scope] = max(asked.get(scope, 0), LEVELS[level])
    return asked


def test_the_release_grants_every_permission_the_tests_ask_for(
    publish: dict[str, Any], workflow: dict[str, Any]
) -> None:
    # GitHub refuses to start a run in which a called job asks for more than its caller
    # grants, even a job that would be skipped.
    granted = {
        scope: LEVELS[level] for scope, level in publish["jobs"]["test"]["permissions"].items()
    }
    asked = permissions_asked(workflow)
    assert asked == {"contents": 1, "pull-requests": 2}
    assert granted == asked


def test_permissions_asked_takes_the_highest_level_of_each() -> None:
    planted = {
        "permissions": {"contents": "read"},
        "jobs": {
            "a": {"permissions": {"contents": "write", "issues": "read"}},
            "b": {"permissions": {"issues": "none"}},
            "c": {},
        },
    }
    assert permissions_asked(planted) == {"contents": 2, "issues": 1}


def test_in_a_release_only_the_pull_request_jobs_the_audit_and_the_advisory_jobs_skip(
    workflow: dict[str, Any],
) -> None:
    skipped = {
        job_id
        for job_id, job in workflow["jobs"].items()
        if NOT_IN_A_RELEASE in str(job.get("if", ""))
    }
    # A skipped job cannot fail the release's Tests job; a failed advisory job might.
    assert skipped == {"audit", "comment", "docs", *ADVISORY_JOBS}
    assert workflow["jobs"]["dependency-review"]["if"] == "github.event_name == 'pull_request'"
    # CI must run in a release whatever happened, as on any other event.
    assert workflow["jobs"]["ci"]["if"] == "always()"


# --- every pull-requests: write grant says why ------------------------------------

PULL_REQUESTS_WRITE = re.compile(r"^\s*pull-requests\s*:\s*write\b(?P<rest>.*)$")


def unexplained_write_grants(path: Path) -> tuple[list[str], list[str]]:
    """Every `pull-requests: write` line in a file, and those with no comment saying why."""
    grants: list[str] = []
    unexplained: list[str] = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        match = PULL_REQUESTS_WRITE.match(line)
        if match is None:
            continue
        where = f"{path.name}:{number}"
        grants.append(where)
        comment = match["rest"].partition("#")[2]
        if len(comment.split()) < 4:
            unexplained.append(where)
    return grants, unexplained


def test_every_pull_requests_write_grant_says_why() -> None:
    # A writable token on a pull request is what an attacker wants from a workflow, so each
    # grant names the step that needs it, on its own line, where a reviewer sees it.
    grants: list[str] = []
    for path in [*workflow_files(), *action_files()]:
        found, unexplained = unexplained_write_grants(path)
        assert not unexplained, f"say why each needs pull-requests: write: {unexplained}"
        grants.extend(found)
    assert len(grants) == 3, grants


@pytest.mark.parametrize(
    ("line", "kind"),
    [
        ("      pull-requests: write # posts the audit comment on the PR", "explained"),
        ("      pull-requests: write", "unexplained"),
        ("      pull-requests: write # needed", "unexplained"),
        ("      pull-requests:   write   #   posts   the   audit   comment", "explained"),
        ("      pull-requests: read", "no grant"),
        ("    # pull-requests: write is granted per job", "no grant"),
    ],
)
def test_unexplained_write_grants_reads_each_form(tmp_path: Path, line: str, kind: str) -> None:
    path = tmp_path / "workflow.yml"
    path.write_text(f"permissions:\n{line}\n", encoding="utf-8")

    grants, unexplained = unexplained_write_grants(path)

    assert grants == ([] if kind == "no grant" else ["workflow.yml:2"])
    assert unexplained == (["workflow.yml:2"] if kind == "unexplained" else [])


# --- every job has a time limit -----------------------------------------------


def test_every_job_has_a_time_limit() -> None:
    # Without one, a hung step holds its runner for GitHub's default of six hours. A job
    # that calls a reusable workflow cannot set one; the called workflow's jobs do.
    jobs: list[str] = []
    for path in workflow_files():
        for job_id, job in read_workflow(path)["jobs"].items():
            if "uses" in job:
                continue
            where = f"{path.name}: {job_id}"
            assert isinstance(job.get("timeout-minutes"), int), f"{where} has no timeout-minutes"
            assert 0 < job["timeout-minutes"] <= 60, where
            jobs.append(where)
    assert len(jobs) >= 20, jobs


# --- multi-line step outputs end at a random delimiter --------------------------

# `echo "name<<DELIMITER"` starts a multi-line value in $GITHUB_OUTPUT or $GITHUB_ENV.
MULTI_LINE_VALUE = re.compile(r"""echo\s+["']?[A-Za-z_][\w-]*<<(?P<delimiter>[^"'\s]*)""")


def run_blocks() -> list[tuple[str, str]]:
    """Every `run:` block in the workflows and the local actions, with where it is."""
    blocks: list[tuple[str, str]] = []
    for path in [*workflow_files(), *action_files()]:
        document = read_workflow(path)
        steps = [("runs", step) for step in document.get("runs", {}).get("steps", [])]
        for job_id, job in document.get("jobs", {}).items():
            steps.extend((job_id, step) for step in job.get("steps", []))
        blocks.extend(
            (f"{path.name}: {where}: {step.get('name')}", str(step["run"]))
            for where, step in steps
            if "run" in step
        )
    return blocks


def test_every_multi_line_value_ends_at_a_delimiter_from_a_variable() -> None:
    # A fixed delimiter that turns up in the text ends the value early, and the lines
    # after it are written as outputs or variables of their own. No workflow writes one
    # today; this keeps a new one honest.
    assert MULTI_LINE_VALUE.search('echo "text<<EOF"'), "the pattern no longer matches"
    for where, run in run_blocks():
        for match in MULTI_LINE_VALUE.finditer(run):
            assert match["delimiter"].startswith("$"), f"{where}: {match[0]}"


# --- Slack posts in every workflow --------------------------------------------

SLACK_ACTION = "slackapi/slack-github-action@"
# The Slack scripts (.github/scripts/slack.ts) exit 1 when Slack refuses a post.
SLACK_SCRIPT = re.compile(r"\bnode \.github/scripts/[\w-]+-slack\.ts\b")
# A read of a secret that holds a Slack webhook.
WEBHOOK_SECRET = re.compile(r"\bsecrets\s*\.\s*\w*WEBHOOK", re.IGNORECASE)


def test_every_slack_post_is_a_script_that_fails_its_job_when_slack_rejects_it() -> None:
    # TypeScript words and posts every Slack message, through slack.ts, which checks the
    # webhook and exits 1 when Slack refuses a post (CONTRIBUTING.md, "Scripts and
    # languages"). continue-on-error would turn that failure back into a pass. A step that
    # reads a webhook is a Slack script or a notify job's last step, which the tests below
    # run, so a post with curl or any other tool fails here.
    scripts: list[str] = []
    for path in workflow_files():
        for job_id, job in read_workflow(path)["jobs"].items():
            for step in job.get("steps", []):
                where = f"{path.name}: {job_id}: {step.get('name', step.get('uses'))}"
                assert not str(step.get("uses", "")).startswith(SLACK_ACTION), (
                    f"{where} posts with {SLACK_ACTION}; post through a .github/scripts "
                    "*-slack.ts script instead"
                )
                is_script = SLACK_SCRIPT.search(str(step.get("run", ""))) is not None
                if WEBHOOK_SECRET.search(json.dumps(step)):
                    assert is_script or step.get("name") == RUN_FAILED, (
                        f"{where} reads a Slack webhook; post through a .github/scripts "
                        "*-slack.ts script instead"
                    )
                if is_script:
                    assert "continue-on-error" not in step, where
                    assert "continue-on-error" not in job, where
                    scripts.append(where)
    # security.yml posts its weekly message and where verified secrets are,
    # python-sdk-publish.yml announces each release, schema-drift.yml, api-coverage.yml
    # and scratch-env-sweep.yml post their results, and outside-prs.yml posts a pull
    # request from outside the team.
    assert len(scripts) >= 7, f"expected at least 7 Slack scripts in the workflows: {scripts}"


# --- the post that a run failed, when its Slack script did not post ------------------

# Every `notify` job whose post is a Slack script must have this step last; these
# workflows' copies of it are run below.
RUN_FAILED_WORKFLOWS = [
    "security.yml",
    "python-sdk-publish.yml",
    "schema-drift.yml",
    "api-coverage.yml",
    "scratch-env-sweep.yml",
    "outside-prs.yml",
]
RUN_FAILED = "Post that the run failed"
SLACK_HOOK = "https://hooks.slack.com/services/T000/B000/planted"
UPSTREAM = "permitio/permit-python"
# Records its arguments, the file --data-binary names and the text of the --config it
# reads in CURL_LOG, prints FAKE_STDERR to stderr and exits FAKE_EXIT: the network, which
# these tests do not reach.
FAKE_CURL = """\
import json
import os
import sys

args = sys.argv[1:]
data = args[args.index("--data-binary") + 1]
with open(data.removeprefix("@"), encoding="utf-8") as payload:
    body = json.load(payload)
config = None
if "--config" in args:
    with open(args[args.index("--config") + 1], encoding="utf-8") as file:
        config = file.read()
with open(os.environ["CURL_LOG"], "a", encoding="utf-8") as log:
    log.write(json.dumps({"args": args, "payload": body, "config": config}) + "\\n")
sys.stderr.write(os.environ.get("FAKE_STDERR", ""))
sys.exit(int(os.environ.get("FAKE_EXIT", "0")))
"""
# The curl config that gives the post its URL.
HOOK_CONFIG = f'url = "{SLACK_HOOK}"\n'


def run_failed_step(workflow_file: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """The notify job of `workflow_file` and its step that posts that the run failed."""
    job: dict[str, Any] = read_workflow(REPO_ROOT / ".github" / "workflows" / workflow_file)[
        "jobs"
    ]["notify"]
    return job, find_step({"jobs": {"notify": job}}, ("notify", RUN_FAILED))


class RunFailedPost:
    """Runs a workflow's step that posts that the run failed, with a stand-in curl."""

    def __init__(self, tmp_path: Path, workflow_file: str) -> None:
        self.tmp_path = tmp_path
        _, self.step = run_failed_step(workflow_file)
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        curl = bin_dir / "curl"
        curl.write_text(f"#!{shutil.which('python3')}\n{FAKE_CURL}", encoding="utf-8")
        curl.chmod(0o755)
        self.path = f"{bin_dir}{os.pathsep}{os.environ['PATH']}"
        self.log = tmp_path / "curl.jsonl"

    def run(self, **env: str) -> subprocess.CompletedProcess[str]:
        planted = {
            "PATH": self.path,
            "CURL_LOG": str(self.log),
            "RUNNER_TEMP": str(self.tmp_path),
            "GITHUB_SERVER_URL": "https://github.com",
            "GITHUB_REPOSITORY": UPSTREAM,
            "GITHUB_RUN_ID": "42",
            "GITHUB_EVENT_NAME": "schedule",
            "WEBHOOK": SLACK_HOOK,
            "DETAIL": "The detail.",
            # No job result to add, so DETAIL is what the section shows.
            "RESULT_OF": "",
            **env,
        }
        return run_step(self.step, self.tmp_path, planted)

    def calls(self) -> list[dict[str, Any]]:
        if not self.log.exists():
            return []
        return [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines()]


@pytest.fixture(params=RUN_FAILED_WORKFLOWS)
def run_failed(request: pytest.FixtureRequest, tmp_path: Path) -> RunFailedPost:
    return RunFailedPost(tmp_path, request.param)


def slack_notify_jobs() -> dict[str, dict[str, Any]]:
    """The `notify` job of each workflow whose post is a Slack script, by workflow file."""
    jobs: dict[str, dict[str, Any]] = {}
    for path in workflow_files():
        job = read_workflow(path)["jobs"].get("notify")
        if job and any(SLACK_SCRIPT.search(str(step.get("run", ""))) for step in job["steps"]):
            jobs[path.name] = job
    return jobs


def test_every_slack_notify_job_runs_after_anything_and_says_when_it_did_not_post() -> None:
    jobs = slack_notify_jobs()
    assert set(RUN_FAILED_WORKFLOWS) <= jobs.keys()
    bash = run_failed_step(RUN_FAILED_WORKFLOWS[0])[1]["run"]
    for name, job in jobs.items():
        # After the jobs it needs failed or were cancelled, the run cancelled included.
        assert ALWAYS.search(str(job.get("if", ""))), name
        assert "continue-on-error" not in job, name
        (post,) = [step for step in job["steps"] if step.get("id") == "post"]
        assert SLACK_SCRIPT.search(post["run"]), name
        # Last, whenever the script's post did not succeed: it failed, was cancelled, or
        # failed because a step before it did. The same bash everywhere.
        step = job["steps"][-1]
        assert step["name"] == RUN_FAILED, name
        assert step["if"] == "${{ always() && steps.post.outcome != 'success' }}", name
        assert "continue-on-error" not in step, name
        assert step["run"] == bash, name
        # It uses nothing the checkout brings: no repository script, no action.
        assert "uses" not in step, name
        assert ".github/" not in step["run"], name
        # The same webhook as the script's post.
        secret = step["env"]["SECRET_NAME"]
        assert step["env"]["WEBHOOK"] == post["env"][secret] == f"${{{{ secrets.{secret} }}}}"


# A step's `if:` that starts with always(), alone or before the step's own gate.
STARTS_WITH_ALWAYS = re.compile(r"\$\{\{ always\(\)(?: && .+)? \}\}")


def runs_whatever_came_before(step: dict[str, Any]) -> bool:
    """Whether `step` runs after a cancel and after a step before it failed, its gate aside."""
    return STARTS_WITH_ALWAYS.fullmatch(str(step.get("if", ""))) is not None


def test_every_step_of_a_slack_notify_job_runs_whatever_came_before() -> None:
    # A step with no `if:` runs on success(). Rather than rely on what that means after a
    # cancel, each step says always(), and the post and the last step run even when the
    # checkout or Node failed.
    jobs = slack_notify_jobs()
    assert set(RUN_FAILED_WORKFLOWS) <= jobs.keys()
    for name, job in jobs.items():
        for step in job["steps"]:
            assert runs_whatever_came_before(step), f"{name}: {step['name']}: {step.get('if')}"


@pytest.mark.parametrize(
    "condition",
    [
        "${{ always() }}",
        "${{ always() && steps.download.outcome == 'success' }}",
        "${{ always() && steps.post.outcome != 'success' }}",
    ],
)
def test_runs_whatever_came_before_takes_always_first(condition: str) -> None:
    assert runs_whatever_came_before({"name": "s", "if": condition})


@pytest.mark.parametrize(
    "step",
    [
        {"name": "s"},
        {"name": "s", "if": "always()"},
        {"name": "s", "if": "${{ !cancelled() }}"},
        {"name": "s", "if": "${{ failure() && always() }}"},
        {"name": "s", "if": "${{ always() || failure() }}"},
        {"name": "s", "if": "${{ steps.always.outcome == 'success' }}"},
    ],
)
def test_runs_whatever_came_before_needs_always_first(step: dict[str, Any]) -> None:
    assert not runs_whatever_came_before(step)


def test_the_run_failed_post_sends_the_title_detail_and_run_link(
    run_failed: RunFailedPost,
) -> None:
    detail = "The release workflow for v4.1.0 could not post its result."
    result = run_failed.run(TITLE=":x: Something failed", DETAIL=detail)

    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout == "Posted that the run failed to Slack.\n"
    (call,) = run_failed.calls()
    assert call["config"] == HOOK_CONFIG
    assert {"--fail", "--max-time", "--retry"} <= set(call["args"])
    # Not --output /dev/null: curl 8.5.0 exits 23 when it retries into it.
    assert "--output" not in call["args"]
    assert "-o" not in call["args"]
    assert call["args"][call["args"].index("--proto") + 1] == "=https"
    assert call["payload"] == {
        "text": ":x: Something failed",
        "blocks": [
            {
                "type": "header",
                "text": {"type": "plain_text", "text": ":x: Something failed", "emoji": True},
            },
            {"type": "section", "text": {"type": "mrkdwn", "text": detail}},
            {
                "type": "context",
                "elements": [
                    {
                        "type": "mrkdwn",
                        "text": f"<https://github.com/{UPSTREAM}/actions/runs/42|View the run>",
                    }
                ],
            },
        ],
        "unfurl_links": False,
        "unfurl_media": False,
    }


# Untrusted text in DETAIL (a tag, a branch), and what the mrkdwn section gets: on one
# line, unable to ping, link or format itself, as escapeMrkdwn in slack.ts makes it.
HOSTILE_DETAILS = [
    ("<!here> & <https://evil.example|x>", "&lt;!here&gt; &amp; &lt;https://evil.example|x&gt;"),
    (
        "@channel @Here @everyone",
        f"@{chr(0x200B)}channel @{chr(0x200B)}Here @{chr(0x200B)}everyone",
    ),
    (
        "*bold* _it_ ~gone~ `code`",
        (
            f"{chr(0x2217)}bold{chr(0x2217)} {chr(0xFF3F)}it{chr(0xFF3F)} "
            f"{chr(0xFF5E)}gone{chr(0xFF5E)} {chr(0x2019)}code{chr(0x2019)}"
        ),
    ),
    ("v1\n\n*  line two\tend", f"v1 {chr(0x2217)}  line two end"),
    (f"a{chr(0x202E)}b{chr(0x200B)}c{chr(7)}d", "abcd"),
    # Unicode's other line breaks: NEL, LINE SEPARATOR and PARAGRAPH SEPARATOR.
    (f"a{chr(0x85)}b{chr(0x2028)}c{chr(0x2029)}{chr(0x2028)}d", "a b c d"),
]


@pytest.mark.parametrize(("detail", "inert"), HOSTILE_DETAILS)
def test_the_run_failed_post_keeps_untrusted_text_inert(
    run_failed: RunFailedPost, detail: str, inert: str
) -> None:
    result = run_failed.run(TITLE="t", DETAIL=detail)

    assert result.returncode == 0, result.stdout + result.stderr
    (call,) = run_failed.calls()
    assert call["payload"]["blocks"][1]["text"] == {"type": "mrkdwn", "text": inert}
    assert call["payload"]["text"] == "t"


def test_the_run_failed_post_trims_the_webhook(run_failed: RunFailedPost) -> None:
    result = run_failed.run(TITLE="t", WEBHOOK=f"  {SLACK_HOOK}\n")

    assert result.returncode == 0, result.stdout + result.stderr
    assert [call["config"] for call in run_failed.calls()] == [HOOK_CONFIG]


def test_the_run_failed_post_keeps_the_webhook_off_curls_command_line(
    run_failed: RunFailedPost,
) -> None:
    # Every process on the runner can read another's command line.
    result = run_failed.run(TITLE="t")

    assert result.returncode == 0, result.stdout + result.stderr
    (call,) = run_failed.calls()
    assert [arg for arg in call["args"] if "hooks.slack.com" in arg] == []
    assert call["config"] == HOOK_CONFIG


@pytest.mark.parametrize("event", ["schedule", "workflow_dispatch", "release"])
def test_the_run_failed_post_fails_without_a_webhook_upstream(
    run_failed: RunFailedPost, event: str
) -> None:
    result = run_failed.run(TITLE="t", WEBHOOK=" ", GITHUB_EVENT_NAME=event)

    assert result.returncode == 1
    assert result.stdout.startswith("::error title=Slack not configured::")
    assert run_failed.calls() == []


@pytest.mark.parametrize(
    ("repository", "event"),
    [("someone/permit-python", "schedule"), (UPSTREAM, "pull_request")],
    ids=["fork", "pull-request"],
)
def test_the_run_failed_post_skips_with_a_notice_without_a_webhook_elsewhere(
    run_failed: RunFailedPost, repository: str, event: str
) -> None:
    result = run_failed.run(
        TITLE="t", WEBHOOK="", GITHUB_REPOSITORY=repository, GITHUB_EVENT_NAME=event
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.startswith("::notice title=Slack not configured::")
    assert run_failed.calls() == []


@pytest.mark.parametrize(
    "webhook",
    [
        "https://evil.example/services/T000/B000/planted",
        "http://hooks.slack.com/services/T000/B000/planted",
        "https://hooks.slack.com:8443/services/T000/B000/planted",
        "https://user:pass@hooks.slack.com/services/T000/B000/planted",
        "https://hooks.slack.com.evil.example/services/T000/B000/planted",
        "https://hooks.slack.com/api/T000",
        "https://hooks.slack.com/services/T000/B000/x evil.example",
    ],
)
def test_the_run_failed_post_refuses_a_webhook_that_is_not_slacks(
    run_failed: RunFailedPost, webhook: str
) -> None:
    result = run_failed.run(TITLE="t", WEBHOOK=webhook)

    assert result.returncode == 1
    assert result.stdout.startswith("::error title=Slack post failed::")
    assert "evil" not in result.stdout + result.stderr
    assert run_failed.calls() == []


def test_the_run_failed_post_fails_when_slack_refuses_it(run_failed: RunFailedPost) -> None:
    result = run_failed.run(
        TITLE="t", FAKE_EXIT="22", FAKE_STDERR="curl: (22) The requested URL returned error: 403\n"
    )

    assert result.returncode == 1
    assert "::error title=Slack post failed::Slack did not take the message" in result.stdout
    assert SLACK_HOOK not in result.stdout + result.stderr
    assert len(run_failed.calls()) == 1


# --- outside-prs.yml runs nothing from the pull request ------------------------

# outside-prs.yml runs on pull_request_target: with a secret, for a pull request that anyone
# can open. These tests check that it stays safe to run, and how it reads the author's
# access. The Slack tests above check how it posts, and outside-prs-slack.test.ts what.
OUTSIDE_PRS = REPO_ROOT / ".github" / "workflows" / "outside-prs.yml"
OUTSIDE_PRS_SCRIPT = "node .github/scripts/outside-prs-slack.ts"
# The events that run a workflow with the repository's secrets for what anyone can open.
TRUSTED_EVENTS = {"pull_request_target", "workflow_run", "issue_comment"}
# The usual ways to name a pull request's code, or to fetch it: its head or merge commit,
# in an expression or in the variables and the event file the runner gives a step; its
# refs; and the commands and the input that check it out. The list of steps below catches
# any other way.
PULL_REQUEST_CODE = [
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        r"\bhead\b",
        r"head_(?:ref|sha|repo)",
        r"merge_commit_sha",
        r"refs/(?:remotes/)?pull",
        r"\bpull/\S*/(?:head|merge)",
        r"\bgh (?:pr|repo|run)\b",
        r"\bgit\s+(?:clone|fetch|pull|checkout|switch|worktree|submodule)\b",
        r"GITHUB_EVENT_PATH|\btoJSON\b",
        r"allow-unsafe-pr-checkout",
    )
]
# Stands in for gh: records its arguments in CAPTURE/args, prints CAPTURE/answer and exits
# FAKE_EXIT.
FAKE_GH = """\
#!/usr/bin/env bash
printf '%s' "$*" >"${CAPTURE}/args"
cat "${CAPTURE}/answer"
exit "${FAKE_EXIT:-0}"
"""


def expression(code: str) -> str:
    """The GitHub expression as a workflow holds it, for example `${{ github.token }}`."""
    return f"${{{{ {code} }}}}"


def events_of(on: object) -> list[str]:
    """The names of the events a workflow runs on, from any of the three forms `on` takes."""
    if isinstance(on, str):
        return [on]
    if isinstance(on, list):
        return [str(event) for event in on]
    return list(on) if isinstance(on, dict) else []


def pull_request_code_in(document: dict[str, Any]) -> list[str]:
    """What in the workflow, comments aside, names a pull request's code or fetches it."""
    # In JSON a line break is the two characters `\n`, which would hide the start of a word.
    content = json.dumps(document).replace("\\n", " ")
    return [match[0] for pattern in PULL_REQUEST_CODE if (match := pattern.search(content))]


@pytest.fixture(scope="module")
def outside_prs() -> dict[str, Any]:
    return read_workflow(OUTSIDE_PRS)


def test_outside_prs_runs_once_when_a_pull_request_is_opened_and_alone_has_its_trust(
    outside_prs: dict[str, Any],
) -> None:
    assert outside_prs["on"] == {"pull_request_target": {"types": ["opened"]}}
    trusted = [
        path.name
        for path in workflow_files()
        if TRUSTED_EVENTS & set(events_of(read_workflow(path)["on"]))
    ]
    assert trusted == [OUTSIDE_PRS.name]


def test_events_of_reads_each_form_of_on() -> None:
    assert events_of("push") == ["push"]
    assert events_of(["push", "pull_request_target"]) == ["push", "pull_request_target"]
    assert events_of({"workflow_run": {"workflows": ["Test"]}}) == ["workflow_run"]


def test_outside_prs_never_names_or_fetches_the_code_of_the_pull_request(
    outside_prs: dict[str, Any],
) -> None:
    assert pull_request_code_in(outside_prs) == []


# A `with:` for the checkout, or a command before the script, that would bring that code.
@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("ref", expression("github.event.pull_request.head.sha")),
        ("ref", expression("github.event.pull_request.head.ref")),
        ("ref", expression("github.event.pull_request['head']['sha']")),
        ("ref", expression("github.event.pull_request.merge_commit_sha")),
        ("ref", expression("github.head_ref")),
        ("ref", f"refs/pull/{expression('github.event.pull_request.number')}/merge"),
        ("ref", f"pull/{expression('github.event.number')}/head"),
        ("repository", expression("github.event.pull_request.head.repo.full_name")),
        ("allow-unsafe-pr-checkout", "true"),
        ("run", 'git checkout "$GITHUB_HEAD_REF"'),
        ("run", 'gh pr checkout "$PR_NUMBER"'),
        ("run", 'git fetch origin "pull/$PR_NUMBER/merge"'),
        ("run", 'jq -r .pull_request.title "$GITHUB_EVENT_PATH"'),
    ],
)
def test_the_pull_request_code_check_finds(
    tmp_path: Path, outside_prs: dict[str, Any], key: str, value: str
) -> None:
    text = OUTSIDE_PRS.read_text(encoding="utf-8")
    if key == "run":
        script = json.dumps(f"true\n{value}\n{OUTSIDE_PRS_SCRIPT}")
        changed = text.replace(f"run: {OUTSIDE_PRS_SCRIPT}", f"run: {script}")
    else:
        checkout = "persist-credentials: false"
        changed = text.replace(checkout, f"{checkout}\n          {key}: {json.dumps(value)}")
    planted = tmp_path / OUTSIDE_PRS.name
    planted.write_text(changed, encoding="utf-8")
    document = read_workflow(planted)

    assert document != outside_prs
    assert pull_request_code_in(document) != []


def test_outside_prs_uses_nothing_of_the_event_but_the_number_title_and_author(
    outside_prs: dict[str, Any],
) -> None:
    found = {code.strip() for code in expressions(json.dumps(outside_prs))}
    assert sorted(found) == sorted(
        [
            "always()",
            "always() && github.event.pull_request.user.type != 'Bot'",
            "always() && steps.post.outcome != 'success'",
            "github.event.pull_request.author_association",
            "github.event.pull_request.number",
            "github.event.pull_request.title",
            "github.event.pull_request.user.login",
            "github.repository",
            "github.token",
            "secrets.PERMITIO_SUPPORT_GITHUB_SLACK_WEBHOOK_URL",
            "steps.access.outputs.permission",
        ]
    )
    for step in outside_prs["jobs"]["notify"]["steps"]:
        assert "${{" not in step.get("run", ""), step["name"]


def test_outside_prs_runs_these_steps_and_no_others_with_a_token_that_reads(
    outside_prs: dict[str, Any],
) -> None:
    # Any other step fails this test, and so does any change to one of these but an
    # action's commit. Before you add one here, check that it brings nothing of the pull
    # request but the data above.
    assert {key: value for key, value in outside_prs.items() if key != "jobs"} == {
        "name": "Outside PRs to Slack",
        "on": {"pull_request_target": {"types": ["opened"]}},
        "permissions": {},
        "defaults": {"run": {"shell": "bash --noprofile --norc -euo pipefail {0}"}},
    }
    assert list(outside_prs["jobs"]) == ["notify"]
    job = outside_prs["jobs"]["notify"]
    assert {key: value for key, value in job.items() if key != "steps"} == {
        "name": "Notify Slack",
        "if": expression("always() && github.event.pull_request.user.type != 'Bot'"),
        "runs-on": "ubuntu-24.04",
        "timeout-minutes": 5,
        "permissions": {"contents": "read"},
    }
    steps = copy.deepcopy(job["steps"])
    for step in steps:
        if "uses" in step:
            step["uses"] = re.sub(r"@[0-9a-f]{40}$", "", step["uses"])
    always = expression("always()")
    assert steps == [
        {
            "name": "Checkout",
            "if": always,
            "uses": "actions/checkout",
            # With no ref or repository, this takes the default branch under
            # pull_request_target.
            "with": {"persist-credentials": False},
        },
        {
            "name": "Set up Node",
            "if": always,
            "uses": "actions/setup-node",
            "with": {"node-version-file": ".nvmrc", "package-manager-cache": False},
        },
        {
            "name": "Read the author's access to the repository",
            "id": "access",
            "if": always,
            "continue-on-error": True,
            "env": {
                "GH_TOKEN": expression("github.token"),
                "PR_AUTHOR": expression("github.event.pull_request.user.login"),
            },
            "run": ".github/scripts/pr-author-permission.sh",
        },
        {
            "name": "Post the pull request to Slack",
            "id": "post",
            "if": always,
            "env": {
                "PR_NUMBER": expression("github.event.pull_request.number"),
                "PR_TITLE": expression("github.event.pull_request.title"),
                "PR_AUTHOR": expression("github.event.pull_request.user.login"),
                "PR_AUTHOR_ASSOCIATION": expression("github.event.pull_request.author_association"),
                "PR_AUTHOR_PERMISSION": expression("steps.access.outputs.permission"),
                "PERMITIO_SUPPORT_GITHUB_SLACK_WEBHOOK_URL": expression(
                    "secrets.PERMITIO_SUPPORT_GITHUB_SLACK_WEBHOOK_URL"
                ),
            },
            "run": OUTSIDE_PRS_SCRIPT,
        },
        {
            "name": RUN_FAILED,
            "if": expression("always() && steps.post.outcome != 'success'"),
            "shell": "bash",
            "env": {
                "WEBHOOK": expression("secrets.PERMITIO_SUPPORT_GITHUB_SLACK_WEBHOOK_URL"),
                "SECRET_NAME": "PERMITIO_SUPPORT_GITHUB_SLACK_WEBHOOK_URL",
                "TITLE": ":x: Outside PR alert: the Outside PRs to Slack workflow failed",
                "DETAIL": (
                    f"Pull request #{expression('github.event.pull_request.number')} of "
                    f"{expression('github.repository')} was opened, and the workflow could "
                    "not post it. It may come from outside the team."
                ),
            },
            # Every notify job ends with the same bash.
            "run": run_failed_step("security.yml")[1]["run"],
        },
    ]


def read_access(
    outside_prs: dict[str, Any], tmp_path: Path, answer: str, exit_code: int = 0
) -> tuple[subprocess.CompletedProcess[str], str, str]:
    """Runs the step that reads the author's access, with a gh that answers `answer`.

    Returns:
        The run, the arguments gh got, and what the step wrote to $GITHUB_OUTPUT.
    """
    (step,) = [
        step
        for step in outside_prs["jobs"]["notify"]["steps"]
        if step["name"] == "Read the author's access to the repository"
    ]
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    gh = bin_dir / "gh"
    gh.write_text(FAKE_GH, encoding="utf-8")
    gh.chmod(0o755)
    (tmp_path / "answer").write_text(answer, encoding="utf-8")
    (tmp_path / "args").write_text("", encoding="utf-8")
    outputs = tmp_path / "outputs"
    outputs.write_text("", encoding="utf-8")
    result = subprocess.run(  # noqa: S603 - bash runs the workflow's own step
        [tool("bash"), "--noprofile", "--norc", "-euo", "pipefail", "-c", step["run"]],
        env={
            "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
            "CAPTURE": str(tmp_path),
            "FAKE_EXIT": str(exit_code),
            "GITHUB_OUTPUT": str(outputs),
            "GITHUB_REPOSITORY": UPSTREAM,
            "GH_TOKEN": "x",
            "PR_AUTHOR": "octocat",
        },
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    args = (tmp_path / "args").read_text(encoding="utf-8")
    return result, args, outputs.read_text(encoding="utf-8")


def test_the_authors_access_is_the_permission_github_gives_for_the_repository(
    outside_prs: dict[str, Any], tmp_path: Path
) -> None:
    result, args, outputs = read_access(outside_prs, tmp_path, "write\n")

    assert result.returncode == 0, result.stdout + result.stderr
    assert args == f"api repos/{UPSTREAM}/collaborators/octocat/permission --jq .permission"
    # A random delimiter, so no value can end its output early and add another.
    assert re.fullmatch(r"permission<<(output-[0-9a-f]{32})\nwrite\n\1\n", outputs), outputs


def test_a_refused_read_fails_the_step_and_gives_no_access(
    outside_prs: dict[str, Any], tmp_path: Path
) -> None:
    refusal = '{"message":"Must have push access to view collaborator permission."}'
    result, _, outputs = read_access(outside_prs, tmp_path, refusal, exit_code=1)

    assert result.returncode == 1
    assert outputs == ""


# --- secrets in every workflow, local action and dependabot.yml ---------------

# The secrets the workflows may read, all of them the organization's. CONTRIBUTING.md
# ("Organization secrets") lists them with the jobs that read them; change both together.
ORGANIZATION_SECRETS = {
    "PERMITIO_RND_SLACK_WEBHOOK_URL",
    "PERMITIO_SDK_CI_PROJECT_API_KEY",
    "PERMITIO_SECURITY_ALERTS_SLACK_WEBHOOK_URL",
    "PERMITIO_SUPPORT_GITHUB_SLACK_WEBHOOK_URL",
}
# The names of the repository's own secrets, which the workflows read before. release/3.x
# still reads them; the workflows here must not.
REPOSITORY_SECRET_NAMES = [
    "PROJECT_API_KEY",
    "SLACK_WEBHOOK_URL",
    "SECURITY_SLACK_WEBHOOK_URL",
    "GH_SUPPORT_SLACK_WEBHOOK_URL",
]
# Plus the token GitHub makes for each run, which nobody stores.
READABLE_SECRETS = ORGANIZATION_SECRETS | {"GITHUB_TOKEN"}
# A string literal of an expression (a quote inside one is doubled), or the expression's end.
LITERAL_OR_END = re.compile(r"'(?:[^']|'')*'|\}\}")
# `secrets` as a context, not a property (`inputs.secrets`) or part of a longer name.
# GitHub reads context and secret names in any case, and allows spaces around `.` and `[`.
SECRETS_CONTEXT = re.compile(r"(?<![\w.-])secrets(?![\w-])", re.IGNORECASE)
SECRET_NAME = re.compile(r"\s*(?:\.\s*([A-Za-z_]\w*)|\[\s*'([^']*)'\s*\])")


def expressions(text: str) -> list[str]:
    """The text of each `${{ }}` expression in `text`.

    An expression ends at the first `}}` outside its string literals, so that
    `format('{0}}}', secrets.X)` is read whole; an unclosed one runs to the end.
    """
    found: list[str] = []
    start = text.find("${{")
    while start != -1:
        end = len(text)
        for token in LITERAL_OR_END.finditer(text, start + 3):
            if token[0] == "}}":
                end = token.start()
                break
        found.append(text[start + 3 : end])
        start = text.find("${{", end)
    return found


def secret_reads(node: object, where: str) -> list[tuple[str, str | None]]:
    """Every read of the secrets context under `node`, as (where, secret name).

    The name is None for a read that names no single secret: `toJSON(secrets)`, a
    computed `secrets[...]` index, or `secrets: inherit`, which hands a called
    workflow every secret the caller can read.
    """
    reads: list[tuple[str, str | None]] = []
    if isinstance(node, dict):
        for key, value in node.items():
            path = f"{where}.{key}" if where else str(key)
            if key == "secrets" and value == "inherit":
                reads.append((path, None))
            reads.extend(secret_reads(value, path))
    elif isinstance(node, list):
        for index, item in enumerate(node):
            reads.extend(secret_reads(item, f"{where}[{index}]"))
    elif isinstance(node, str):
        for expression in expressions(node):
            for context in SECRETS_CONTEXT.finditer(expression):
                named = SECRET_NAME.match(expression, context.end())
                name = None if named is None else (named[1] or named[2]).upper()
                reads.append((where, name))
    return reads


def secret_problems(github: Path) -> list[str]:
    """What is wrong with the secrets the files under a `.github` directory read."""
    workflows = sorted(github.glob("workflows/*.y*ml"))
    if not workflows:
        return [f"found no workflow in {github / 'workflows'}"]
    actions = sorted(github.glob("actions/**/action.y*ml"))
    files = [*workflows, *actions, *sorted(github.glob("dependabot.y*ml"))]
    reads = [
        (f"{path.relative_to(github)}: {where}", name)
        for path in files
        for where, name in secret_reads(read_workflow(path), "")
    ]
    # Every listed secret is read today, so finding no read means the scan read nothing.
    if not reads:
        return [f"found no read of a secret in the {len(files)} files under {github}"]
    problems: list[str] = []
    for where, name in reads:
        if name is None:
            problems.append(f"{where} reads secrets without naming one; use secrets.NAME")
        elif name not in READABLE_SECRETS:
            problems.append(
                f"{where} reads secrets.{name}, which ORGANIZATION_SECRETS does not list"
            )
    read_names = {name for _, name in reads}
    problems.extend(
        f"nothing reads {name}; take it out of ORGANIZATION_SECRETS and CONTRIBUTING.md"
        for name in sorted(ORGANIZATION_SECRETS - read_names)
    )
    return problems


def test_workflows_read_only_the_organization_secrets() -> None:
    assert secret_problems(REPO_ROOT / ".github") == []


def plant_github(tmp_path: Path, steps: list[dict[str, Any]] | None = None) -> Path:
    """A `.github` with one workflow that reads every listed secret, plus `steps` (JSON is YAML)."""
    github = tmp_path / ".github"
    (github / "workflows").mkdir(parents=True)
    job = {
        "runs-on": "ubuntu-24.04",
        "env": {
            "PROJECT_API_KEY": "${{ secrets.PERMITIO_SDK_CI_PROJECT_API_KEY }}",
            "SECURITY_WEBHOOK": "${{ secrets.PERMITIO_SECURITY_ALERTS_SLACK_WEBHOOK_URL }}",
            "SUPPORT_WEBHOOK": "${{ secrets.PERMITIO_SUPPORT_GITHUB_SLACK_WEBHOOK_URL }}",
        },
        "steps": [
            {
                "run": 'echo "$WEBHOOK"',
                "env": {"WEBHOOK": "${{ secrets.PERMITIO_RND_SLACK_WEBHOOK_URL }}"},
            },
            *(steps or []),
        ],
    }
    workflow = {"on": "push", "jobs": {"test": job}}
    (github / "workflows" / "planted.yml").write_text(json.dumps(workflow), encoding="utf-8")
    return github


def test_secret_check_passes_on_a_workflow_that_reads_the_listed_secrets(tmp_path: Path) -> None:
    assert secret_problems(plant_github(tmp_path)) == []


@pytest.mark.parametrize(
    "step",
    [
        {"run": 'echo "secrets stay out of logs"'},
        {"run": "echo", "env": {"VALUE": "${{ inputs.secrets }}"}},
        {"run": "echo", "env": {"VALUE": "${{ steps.read.outputs.secrets-file }}"}},
        {"run": "echo", "env": {"TOKEN": "${{ secrets.GITHUB_TOKEN }}"}},
        {"run": "echo", "env": {"HOOK": "${{ Secrets . permitio_rnd_slack_webhook_url }}"}},
    ],
    ids=[
        "word in a script",
        "inputs property",
        "output property",
        "run token",
        "listed name in another case",
    ],
)
def test_secret_check_passes_on_what_reads_no_other_secret(
    tmp_path: Path, step: dict[str, Any]
) -> None:
    assert secret_problems(plant_github(tmp_path, [step])) == []


@pytest.mark.parametrize(
    ("step", "problem"),
    [
        (
            {
                "uses": "pypa/gh-action-pypi-publish@v1",
                "with": {"password": "${{secrets.PYPI_TOKEN}}"},
            },
            "jobs.test.steps[1].with.password reads secrets.PYPI_TOKEN, which",
        ),
        (
            {"run": "echo", "env": {"TOKEN": "${{ secrets['DEPLOY_TOKEN'] }}"}},
            "jobs.test.steps[1].env.TOKEN reads secrets.DEPLOY_TOKEN, which",
        ),
        *(
            (
                {"run": "echo", "env": {"OLD": f"${{{{ secrets.{name} }}}}"}},
                f"jobs.test.steps[1].env.OLD reads secrets.{name}, which",
            )
            for name in REPOSITORY_SECRET_NAMES
        ),
        (
            {"run": "echo", "env": {"TOKEN": "${{ SECRETS.pypi_token }}"}},
            "jobs.test.steps[1].env.TOKEN reads secrets.PYPI_TOKEN, which",
        ),
        (
            {"run": "echo", "env": {"TOKEN": "${{ secrets [ 'DEPLOY_TOKEN' ] }}"}},
            "jobs.test.steps[1].env.TOKEN reads secrets.DEPLOY_TOKEN, which",
        ),
        (
            {"run": "echo", "env": {"TOKEN": "${{ github.event_name == 'push'\n&& secrets.X }}"}},
            "jobs.test.steps[1].env.TOKEN reads secrets.X, which",
        ),
        (
            {"run": "echo", "env": {"TOKEN": "${{ format('{0}}}', secrets.PYPI_TOKEN) }}"}},
            "jobs.test.steps[1].env.TOKEN reads secrets.PYPI_TOKEN, which",
        ),
        (
            {"run": "echo '${{ toJSON(secrets) }}'"},
            "jobs.test.steps[1].run reads secrets without naming one",
        ),
        (
            {"run": "echo", "env": {"TOKEN": "${{ secrets[format('{0}_TOKEN', 'PYPI')] }}"}},
            "jobs.test.steps[1].env.TOKEN reads secrets without naming one",
        ),
    ],
    ids=[
        "unlisted name",
        "unlisted index",
        *(f"repository's {name}" for name in REPOSITORY_SECRET_NAMES),
        "context in capitals",
        "spaced index",
        "expression on two lines",
        "braces in a literal",
        "whole context",
        "computed index",
    ],
)
def test_secret_check_fails_on_a_secret_it_does_not_list(
    tmp_path: Path, step: dict[str, Any], problem: str
) -> None:
    problems = secret_problems(plant_github(tmp_path, [step]))
    assert len(problems) == 1, problems
    assert problems[0].startswith(f"workflows/planted.yml: {problem}")


def test_secret_check_fails_on_a_reusable_workflow_call_that_inherits_every_secret(
    tmp_path: Path,
) -> None:
    github = plant_github(tmp_path)
    caller = {
        "on": "push",
        "jobs": {"call": {"uses": "./.github/workflows/planted.yml", "secrets": "inherit"}},
    }
    (github / "workflows" / "caller.yml").write_text(json.dumps(caller), encoding="utf-8")
    assert secret_problems(github) == [
        "workflows/caller.yml: jobs.call.secrets reads secrets without naming one; use secrets.NAME"
    ]


def test_secret_check_reads_the_local_actions_and_dependabot_yml(tmp_path: Path) -> None:
    github = plant_github(tmp_path)
    (github / "actions" / "audit" / "nested").mkdir(parents=True)
    action = {
        "runs": {
            "using": "composite",
            "steps": [
                {"run": "echo", "shell": "bash", "env": {"T": "${{ secrets.COVERAGE_TOKEN }}"}}
            ],
        }
    }
    action_file = github / "actions" / "audit" / "nested" / "action.yml"
    action_file.write_text(json.dumps(action), encoding="utf-8")
    registry = {
        "version": 2,
        "registries": {"index": {"type": "python-index", "password": "${{secrets.INDEX_TOKEN}}"}},
    }
    (github / "dependabot.yml").write_text(json.dumps(registry), encoding="utf-8")
    problems = secret_problems(github)
    assert len(problems) == 2, problems
    assert problems[0].startswith(
        "actions/audit/nested/action.yml: runs.steps[0].env.T reads secrets.COVERAGE_TOKEN,"
    )
    assert problems[1].startswith(
        "dependabot.yml: registries.index.password reads secrets.INDEX_TOKEN,"
    )


def test_secret_check_fails_when_a_listed_secret_is_no_longer_read(tmp_path: Path) -> None:
    github = plant_github(tmp_path)
    workflow = read_workflow(github / "workflows" / "planted.yml")
    del workflow["jobs"]["test"]["steps"][0]["env"]
    (github / "workflows" / "planted.yml").write_text(json.dumps(workflow), encoding="utf-8")
    problem = "nothing reads PERMITIO_RND_SLACK_WEBHOOK_URL; take it out of ORGANIZATION_SECRETS"
    assert secret_problems(github) == [f"{problem} and CONTRIBUTING.md"]


def test_secret_check_fails_when_it_reads_no_secret(tmp_path: Path) -> None:
    github = tmp_path / ".github"
    (github / "workflows").mkdir(parents=True)
    workflow = {
        "on": "push",
        "jobs": {"test": {"runs-on": "ubuntu-24.04", "steps": [{"run": "true"}]}},
    }
    (github / "workflows" / "quiet.yml").write_text(json.dumps(workflow), encoding="utf-8")
    assert secret_problems(github) == [f"found no read of a secret in the 1 files under {github}"]


def test_secret_check_fails_when_there_is_no_workflow(tmp_path: Path) -> None:
    github = tmp_path / ".github"
    github.mkdir()
    assert secret_problems(github) == [f"found no workflow in {github / 'workflows'}"]
