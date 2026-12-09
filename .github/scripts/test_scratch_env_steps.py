"""Tests for the scratch-environment cleanup in .github/workflows/test.yml.

The `pytest` lanes and both legs of `e2e-unpinned-pdp` each create a scratch Permit
environment and delete it in a last step that runs whatever happened before it.
These tests read each delete step and its `env:` from test.yml with yq (mikefarah
v4) and run its bash as GitHub runs a step with no `shell:` (`bash -e`), with a
stand-in for curl on PATH that answers with a chosen HTTP status, or fails as a
timeout does, and records each request. The last test checks that every curl in
every workflow has a time limit.

Run with:
uv run --only-dev pytest -c .github/scripts/pytest.ini .github/scripts/test_scratch_env_steps.py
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
WORKFLOWS = REPO_ROOT / ".github" / "workflows"
DELETE_STEPS = [
    ("pytest", "Delete env ${{ env.ENV_KEY }}"),
    ("e2e-unpinned-pdp", "Delete the scratch environment"),
]
PROJECT_ID = "project-id"
ENV_ID = "0123456789abcdef0123456789abcdef"
ENV_KEY = "python-sdk-ci-123-1-pdp-latest"
ENVS_URL = f"https://api.permit.io/v2/projects/{PROJECT_ID}/envs"
LEAKED = "::warning title=Scratch env leaked::"

# Answers like curl: the body goes to stdout or to -o's file, -w's %{http_code} to
# stdout after it, and -f turns a status of 400 or more into exit 22. CURL_EXIT set
# stands for a transfer that got no response (28 is a timeout), which curl reports
# as status 000. Each call appends its method and URL to CURL_LOG.
FAKE_CURL = """\
import os
import sys

args = sys.argv[1:]
method, url, out, write_out, fail = "GET", None, None, "", False
i = 0
while i < len(args):
    arg = args[i]
    if arg == "-X":
        i += 1
        method = args[i]
    elif arg == "-o":
        i += 1
        out = args[i]
    elif arg == "-w":
        i += 1
        write_out = args[i]
    elif arg in ("-H", "-d", "--max-time", "--retry"):
        i += 1
    elif arg == "--fail" or (arg[:1] == "-" and arg[1:2] != "-" and "f" in arg):
        fail = True
    elif arg.startswith("http"):
        url = arg
    i += 1
with open(os.environ["CURL_LOG"], "a", encoding="utf-8") as log:
    log.write(f"{method} {url}\\n")
code = int(os.environ.get("CURL_EXIT", "0"))
status = "000" if code else os.environ["CURL_STATUS"]
if not code:
    body = "{}"
    if out is None:
        sys.stdout.write(body)
    elif out != "/dev/null":
        with open(out, "w", encoding="utf-8") as file:
            file.write(body)
sys.stdout.write(write_out.replace("%{http_code}", status))
if code:
    sys.stderr.write(f"curl: ({code}) Operation timed out\\n")
    sys.exit(code)
if fail and int(status) >= 400:
    sys.stderr.write(f"curl: (22) The requested URL returned error: {status}\\n")
    sys.exit(22)
