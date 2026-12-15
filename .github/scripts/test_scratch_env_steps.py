"""Tests for the scratch-environment steps in .github/workflows/test.yml.

The `pytest` lanes and both legs of `e2e-unpinned-pdp` each create a scratch Permit
environment, read its API key, and delete it in a last step that runs whatever
happened before it. These tests read each of those steps and its `env:` from test.yml
with yq (mikefarah v4) and run its bash as GitHub runs a step with no `shell:`
(`bash -e`), with a stand-in for curl on PATH that answers with a chosen HTTP status
and body, or fails as a timeout does, and records each request, its arguments and the
headers it read from stdin. The project API key must reach curl only through stdin,
never on its command line. The pydantic 2 lane also deletes, in its last step, the two
environments the environment-copy test makes, which a cancel can leave behind. The last
tests check that every curl in every workflow has a time limit and that no curl or docker
command line carries a secret.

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
PROJECT_API_KEY = "permit_key_TheProjectKeyOfTheCiProject"
LEAKED = "::warning title=Scratch env leaked::"

# Answers like curl: the body (CURL_BODY, or {}) goes to stdout or to -o's file, -w's
# %{http_code} to stdout after it, and -f turns a status of 400 or more into exit 22.
# `-H @-` reads header lines from stdin. CURL_EXIT set stands for a transfer that got no
# response (28 is a timeout), which curl reports as status 000. Each call appends its
# method and URL to CURL_LOG, and its arguments and headers, as JSON, to CURL_CALLS.
FAKE_CURL = """\
import json
import os
import sys

args = sys.argv[1:]
method, url, out, write_out, fail, headers = "GET", None, None, "", False, []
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
    elif arg == "-H":
        i += 1
        if args[i] == "@-":
            headers.extend(line.rstrip("\\r\\n") for line in sys.stdin if line.strip())
        else:
            headers.append(args[i])
    elif arg in ("-d", "--max-time", "--retry"):
        i += 1
    elif arg == "--fail" or (arg[:1] == "-" and arg[1:2] != "-" and "f" in arg):
        fail = True
    elif arg.startswith("http"):
        url = arg
    i += 1
with open(os.environ["CURL_LOG"], "a", encoding="utf-8") as log:
    log.write(f"{method} {url}\\n")
with open(os.environ["CURL_CALLS"], "a", encoding="utf-8") as calls:
    calls.write(json.dumps({"argv": args, "headers": headers}) + "\\n")
code = int(os.environ.get("CURL_EXIT", "0"))
status = "000" if code else os.environ["CURL_STATUS"]
if not code:
    body = os.environ.get("CURL_BODY", "{}")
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


def find_step(workflow: dict[str, Any], job: str, name: str) -> dict[str, Any]:
    steps = [step for step in workflow["jobs"][job]["steps"] if step.get("name") == name]
    assert len(steps) == 1, f"expected one step named {name!r} in job {job!r}"
    step: dict[str, Any] = steps[0]
    assert "shell" not in step, "the tests run the step as GitHub's default shell does"
    return step


@pytest.fixture(params=DELETE_STEPS, ids=[job for job, _ in DELETE_STEPS])
def delete_step(request: pytest.FixtureRequest, workflow: dict[str, Any]) -> dict[str, Any]:
    job, name = request.param
    return find_step(workflow, job, name)


