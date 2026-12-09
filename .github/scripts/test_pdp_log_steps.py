"""Tests for the PDP log steps in .github/workflows/test.yml.

When a job with a PDP container fails, its `PDP logs` step prints the container's log
from the time the `Wait for the PDP` step saw it healthy, and writes it to a file the
next step uploads. GitHub masks the scratch environment's key in the job log but not
in an artifact, so the step scrubs the key and other credentials itself, and it prints
the log with workflow commands stopped, so a line of the PDP's that reads as one does
not run. The `Start the PDP` step hands the container the key through its environment,
not docker's command line. These tests read those steps with yq (mikefarah v4) and run
their bash as GitHub runs a step with no `shell:` (`bash -e`), with stand-ins for
docker and curl on PATH.

Run with:
uv run --only-dev pytest -c .github/scripts/pytest.ini .github/scripts/test_pdp_log_steps.py
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
JOBS = ["pytest", "e2e-unpinned-pdp"]
ENV_API_KEY = "permit_key_TheScratchEnvironmentKey"
HEALTHY_AT = "2026-12-09T10:11:12Z"
HALF = 512 * 1024

# Prints the file FAKE_DOCKER_OUTPUT names, or fails as docker does for a container
# that does not exist. Each call appends its arguments to DOCKER_LOG, and the
# PDP_API_KEY it was started with, if any, to DOCKER_ENV_LOG.
FAKE_DOCKER = """\
import os
import sys

with open(os.environ["DOCKER_LOG"], "a", encoding="utf-8") as log:
    log.write(" ".join(sys.argv[1:]) + "\\n")
if "PDP_API_KEY" in os.environ and "DOCKER_ENV_LOG" in os.environ:
    with open(os.environ["DOCKER_ENV_LOG"], "a", encoding="utf-8") as log:
        log.write(os.environ["PDP_API_KEY"] + "\\n")
output = os.environ.get("FAKE_DOCKER_OUTPUT")
if not output:
    sys.stderr.write("Error response from daemon: No such container: permit-pdp\\n")
    sys.exit(1)
with open(output, encoding="utf-8") as file:
    sys.stdout.write(file.read())