"""


def tool(name: str) -> str:
    path = shutil.which(name)
    if path is None:
        pytest.fail(f"{name} is not on PATH; these tests run the workflow's bash, which needs it")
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


@pytest.fixture(scope="module")
def workflow() -> dict[str, Any]:
    return read_workflow(WORKFLOWS / "test.yml")


@pytest.fixture(params=DELETE_STEPS, ids=[job for job, _ in DELETE_STEPS])
def delete_step(request: pytest.FixtureRequest, workflow: dict[str, Any]) -> dict[str, Any]:
    job, name = request.param
    steps = [step for step in workflow["jobs"][job]["steps"] if step.get("name") == name]
    assert len(steps) == 1, f"expected one step named {name!r} in job {job!r}"
    step: dict[str, Any] = steps[0]
    return step


class Cleanup:
    """Runs a delete step against the stand-in curl and keeps what it requested."""

    def __init__(self, step: dict[str, Any], tmp_path: Path) -> None:
        self.step = step
        self.tmp_path = tmp_path
        self.log = tmp_path / "curl.log"
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        curl = bin_dir / "curl"
        curl.write_text(f"#!{sys.executable}\n{FAKE_CURL}", encoding="utf-8")
        curl.chmod(0o755)
        self.path = f"{bin_dir}{os.pathsep}{os.environ['PATH']}"

    def run(
        self, *, env_id: str, env_key: str, status: str = "204", curl_exit: int = 0
    ) -> subprocess.CompletedProcess[str]:
        assert "shell" not in self.step, "the tests run the step as GitHub's default shell does"
        script = self.tmp_path / "step.sh"
        script.write_text(self.step["run"], encoding="utf-8")
        # The step's own env: names what it reads; the values stand in for its expressions.
        assert set(self.step["env"]) == {"PROJECT_ID", "ENV_ID", "ENV_KEY", "PROJECT_API_KEY"}
        env = {
            "PATH": self.path,
            "PROJECT_ID": PROJECT_ID,
            "ENV_ID": env_id,
            "ENV_KEY": env_key,
            "PROJECT_API_KEY": "project-api-key",
            "CURL_LOG": str(self.log),
            "CURL_STATUS": status,
        }
        if curl_exit:
            env["CURL_EXIT"] = str(curl_exit)
        return subprocess.run(  # noqa: S603 - bash runs the workflow's own step script
            [tool("bash"), "--noprofile", "--norc", "-e", str(script)],
            env=env,
            cwd=self.tmp_path,
            capture_output=True,
            text=True,
            check=False,
        )

    def requests(self) -> list[str]:
        if not self.log.exists():
            return []
        return self.log.read_text(encoding="utf-8").splitlines()


@pytest.fixture
def cleanup(delete_step: dict[str, Any], tmp_path: Path) -> Cleanup:
    return Cleanup(delete_step, tmp_path)


def test_it_deletes_the_environment_by_the_recorded_id(cleanup: Cleanup) -> None:
    result = cleanup.run(env_id=ENV_ID, env_key=ENV_KEY)

    assert result.returncode == 0, result.stdout + result.stderr
    assert cleanup.requests() == [f"DELETE {ENVS_URL}/{ENV_ID}"]
    assert "::warning" not in result.stdout


@pytest.mark.parametrize("env_id", ["", "null"])
def test_with_no_recorded_id_it_deletes_by_the_key(cleanup: Cleanup, env_id: str) -> None:
    # The create step records the key before its POST and the id after it. A POST
    # the API carried out but whose answer never came back (a dropped connection, a
    # cancelled job) leaves an environment that only the key can find.
    result = cleanup.run(env_id=env_id, env_key=ENV_KEY)

    assert result.returncode == 0, result.stdout + result.stderr
    assert cleanup.requests() == [f"DELETE {ENVS_URL}/{ENV_KEY}"]
    assert "::warning" not in result.stdout


def test_a_404_for_the_key_means_there_was_nothing_to_delete(cleanup: Cleanup) -> None:
    result = cleanup.run(env_id="", env_key=ENV_KEY, status="404")

    assert result.returncode == 0, result.stdout + result.stderr
    assert cleanup.requests() == [f"DELETE {ENVS_URL}/{ENV_KEY}"]
    assert "::warning" not in result.stdout
    assert f"{ENV_KEY} was never created" in result.stdout


@pytest.mark.parametrize(
    ("env_id", "status", "named"),
    [
        (ENV_ID, "500", ENV_ID),
        (ENV_ID, "404", ENV_ID),
        (ENV_ID, "401", ENV_ID),
        ("", "500", ENV_KEY),
        ("", "403", ENV_KEY),
    ],
)
def test_a_failed_delete_warns_of_a_leak_without_failing_the_job(
    cleanup: Cleanup, env_id: str, status: str, named: str
) -> None:
    # A 404 for an id the create step recorded is a wrong URL, not a missing
    # environment, so it warns too.
    result = cleanup.run(env_id=env_id, env_key=ENV_KEY, status=status)

    assert result.returncode == 0, result.stdout + result.stderr
    assert LEAKED in result.stdout
    assert named in result.stdout.split(LEAKED, 1)[1]


@pytest.mark.parametrize("env_id", [ENV_ID, ""])
def test_a_delete_that_gets_no_answer_warns_without_failing_the_job(
    cleanup: Cleanup, env_id: str
) -> None:
    result = cleanup.run(env_id=env_id, env_key=ENV_KEY, curl_exit=28)

    assert result.returncode == 0, result.stdout + result.stderr
    assert LEAKED in result.stdout


def test_with_neither_key_nor_id_it_sends_nothing(cleanup: Cleanup) -> None:
    # The job stopped before the create step ran, so there is nothing to delete.
    result = cleanup.run(env_id="", env_key="")

    assert result.returncode == 0, result.stdout + result.stderr
    assert cleanup.requests() == []
    assert "::warning" not in result.stdout


# --- every curl in every workflow has a time limit ------------------------------

CURL = re.compile(r"(?<![\w-])curl(?![\w-])")
TIME_LIMIT = re.compile(r"(?<!\S)(--max-time|-m)(\s|=)")


def curl_commands(script: str) -> list[str]:
    """Each command line of a bash script that runs curl, with its continuations joined."""
    joined = re.sub(r"\\\n", " ", script)
    return [
        line.strip()
        for line in joined.splitlines()
        if not line.lstrip().startswith("#") and CURL.search(line)
    ]


def test_every_curl_in_the_workflows_has_a_time_limit() -> None:
    # With none, a call that hangs holds its job until the job's timeout.
    commands: list[str] = []
    for path in sorted(WORKFLOWS.glob("*.yml")):
        for job_id, job in read_workflow(path)["jobs"].items():
            for step in job.get("steps", []):
                for command in curl_commands(str(step.get("run", ""))):
                    where = f"{path.name}: {job_id}: {step.get('name')}"
                    assert TIME_LIMIT.search(command), f"{where} runs curl with no --max-time"
                    commands.append(command)
    # At least create, fetch and delete in `pytest` and `e2e-unpinned-pdp`, and their
    # PDP health probes.
    assert len(commands) >= 8, commands


def test_curl_commands_finds_continued_lines_and_skips_comments() -> None:
    script = "# curl in a comment\nx=$(curl -sS \\\n  --max-time 5 https://a)\necho curly\n"

    assert curl_commands(script) == ["x=$(curl -sS    --max-time 5 https://a)"]