class StepWithCurl:
    """Runs a step against the stand-in curl and keeps what it requested."""

    def __init__(self, step: dict[str, Any], tmp_path: Path) -> None:
        self.step = step
        self.tmp_path = tmp_path
        self.log = tmp_path / "curl.log"
        self.calls_log = tmp_path / "curl-calls.jsonl"
        self.github_env = tmp_path / "github_env"
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        curl = bin_dir / "curl"
        curl.write_text(f"#!{sys.executable}\n{FAKE_CURL}", encoding="utf-8")
        curl.chmod(0o755)
        self.path = f"{bin_dir}{os.pathsep}{os.environ['PATH']}"

    def run_with(
        self, env: dict[str, str], *, status: str, body: str = "{}", curl_exit: int = 0
    ) -> subprocess.CompletedProcess[str]:
        script = self.tmp_path / "step.sh"
        script.write_text(self.step["run"], encoding="utf-8")
        # The step's own env: names what it reads; the values stand in for its expressions.
        assert set(self.step["env"]) == set(env)
        full_env = {
            **env,
            "PATH": self.path,
            "GITHUB_ENV": str(self.github_env),
            "CURL_LOG": str(self.log),
            "CURL_CALLS": str(self.calls_log),
            "CURL_STATUS": status,
            "CURL_BODY": body,
        }
        if curl_exit:
            full_env["CURL_EXIT"] = str(curl_exit)
        return subprocess.run(  # noqa: S603 - bash runs the workflow's own step script
            [tool("bash"), "--noprofile", "--norc", "-e", str(script)],
            env=full_env,
            cwd=self.tmp_path,
            capture_output=True,
            text=True,
            check=False,
        )

    def requests(self) -> list[str]:
        if not self.log.exists():
            return []
        return self.log.read_text(encoding="utf-8").splitlines()

    def calls(self) -> list[dict[str, list[str]]]:
        if not self.calls_log.exists():
            return []
        lines = self.calls_log.read_text(encoding="utf-8").splitlines()
        return [json.loads(line) for line in lines]

    def exported(self) -> dict[str, str]:
        """What the step wrote to $GITHUB_ENV."""
        if not self.github_env.exists():
            return {}
        lines = self.github_env.read_text(encoding="utf-8").splitlines()
        return dict(line.split("=", 1) for line in lines)


class Cleanup(StepWithCurl):
    """Runs a delete step against the stand-in curl."""

    def run(
        self, *, env_id: str, env_key: str, status: str = "204", curl_exit: int = 0
    ) -> subprocess.CompletedProcess[str]:
        env = {
            "PROJECT_ID": PROJECT_ID,
            "ENV_ID": env_id,
            "ENV_KEY": env_key,
            "PROJECT_API_KEY": PROJECT_API_KEY,
        }
        return self.run_with(env, status=status, curl_exit=curl_exit)


@pytest.fixture
def cleanup(delete_step: dict[str, Any], tmp_path: Path) -> Cleanup:
    return Cleanup(delete_step, tmp_path)


def assert_key_only_on_stdin(step: StepWithCurl) -> None:
    """Every request sent the project key in a header curl read from stdin, never in argv."""
    calls = step.calls()
    assert calls, "the step sent no request"
    for call in calls:
        assert f"Authorization: Bearer {PROJECT_API_KEY}" in call["headers"]
        assert not [arg for arg in call["argv"] if PROJECT_API_KEY in arg], call["argv"]
        assert "@-" in call["argv"]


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


@pytest.mark.parametrize("env_id", [ENV_ID, ""])
def test_the_delete_reads_the_project_key_from_stdin(cleanup: Cleanup, env_id: str) -> None:
    result = cleanup.run(env_id=env_id, env_key=ENV_KEY)

    assert result.returncode == 0, result.stdout + result.stderr
    assert_key_only_on_stdin(cleanup)


# --- creating the environment and reading its key -------------------------------

CREATE_STEPS = [
    (
        "pytest",
        "Creation env ${{ env.ENV_NAME }}-${{ github.run_id }}-${{ matrix.pydantic-version }}",
    ),
    ("e2e-unpinned-pdp", "Create the scratch environment"),
]
FETCH_STEPS = [
    ("pytest", "Fetch API_KEY of ${{ env.ENV_KEY }}"),
    ("e2e-unpinned-pdp", "Fetch the scratch environment's API key"),
]
ENV_API_KEY = "permit_key_TheScratchEnvironmentKey"


def run_create(step: StepWithCurl, body: str) -> subprocess.CompletedProcess[str]:
    suffix = next(name for name in step.step["env"] if name.endswith("_SUFFIX"))
    env = {
        "PROJECT_ID": PROJECT_ID,
        "ENV_NAME": "python-sdk-ci",
        "RUN_ID": "123",
        "RUN_ATTEMPT": "1",
        suffix: "v2",
        "PROJECT_API_KEY": PROJECT_API_KEY,
    }
    return step.run_with(env, status="200", body=body)


def run_fetch(step: StepWithCurl, body: str) -> subprocess.CompletedProcess[str]:
    env = {"PROJECT_ID": PROJECT_ID, "ENV_ID": ENV_ID, "PROJECT_API_KEY": PROJECT_API_KEY}
    return step.run_with(env, status="200", body=body)


@pytest.fixture(params=CREATE_STEPS, ids=[job for job, _ in CREATE_STEPS])
def create(
    request: pytest.FixtureRequest, workflow: dict[str, Any], tmp_path: Path
) -> StepWithCurl:
    job, name = request.param
    return StepWithCurl(find_step(workflow, job, name), tmp_path)