"""


def tool(name: str) -> str:
    path = shutil.which(name)
    if path is None:
        pytest.fail(f"{name} is not on PATH; these tests run the workflow's bash, which needs it")
    return path


@pytest.fixture(scope="module")
def workflow() -> dict[str, Any]:
    completed = subprocess.run(  # noqa: S603 - yq reads the workflow file under test
        [tool("yq"), "-o=json", ".", str(REPO_ROOT / ".github" / "workflows" / "test.yml")],
        capture_output=True,
        text=True,
        check=True,
    )
    loaded: dict[str, Any] = json.loads(completed.stdout)
    return loaded


def step(workflow: dict[str, Any], job: str, name: str) -> dict[str, Any]:
    steps = [s for s in workflow["jobs"][job]["steps"] if s.get("name") == name]
    assert len(steps) == 1, f"expected one step named {name!r} in job {job!r}"
    found: dict[str, Any] = steps[0]
    assert "shell" not in found, "the tests run the step as GitHub's default shell does"
    return found


def run_bash(script: str, env: dict[str, str], tmp_path: Path) -> subprocess.CompletedProcess[str]:
    path = tmp_path / "step.sh"
    path.write_text(script, encoding="utf-8")
    return subprocess.run(  # noqa: S603 - bash runs the workflow's own step script
        [tool("bash"), "--noprofile", "--norc", "-e", str(path)],
        env=env,
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )


class LogStep:
    """Runs a `PDP logs` step against the stand-in docker and keeps what it wrote."""

    def __init__(self, step: dict[str, Any], tmp_path: Path) -> None:
        self.step = step
        self.tmp_path = tmp_path
        self.docker_log = tmp_path / "docker.log"
        self.log = tmp_path / "pdp-log" / "pdp.log"
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        docker = bin_dir / "docker"
        docker.write_text(f"#!{sys.executable}\n{FAKE_DOCKER}", encoding="utf-8")
        docker.chmod(0o755)
        self.path = f"{bin_dir}{os.pathsep}{os.environ['PATH']}"

    def run(self, pdp_log: str | None, healthy_at: str = HEALTHY_AT) -> str:
        # The step's own env: names what it reads; the values stand in for its expressions.
        assert set(self.step["env"]) == {"ENV_API_KEY", "PDP_HEALTHY_AT"}
        env = {
            "PATH": self.path,
            "RUNNER_TEMP": str(self.tmp_path),
            "ENV_API_KEY": ENV_API_KEY,
            "PDP_HEALTHY_AT": healthy_at,
            "DOCKER_LOG": str(self.docker_log),
        }
        if pdp_log is not None:
            output = self.tmp_path / "container.log"
            output.write_text(pdp_log, encoding="utf-8")
            env["FAKE_DOCKER_OUTPUT"] = str(output)
        result = run_bash(self.step["run"], env, self.tmp_path)
        assert result.returncode == 0, result.stdout + result.stderr
        return result.stdout

    def docker_calls(self) -> list[str]:
        return self.docker_log.read_text(encoding="utf-8").splitlines()


@pytest.fixture(params=JOBS)
def log_step(request: pytest.FixtureRequest, workflow: dict[str, Any], tmp_path: Path) -> LogStep:
    return LogStep(step(workflow, request.param, "PDP logs"), tmp_path)


def test_the_upload_step_takes_the_file_the_log_step_writes(workflow: dict[str, Any]) -> None:
    for job in JOBS:
        logs = step(workflow, job, "PDP logs")
        upload = step(workflow, job, "Upload the PDP log")
        assert upload["if"] == logs["if"]
        assert upload["with"]["path"] == "${{ runner.temp }}/pdp-log/"
        assert "pdp-log/pdp.log" in logs["run"]


@pytest.mark.parametrize("job", JOBS)
def test_the_wait_step_records_when_the_pdp_became_healthy(
    workflow: dict[str, Any], job: str, tmp_path: Path
) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    curl = bin_dir / "curl"
    curl.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    curl.chmod(0o755)
    github_env = tmp_path / "github_env"
    env = {"PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "GITHUB_ENV": str(github_env)}

    result = run_bash(step(workflow, job, "Wait for the PDP")["run"], env, tmp_path)

    assert result.returncode == 0, result.stdout + result.stderr
    recorded = github_env.read_text(encoding="utf-8")
    assert re.fullmatch(r"PDP_HEALTHY_AT=\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ\n", recorded)


def test_it_reads_the_log_from_when_the_pdp_became_healthy(log_step: LogStep) -> None:
    log_step.run("policy bundle fetched\n")

    assert log_step.docker_calls() == [f"logs --since {HEALTHY_AT} permit-pdp"]


def test_with_no_healthy_time_it_reads_the_whole_log(log_step: LogStep) -> None:
    # The PDP never became healthy, so the log says why from its start.
    log_step.run("policy bundle fetched\n", healthy_at="")

    assert log_step.docker_calls() == ["logs permit-pdp"]


def test_it_scrubs_credentials_from_the_job_log_and_the_file(log_step: LogStep) -> None:
    jwt = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJwZHAifQ.c2lnbmF0dXJl"
    pdp_log = (
        f"starting with api key {ENV_API_KEY}\n"
        "another key permit_key_SomeOtherKey9 seen\n"
        f"opal client token {jwt}\n"
        "header Authorization: Bearer sometoken123\n"
        "data update arrived\n"
    )

    stdout = log_step.run(pdp_log)

    written = log_step.log.read_text(encoding="utf-8")
    for text in (stdout, written):
        assert ENV_API_KEY not in text
        assert "SomeOtherKey9" not in text
        assert jwt not in text
        assert "sometoken123" not in text
        assert "data update arrived" in text
    assert written.splitlines() == [
        "starting with api key ***",
        "another key permit_key_*** seen",
        "opal client token ***",
        "header Authorization: Bearer ***",
        "data update arrived",
    ]


def test_it_drops_health_checks_and_repeats_of_the_horizon_failure(log_step: LogStep) -> None:
    pdp_log = (
        "Health check failed: horizon is not ready\n"
        '"GET /health HTTP/1.1" 200\n'
        "policy bundle fetched\n"
        "Health check failed: horizon is not ready\n"
        '"GET /healthy HTTP/1.1" 503\n'
    )

    log_step.run(pdp_log)

    assert log_step.log.read_text(encoding="utf-8").splitlines() == [
        "Health check failed: horizon is not ready",
        "policy bundle fetched",
    ]


def test_a_log_over_1_mib_shows_its_ends_and_keeps_all_of_it_in_the_file(
    log_step: LogStep,
) -> None:
    pdp_log = "first line\n" + ("y" * 99 + "\n") * 15000 + "last line\n"

    stdout = log_step.run(pdp_log)

    assert log_step.log.read_text(encoding="utf-8") == pdp_log
    cut = len(pdp_log) - 2 * HALF
    assert f"[... {cut} bytes cut; the uploaded PDP log has them ...]" in stdout
    assert stdout.count("first line") == 1
    assert stdout.count("last line") == 1
    assert len(stdout) < 2 * HALF + 1000


STOP_COMMANDS = re.compile(r"::stop-commands::([0-9a-f]{32})")


def test_the_job_log_prints_the_pdp_log_with_workflow_commands_stopped(
    log_step: LogStep,
) -> None:
    # A line of the PDP's own text that reads as a workflow command must not run as one.
    pdp_log = "policy bundle fetched\n::add-mask::hidden\n::error::planted\nno newline at the end"

    stdout = log_step.run(pdp_log)

    lines = stdout.splitlines()
    starts = [match for match in map(STOP_COMMANDS.fullmatch, lines) if match]
    assert len(starts) == 1, stdout
    start = lines.index(starts[0][0])
    # The log written to the file always ends in a newline, so the token gets a line
    # of its own.
    end = lines.index(f"::{starts[0][1]}::")
    assert lines[start + 1 : end] == [
        "policy bundle fetched",
        "::add-mask::hidden",
        "::error::planted",
        "no newline at the end",
    ]
    assert not [line for line in lines[end + 1 :] if line.startswith("::")]


def test_each_run_stops_workflow_commands_with_a_new_token(log_step: LogStep) -> None:
    first = STOP_COMMANDS.search(log_step.run("one\n"))
    second = STOP_COMMANDS.search(log_step.run("two\n"))

    assert first
    assert second
    assert first[1] != second[1]


def test_a_missing_container_leaves_dockers_message_without_failing(log_step: LogStep) -> None:
    log_step.run(None)

    assert "No such container: permit-pdp" in log_step.log.read_text(encoding="utf-8")


# --- starting the PDP -------------------------------------------------------------


@pytest.mark.parametrize("job", JOBS)
def test_the_pdp_gets_the_key_from_the_environment_not_the_command_line(
    workflow: dict[str, Any], job: str, tmp_path: Path
) -> None:
    start = step(workflow, job, "Start the PDP")
    assert set(start["env"]) == {"PDP_API_KEY", "PDP_IMAGE"}
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    docker = bin_dir / "docker"
    docker.write_text(f"#!{sys.executable}\n{FAKE_DOCKER}", encoding="utf-8")
    docker.chmod(0o755)
    output = tmp_path / "docker-output"
    output.write_text("container-id\n", encoding="utf-8")
    docker_log = tmp_path / "docker.log"
    env_log = tmp_path / "docker-env.log"
    env = {
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "PDP_API_KEY": ENV_API_KEY,
        "PDP_IMAGE": "permitio/pdp-v2:1.2.3",
        "FAKE_DOCKER_OUTPUT": str(output),
        "DOCKER_LOG": str(docker_log),
        "DOCKER_ENV_LOG": str(env_log),
    }

    result = run_bash(start["run"], env, tmp_path)

    assert result.returncode == 0, result.stdout + result.stderr
    calls = docker_log.read_text(encoding="utf-8").splitlines()
    run = [call for call in calls if call.startswith("run ")]
    assert len(run) == 1, calls
    assert "-e PDP_API_KEY " in run[0]
    assert ENV_API_KEY not in docker_log.read_text(encoding="utf-8")
    assert ENV_API_KEY in env_log.read_text(encoding="utf-8").splitlines()