@pytest.fixture(params=FETCH_STEPS, ids=[job for job, _ in FETCH_STEPS])
def fetch(request: pytest.FixtureRequest, workflow: dict[str, Any], tmp_path: Path) -> StepWithCurl:
    job, name = request.param
    return StepWithCurl(find_step(workflow, job, name), tmp_path)


def test_create_records_the_key_and_the_id_and_sends_the_project_key_on_stdin(
    create: StepWithCurl,
) -> None:
    result = run_create(create, json.dumps({"id": ENV_ID}))

    assert result.returncode == 0, result.stdout + result.stderr
    assert create.requests() == [f"POST {ENVS_URL}"]
    assert create.exported() == {"ENV_KEY": "python-sdk-ci-123-1-v2", "ENV_ID": ENV_ID}
    assert_key_only_on_stdin(create)


@pytest.mark.parametrize("body", ["{}", '{"id": null}', "not json"])
def test_create_fails_without_an_id_having_recorded_the_key(
    create: StepWithCurl, body: str
) -> None:
    # The key comes first, so the delete step can still find what the POST created.
    result = run_create(create, body)

    assert result.returncode != 0
    assert create.exported() == {"ENV_KEY": "python-sdk-ci-123-1-v2"}


def test_fetch_masks_and_exports_the_environment_key_and_sends_the_project_key_on_stdin(
    fetch: StepWithCurl,
) -> None:
    result = run_fetch(fetch, json.dumps({"secret": ENV_API_KEY}))

    assert result.returncode == 0, result.stdout + result.stderr
    assert fetch.requests() == [f"GET https://api.permit.io/v2/api-key/{PROJECT_ID}/{ENV_ID}"]
    assert result.stdout.splitlines() == [f"::add-mask::{ENV_API_KEY}"]
    assert fetch.exported() == {"ENV_API_KEY": ENV_API_KEY}
    assert_key_only_on_stdin(fetch)


@pytest.mark.parametrize("body", ["{}", '{"secret": null}'])
def test_fetch_fails_without_a_key(fetch: StepWithCurl, body: str) -> None:
    result = run_fetch(fetch, body)

    assert result.returncode == 1
    assert "::error title=API key fetch failed::" in result.stdout
    assert fetch.exported() == {}


# --- finding the CI project from the key ---------------------------------------

FIND_STEP = "Find the CI project"
SCOPE_URL = "https://api.permit.io/v2/api-key/scope"
ORG_UUID = "11111111-2222-3333-4444-555555555555"
PROJECT_UUID = "0123abcd-4567-89ab-cdef-0123456789ab"
ENV_UUID = "fedcba98-7654-3210-fedc-ba9876543210"
SECRET_NAME = "PERMITIO_SDK_CI_PROJECT_API_KEY"  # noqa: S105 - the secret's name, not its value


def run_find(
    step: StepWithCurl, body: str, status: str = "200"
) -> subprocess.CompletedProcess[str]:
    env = {"PROJECT_API_KEY": PROJECT_API_KEY, "SECRET": SECRET_NAME}
    return step.run_with(env, status=status, body=body)


@pytest.fixture(params=["pytest", "e2e-unpinned-pdp"])
def find(request: pytest.FixtureRequest, workflow: dict[str, Any], tmp_path: Path) -> StepWithCurl:
    return StepWithCurl(find_step(workflow, request.param, FIND_STEP), tmp_path)


@pytest.mark.parametrize(("job", "create_name"), CREATE_STEPS)
def test_the_project_is_found_before_the_environment_is_created(
    workflow: dict[str, Any], job: str, create_name: str
) -> None:
    steps = workflow["jobs"][job]["steps"]
    found = find_step(workflow, job, FIND_STEP)
    create = find_step(workflow, job, create_name)
    assert steps.index(found) < steps.index(create)
    assert found.get("if") == create.get("if")
    assert found["env"] == {
        "PROJECT_API_KEY": f"${{{{ secrets.{SECRET_NAME} }}}}",
        "SECRET": SECRET_NAME,
    }
    assert "PROJECT_ID" not in workflow.get("env", {})


def test_find_masks_and_exports_the_project_of_a_project_key(find: StepWithCurl) -> None:
    scope = {"organization_id": ORG_UUID, "project_id": PROJECT_UUID, "environment_id": None}
    result = run_find(find, json.dumps(scope))

    assert result.returncode == 0, result.stdout + result.stderr
    assert find.requests() == [f"GET {SCOPE_URL}"]
    assert result.stdout.splitlines() == [
        f"::add-mask::{PROJECT_UUID}",
        f"::add-mask::{PROJECT_UUID.replace('-', '')}",
    ]
    assert find.exported() == {"PROJECT_ID": PROJECT_UUID}
    assert_key_only_on_stdin(find)


@pytest.mark.parametrize(
    "scope",
    [
        {"organization_id": ORG_UUID, "project_id": PROJECT_UUID, "environment_id": ENV_UUID},
        {"organization_id": ORG_UUID, "project_id": None, "environment_id": None},
        {"organization_id": ORG_UUID},
        {"organization_id": ORG_UUID, "project_id": "not-a-uuid", "environment_id": None},
        {"organization_id": ORG_UUID, "project_id": 7, "environment_id": None},
        [PROJECT_UUID],
        "not json",
    ],
    ids=["environment", "organization", "no-project", "bad-id", "number", "list", "not-json"],
)
def test_find_fails_on_a_key_that_is_not_a_projects(find: StepWithCurl, scope: object) -> None:
    body = scope if isinstance(scope, str) else json.dumps(scope)
    result = run_find(find, body)

    assert result.returncode == 1
    assert result.stdout.splitlines() == [
        f"::error title=Not a project key::{SECRET_NAME} is not a project-level key."
    ]
    assert find.exported() == {}


@pytest.mark.parametrize("status", ["401", "500"])
def test_find_fails_when_the_api_gives_no_scope(find: StepWithCurl, status: str) -> None:
    result = run_find(find, "{}", status=status)

    assert result.returncode == 1
    assert result.stdout.splitlines() == [
        f"::error title=CI project not found::The API gave no scope for {SECRET_NAME}."
    ]
    assert find.exported() == {}


# --- the environment-copy test's environments ----------------------------------

COPY_STEP = "Environment copy test (project-level key)"
COPY_CLEANUP_STEP = "Delete the environment-copy test's environments"
COPY_ENV_PREFIX = "python-sdk-ci-123-1-copy"
COPY_ENVS = [f"{COPY_ENV_PREFIX}-source", f"{COPY_ENV_PREFIX}-target"]
COPY_LANE = "matrix.dependency-group == 'pydantic-v2'"


class CopyCleanup(StepWithCurl):
    """Runs the step that deletes the environment-copy test's environments."""

    def run(
        self, *, prefix: str, status: str = "204", curl_exit: int = 0
    ) -> subprocess.CompletedProcess[str]:
        env = {
            "PROJECT_ID": PROJECT_ID,
            "COPY_ENV_PREFIX": prefix,
            "PROJECT_API_KEY": PROJECT_API_KEY,
        }
        return self.run_with(env, status=status, curl_exit=curl_exit)


@pytest.fixture
def copy_cleanup(workflow: dict[str, Any], tmp_path: Path) -> CopyCleanup:
    return CopyCleanup(find_step(workflow, "pytest", COPY_CLEANUP_STEP), tmp_path)


def test_the_copy_cleanup_runs_after_a_cancel_in_the_copy_steps_lane(
    workflow: dict[str, Any],
) -> None:
    copy = find_step(workflow, "pytest", COPY_STEP)
    cleanup = find_step(workflow, "pytest", COPY_CLEANUP_STEP)
    # The copy step's lane, whatever happened before. No RUN_E2E, as for every cleanup
    # step: on a Dependabot pull request the copy step never starts and records no prefix.
    assert copy["if"] == f"env.RUN_E2E == 'true' && {COPY_LANE}"
    assert cleanup["if"] == f"always() && {COPY_LANE}"
    assert cleanup["env"]["COPY_ENV_PREFIX"] == "${{ env.COPY_ENV_PREFIX }}"
    assert cleanup["env"]["PROJECT_API_KEY"] == "${{ secrets.PERMITIO_SDK_CI_PROJECT_API_KEY }}"
    # Last in the job, so a copy in flight when the run was cancelled has the most time
    # to land before its target is deleted.
    assert workflow["jobs"]["pytest"]["steps"][-1] == cleanup


def test_with_no_prefix_the_copy_cleanup_sends_nothing(copy_cleanup: CopyCleanup) -> None:
    # The copy step never started: another lane, a Dependabot pull request, or an
    # earlier step failed.
    result = copy_cleanup.run(prefix="")

    assert result.returncode == 0, result.stdout + result.stderr
    assert copy_cleanup.requests() == []
    assert "::warning" not in result.stdout


def test_the_copy_cleanup_deletes_both_environments_by_key(copy_cleanup: CopyCleanup) -> None:
    result = copy_cleanup.run(prefix=COPY_ENV_PREFIX)

    assert result.returncode == 0, result.stdout + result.stderr
    assert copy_cleanup.requests() == [f"DELETE {ENVS_URL}/{key}" for key in COPY_ENVS]
    assert "::warning" not in result.stdout
    assert_key_only_on_stdin(copy_cleanup)


def test_a_404_means_the_copy_test_left_nothing(copy_cleanup: CopyCleanup) -> None:
    # The test deleted both as it ended, or never made them.
    result = copy_cleanup.run(prefix=COPY_ENV_PREFIX, status="404")

    assert result.returncode == 0, result.stdout + result.stderr
    assert copy_cleanup.requests() == [f"DELETE {ENVS_URL}/{key}" for key in COPY_ENVS]
    assert "::warning" not in result.stdout
    for key in COPY_ENVS:
        assert f"{key} does not exist" in result.stdout


@pytest.mark.parametrize("status", ["500", "401", "403"])
def test_a_failed_copy_cleanup_warns_of_each_leak_without_failing_the_job(
    copy_cleanup: CopyCleanup, status: str
) -> None:
    result = copy_cleanup.run(prefix=COPY_ENV_PREFIX, status=status)

    assert result.returncode == 0, result.stdout + result.stderr
    warnings = [line for line in result.stdout.splitlines() if line.startswith(LEAKED)]
    assert len(warnings) == len(COPY_ENVS)
    for warning, key in zip(warnings, COPY_ENVS, strict=True):
        assert key in warning
        assert f"HTTP {status}" in warning


def test_a_copy_cleanup_that_gets_no_answer_warns_without_failing_the_job(
    copy_cleanup: CopyCleanup,
) -> None:
    result = copy_cleanup.run(prefix=COPY_ENV_PREFIX, curl_exit=28)

    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.count(LEAKED) == len(COPY_ENVS)
    assert_key_only_on_stdin(copy_cleanup)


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


# --- no secret on a command line ------------------------------------------------

# The variables the workflows hold secrets in. A process's command line is readable by
# every other process on the runner, and shows in error messages and traces.
SECRET_VARIABLE = re.compile(
    r"\$\{?(PROJECT_API_KEY|ENV_API_KEY|PDP_API_KEY|ORG_PDP_API_KEY|PROJECT_PDP_API_KEY"
    r"|SLACK_WEBHOOK_URL|SECURITY_SLACK_WEBHOOK_URL|GITHUB_TOKEN|GH_TOKEN)\b"
)
DOCKER = re.compile(r"(?<![\w-])docker(?![\w-])")


def commands(script: str, program: re.Pattern[str]) -> list[str]:
    """Each command line of a bash script that runs `program`, continuations joined."""
    joined = re.sub(r"\\\n", " ", script)
    return [
        line.strip()
        for line in joined.splitlines()
        if not line.lstrip().startswith("#") and program.search(line)
    ]


def test_no_curl_or_docker_command_line_holds_a_secret() -> None:
    checked: list[str] = []
    for path in sorted(WORKFLOWS.glob("*.yml")):
        for job_id, job in read_workflow(path)["jobs"].items():
            for step in job.get("steps", []):
                run = str(step.get("run", ""))
                for command in [*commands(run, CURL), *commands(run, DOCKER)]:
                    where = f"{path.name}: {job_id}: {step.get('name')}"
                    assert not SECRET_VARIABLE.search(command), f"{where}: {command}"
                    checked.append(command)
    # The scratch environment's create, fetch and delete in two jobs, and the PDP starts.
    assert len(checked) >= 8, checked


@pytest.mark.parametrize(
    "command",
    [
        'curl -H "Authorization: Bearer ${PROJECT_API_KEY}" https://a',
        'docker run -e PDP_API_KEY="$ENV_API_KEY" image',
        "curl --max-time 5 https://hooks.example/$SLACK_WEBHOOK_URL",
    ],
)
def test_the_secret_check_finds_a_secret_on_a_command_line(command: str) -> None:
    assert SECRET_VARIABLE.search(command)


def test_the_secret_check_passes_a_variable_docker_reads_from_the_environment() -> None:
    assert not SECRET_VARIABLE.search("docker run -d -e PDP_API_KEY -e PDP_DEBUG=true image")
