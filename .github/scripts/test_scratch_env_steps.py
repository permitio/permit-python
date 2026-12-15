"""Tests for the scratch-environment steps in .github/workflows/test.yml, and the sweep.

The `pytest` job and both legs of `e2e-unpinned-pdp` each create a scratch Permit
environment, read its API key, and delete it in a last step that runs whatever
happened before it. These tests read each of those steps and its `env:` from test.yml
with yq (mikefarah v4) and run its bash as GitHub runs a step with no `shell:`
(`bash -e`), with stand-ins on PATH: a curl that answers with a chosen HTTP status and
body, or fails as a timeout does, and records each request, its arguments and the
headers it read from stdin; and a python3 that records the arguments and key it was
given and exits with a chosen code. The project API key must reach curl only through
stdin, and scratch_envs.py only through its environment, never on a command line. The
delete steps run scratch_envs.py, which test_scratch_envs.py tests against a stand-in
API; here, the arguments a step gives it are read with the script's own parser. The
`pytest` job also deletes, in its last step, the two environments the
environment-copy test makes, which a cancel can leave behind. The sweep tests read
scratch-env-sweep.yml: when it deletes, which keys and project it works on, and when its
notify job runs scratch-env-sweep-slack.ts and what it hands it (the script's tests check
what it posts). The last tests check that every curl in every workflow has a time limit
and that no curl, docker or scratch_envs.py command line carries a secret.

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
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

if TYPE_CHECKING:
    import argparse

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = REPO_ROOT / ".github" / "workflows"
sys.path.insert(0, str(Path(__file__).parent))

from scratch_envs import (  # noqa: E402 - importable only once sys.path has its directory
    ENV_NAME,
    ENVIRONMENT_SECONDS,
    MIN_AGE_HOURS,
    SCOPE_SECONDS,
    build_parser,
    is_ci_key,
)

DELETE_STEPS = [
    ("pytest", "Delete env ${{ env.ENV_KEY }}"),
    ("e2e-unpinned-pdp", "Delete the scratch environment"),
]
PROJECT_ID = "project-id"
ENV_ID = "0123456789abcdef0123456789abcdef"
ERROR_ID = "4bc7f64d88b4422f984ee01537e07e05"
ENV_KEY = "python-sdk-ci-123-1-pdp-latest"
ENVS_URL = f"https://api.permit.io/v2/projects/{PROJECT_ID}/envs"
PROJECT_API_KEY = "permit_key_TheProjectKeyOfTheCiProject"
SCRIPT = ".github/scripts/scratch_envs.py"

# Answers like curl: the body (CURL_BODY, or {}) goes to stdout or to -o's file, -w's
# %{http_code} to stdout after it, and -f turns a status of 400 or more into exit 22.
# `-H @-` reads header lines from stdin. CURL_EXIT set stands for a transfer that got no
# usable response: curl reports status 000 for it (28 is a timeout), except for exit 23,
# which curl 8.5.0 gives with --retry and -o /dev/null before it writes -w's output.
# Each call appends its method and URL to CURL_LOG, and its arguments and headers, as
# JSON, to CURL_CALLS.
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
if code != 23:
    sys.stdout.write(write_out.replace("%{http_code}", status))
if code:
    sys.stderr.write(f"curl: ({code}) the transfer failed\\n")
    sys.exit(code)
if fail and int(status) >= 400:
    sys.stderr.write(f"curl: (22) The requested URL returned error: {status}\\n")
    sys.exit(22)
"""

# Stands in for python3: appends its arguments and the PROJECT_API_KEY it was given, as
# JSON, to PYTHON_CALLS, and exits with the next of PYTHON_EXITS (0 once they run out).
FAKE_PYTHON = """\
import json
import os
import sys

with open(os.environ["PYTHON_CALLS"], "a", encoding="utf-8") as calls:
    call = {"argv": sys.argv[1:], "PROJECT_API_KEY": os.environ.get("PROJECT_API_KEY")}
    calls.write(json.dumps(call) + "\\n")
with open(os.environ["PYTHON_CALLS"], encoding="utf-8") as calls:
    count = len(calls.readlines())
exits = os.environ.get("PYTHON_EXITS", "").split()
sys.exit(int(exits[count - 1]) if count <= len(exits) else 0)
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


@dataclass(frozen=True)
class Stubs:
    """What the stand-ins answer: curl's status, body and exit, and python3's exits."""

    status: str = "200"
    body: str = "{}"
    curl_exit: int = 0
    python_exits: tuple[int, ...] = ()


class Step:
    """Runs a step's bash against stand-ins for curl and python3, and keeps what they got."""

    def __init__(self, step: dict[str, Any], tmp_path: Path) -> None:
        self.step = step
        self.tmp_path = tmp_path
        self.log = tmp_path / "curl.log"
        self.calls_log = tmp_path / "curl-calls.jsonl"
        self.python_log = tmp_path / "python-calls.jsonl"
        self.github_env = tmp_path / "github_env"
        self.summary = tmp_path / "summary.md"
        self.output = tmp_path / "github_output"
        self.tmp_dir = tmp_path / "tmp"
        self.tmp_dir.mkdir(parents=True)
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        for name, source in (("curl", FAKE_CURL), ("python3", FAKE_PYTHON)):
            stand_in = bin_dir / name
            stand_in.write_text(f"#!{sys.executable}\n{source}", encoding="utf-8")
            stand_in.chmod(0o755)
        self.path = f"{bin_dir}{os.pathsep}{os.environ['PATH']}"

    def run_with(
        self,
        env: dict[str, str],
        stubs: Stubs = Stubs(),
        *,
        inherited: dict[str, str] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        """Runs the step with `env` as its own env: and `inherited` from its workflow or job."""
        script = self.tmp_path / "step.sh"
        script.write_text(self.step["run"], encoding="utf-8")
        # The step's own env: names what it reads; the values stand in for its expressions.
        assert set(self.step["env"]) == set(env)
        full_env = {
            **(inherited or {}),
            **env,
            "PATH": self.path,
            "TMPDIR": str(self.tmp_dir),
            "GITHUB_ENV": str(self.github_env),
            "GITHUB_STEP_SUMMARY": str(self.summary),
            "GITHUB_OUTPUT": str(self.output),
            "CURL_LOG": str(self.log),
            "CURL_CALLS": str(self.calls_log),
            "CURL_STATUS": stubs.status,
            "CURL_BODY": stubs.body,
            "PYTHON_CALLS": str(self.python_log),
            "PYTHON_EXITS": " ".join(str(code) for code in stubs.python_exits),
        }
        if stubs.curl_exit:
            full_env["CURL_EXIT"] = str(stubs.curl_exit)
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

    def python_calls(self) -> list[dict[str, Any]]:
        if not self.python_log.exists():
            return []
        lines = self.python_log.read_text(encoding="utf-8").splitlines()
        return [json.loads(line) for line in lines]

    def exported(self) -> dict[str, str]:
        """What the step wrote to $GITHUB_ENV."""
        if not self.github_env.exists():
            return {}
        lines = self.github_env.read_text(encoding="utf-8").splitlines()
        return dict(line.split("=", 1) for line in lines)

    def outputs(self) -> dict[str, str]:
        """What the step wrote to $GITHUB_OUTPUT, one name=value a line."""
        if not self.output.exists():
            return {}
        lines = self.output.read_text(encoding="utf-8").splitlines()
        return dict(line.split("=", 1) for line in lines)

    def temporary_files(self) -> list[str]:
        return sorted(path.name for path in self.tmp_dir.iterdir())


def assert_key_only_on_stdin(step: Step) -> None:
    """Every request sent the project key in a header curl read from stdin, never in argv."""
    calls = step.calls()
    assert calls, "the step sent no request"
    for call in calls:
        assert f"Authorization: Bearer {PROJECT_API_KEY}" in call["headers"]
        assert not [arg for arg in call["argv"] if PROJECT_API_KEY in arg], call["argv"]
        assert "@-" in call["argv"]


def script_args(call: dict[str, Any]) -> argparse.Namespace:
    """The arguments a step gave scratch_envs.py, as the script's own parser reads them.

    The script holds the key, so it must run isolated, and get the key in its
    environment and never on its command line.
    """
    argv: list[str] = call["argv"]
    assert argv[:2] == ["-I", SCRIPT], argv
    assert not [arg for arg in argv if PROJECT_API_KEY in arg], argv
    assert call["PROJECT_API_KEY"] == PROJECT_API_KEY
    return build_parser().parse_args(argv[2:])


# --- deleting the scratch environment -------------------------------------------
# scratch_envs.py does the work; test_scratch_envs.py tests it against a stand-in API.
# These tests check what each step hands it, and what the step does with its exit.


class Cleanup(Step):
    """Runs a delete step against the stand-in python3."""

    def run(
        self, *, env_id: str, env_key: str, exit_code: int = 0
    ) -> subprocess.CompletedProcess[str]:
        env = {"ENV_ID": env_id, "ENV_KEY": env_key, "PROJECT_API_KEY": PROJECT_API_KEY}
        return self.run_with(env, Stubs(python_exits=(exit_code,)))


@pytest.fixture(params=DELETE_STEPS, ids=[job for job, _ in DELETE_STEPS])
def delete_step(request: pytest.FixtureRequest, workflow: dict[str, Any]) -> dict[str, Any]:
    job, name = request.param
    return find_step(workflow, job, name)


@pytest.fixture
def cleanup(delete_step: dict[str, Any], tmp_path: Path) -> Cleanup:
    return Cleanup(delete_step, tmp_path)


@pytest.mark.parametrize(("env_id", "env_key"), [(ENV_ID, ENV_KEY), ("", ENV_KEY), ("", "")])
def test_the_delete_step_hands_the_script_the_recorded_id_and_key(
    cleanup: Cleanup, env_id: str, env_key: str
) -> None:
    # With no id or no key the script deletes by the other, or sends nothing. It finds
    # the project from the key itself, so the step depends on no other step's output.
    result = cleanup.run(env_id=env_id, env_key=env_key)

    assert result.returncode == 0, result.stdout + result.stderr
    assert cleanup.requests() == []
    [call] = cleanup.python_calls()
    args = script_args(call)
    assert (args.command, args.id, args.key) == ("delete", env_id, env_key)
    assert args.summary == str(cleanup.summary)
    assert args.api_url == "https://api.permit.io"


@pytest.mark.parametrize("exit_code", [1, 2])
def test_a_leak_fails_the_delete_step(cleanup: Cleanup, exit_code: int) -> None:
    result = cleanup.run(env_id=ENV_ID, env_key=ENV_KEY, exit_code=exit_code)

    assert result.returncode == exit_code


def test_a_failed_delete_step_does_not_fail_its_job(delete_step: dict[str, Any]) -> None:
    # A leak says nothing about the SDK: the step's warning, the job summary and the
    # sweep report it.
    assert delete_step["continue-on-error"] is True


def test_the_delete_step_runs_whatever_happened_and_outlasts_the_script(
    delete_step: dict[str, Any],
) -> None:
    assert delete_step["if"] == "always()"
    assert delete_step["env"]["PROJECT_API_KEY"] == "${{ secrets.PERMITIO_SDK_CI_PROJECT_API_KEY }}"
    assert delete_step["env"]["ENV_ID"] == "${{ env.ENV_ID }}"
    assert delete_step["env"]["ENV_KEY"] == "${{ env.ENV_KEY }}"
    # The step's timeout would stop the script before it reports a leak.
    assert delete_step["timeout-minutes"] * 60 > SCOPE_SECONDS + ENVIRONMENT_SECONDS + 60


# --- creating the environment and reading its key -------------------------------

CREATE_STEPS = [
    ("pytest", "Creation env ${{ env.ENV_NAME }}-${{ github.run_id }}-pytest"),
    ("e2e-unpinned-pdp", "Create the scratch environment"),
]
FETCH_STEPS = [
    ("pytest", "Fetch API_KEY of ${{ env.ENV_KEY }}"),
    ("e2e-unpinned-pdp", "Fetch the scratch environment's API key"),
]
ENV_API_KEY = "permit_key_TheScratchEnvironmentKey"
CREATED_KEY = "python-sdk-ci-123-1-leg"
CREATED = json.dumps({"id": ENV_ID, "key": CREATED_KEY, "name": CREATED_KEY})


def run_create(
    step: Step,
    stubs: Stubs,
    *,
    run: tuple[str, str] = ("123", "1"),
    suffix: str = "leg",
) -> subprocess.CompletedProcess[str]:
    """Runs a create step for a run id and attempt, with its *_SUFFIX variable at `suffix`."""
    suffix_variable = next(name for name in step.step["env"] if name.endswith("_SUFFIX"))
    env = {
        "PROJECT_ID": PROJECT_ID,
        "ENV_NAME": ENV_NAME,
        "RUN_ID": run[0],
        "RUN_ATTEMPT": run[1],
        suffix_variable: suffix,
        "PROJECT_API_KEY": PROJECT_API_KEY,
    }
    return step.run_with(env, stubs)


def run_fetch(step: Step, stubs: Stubs) -> subprocess.CompletedProcess[str]:
    env = {"PROJECT_ID": PROJECT_ID, "ENV_ID": ENV_ID, "PROJECT_API_KEY": PROJECT_API_KEY}
    return step.run_with(env, stubs)


@pytest.fixture(params=CREATE_STEPS, ids=[job for job, _ in CREATE_STEPS])
def create(request: pytest.FixtureRequest, workflow: dict[str, Any], tmp_path: Path) -> Step:
    job, name = request.param
    return Step(find_step(workflow, job, name), tmp_path)


@pytest.fixture(params=FETCH_STEPS, ids=[job for job, _ in FETCH_STEPS])
def fetch(request: pytest.FixtureRequest, workflow: dict[str, Any], tmp_path: Path) -> Step:
    job, name = request.param
    return Step(find_step(workflow, job, name), tmp_path)


PROJECT_STEP = "Find the CI project"
PROJECT_OUTPUT = "${{ steps.project.outputs.id }}"


@pytest.mark.parametrize(("job", "create_name"), CREATE_STEPS)
def test_a_step_finds_the_project_before_the_job_creates_the_environment(
    workflow: dict[str, Any], job: str, create_name: str
) -> None:
    steps = workflow["jobs"][job]["steps"]
    project = find_step(workflow, job, PROJECT_STEP)
    create = find_step(workflow, job, create_name)
    fetch_name = dict(FETCH_STEPS)[job]
    fetch = find_step(workflow, job, fetch_name)
    assert project["id"] == "project"
    # It runs when the job creates an environment, and only then.
    assert project.get("if") == create.get("if") == fetch.get("if")
    assert steps.index(project) < steps.index(create) < steps.index(fetch)
    assert project["env"] == {"PROJECT_API_KEY": "${{ secrets.PERMITIO_SDK_CI_PROJECT_API_KEY }}"}
    assert create["env"]["PROJECT_ID"] == PROJECT_OUTPUT
    assert fetch["env"]["PROJECT_ID"] == PROJECT_OUTPUT
    # The script asks for the scope once, and retries for at most SCOPE_SECONDS.
    assert project["timeout-minutes"] * 60 > SCOPE_SECONDS + 60


@pytest.mark.parametrize("exit_code", [0, 2])
@pytest.mark.parametrize("job", [job for job, _ in CREATE_STEPS])
def test_the_project_step_runs_the_script_and_fails_with_it(
    workflow: dict[str, Any], tmp_path: Path, job: str, exit_code: int
) -> None:
    step = Step(find_step(workflow, job, PROJECT_STEP), tmp_path)

    result = step.run_with({"PROJECT_API_KEY": PROJECT_API_KEY}, Stubs(python_exits=(exit_code,)))

    assert result.returncode == exit_code
    assert step.requests() == []
    [call] = step.python_calls()
    args = script_args(call)
    assert args.command == "project"
    assert args.github_output == str(step.output)
    assert args.api_url == "https://api.permit.io"


@pytest.mark.parametrize("status", ["200", "201"])
def test_create_records_the_key_and_the_id_and_sends_the_project_key_on_stdin(
    create: Step, status: str
) -> None:
    result = run_create(create, Stubs(status=status, body=CREATED))

    assert result.returncode == 0, result.stdout + result.stderr
    assert create.requests() == [f"POST {ENVS_URL}"]
    assert create.exported() == {"ENV_KEY": CREATED_KEY, "ENV_ID": ENV_ID}
    assert create.temporary_files() == []
    assert_key_only_on_stdin(create)


@pytest.mark.parametrize(
    "body",
    [
        "{}",
        json.dumps({"id": None, "key": CREATED_KEY}),
        json.dumps({"id": ENV_ID}),
        json.dumps({"id": ENV_ID, "key": "python-sdk-ci-123-1-other"}),
        "not json",
        "",
    ],
)
def test_create_fails_on_a_2xx_without_this_keys_id_having_recorded_the_key(
    create: Step, body: str
) -> None:
    # The key comes first, so the delete step can still find what the POST created.
    result = run_create(create, Stubs(status="200", body=body))

    assert result.returncode == 1
    assert create.exported() == {"ENV_KEY": CREATED_KEY}
    assert "::error title=Env creation failed::" in result.stdout
    assert create.temporary_files() == []


@pytest.mark.parametrize("status", ["409", "422", "429", "500", "503"])
@pytest.mark.parametrize(
    "error",
    [
        {"id": ERROR_ID, "error_code": "DUPLICATE_ENTITY", "title": "x"},
        {"id": ERROR_ID, "key": CREATED_KEY, "error_code": "UNEXPECTED_ERROR"},
    ],
    ids=["error", "error naming the key"],
)
def test_create_takes_no_id_from_an_error_answer(
    create: Step, status: str, error: dict[str, str]
) -> None:
    # The API's error answers carry an id of their own. Taken as the environment's, the
    # delete step deleted that id, got a 404, and the environment leaked (PER-21179).
    result = run_create(create, Stubs(status=status, body=json.dumps(error)))

    assert result.returncode == 1
    assert create.exported() == {"ENV_KEY": CREATED_KEY}
    assert result.stdout.strip() == (
        f"::error title=Env creation failed::Creating {CREATED_KEY} got HTTP {status}"
        " (curl_exit=0)."
    )


@pytest.mark.parametrize(("curl_exit", "status"), [(28, "000"), (23, "none"), (6, "000")])
def test_create_that_gets_no_answer_names_curls_exit(
    create: Step, curl_exit: int, status: str
) -> None:
    result = run_create(create, Stubs(curl_exit=curl_exit))

    assert result.returncode == 1
    assert create.exported() == {"ENV_KEY": CREATED_KEY}
    assert f"got HTTP {status} (curl_exit={curl_exit})." in result.stdout
    assert create.temporary_files() == []


def test_fetch_masks_and_exports_the_environment_key_and_sends_the_project_key_on_stdin(
    fetch: Step,
) -> None:
    result = run_fetch(fetch, Stubs(body=json.dumps({"secret": ENV_API_KEY})))

    assert result.returncode == 0, result.stdout + result.stderr
    assert fetch.requests() == [f"GET https://api.permit.io/v2/api-key/{PROJECT_ID}/{ENV_ID}"]
    assert result.stdout.splitlines() == [f"::add-mask::{ENV_API_KEY}"]
    assert fetch.exported() == {"ENV_API_KEY": ENV_API_KEY}
    assert fetch.temporary_files() == []
    assert_key_only_on_stdin(fetch)


@pytest.mark.parametrize("body", ["{}", '{"secret": null}', '{"secret": ""}', "not json"])
def test_fetch_fails_without_a_key(fetch: Step, body: str) -> None:
    result = run_fetch(fetch, Stubs(body=body))

    assert result.returncode == 1
    assert "::error title=API key fetch failed::" in result.stdout
    assert "got HTTP 200 (curl_exit=0)." in result.stdout
    assert fetch.exported() == {}
    assert fetch.temporary_files() == []


@pytest.mark.parametrize("status", ["201", "403", "404", "500"])
def test_fetch_takes_no_key_from_an_answer_other_than_200(fetch: Step, status: str) -> None:
    result = run_fetch(fetch, Stubs(status=status, body=json.dumps({"secret": ENV_API_KEY})))

    assert result.returncode == 1
    assert f"got HTTP {status} (curl_exit=0)." in result.stdout
    assert ENV_API_KEY not in result.stdout + result.stderr
    assert fetch.exported() == {}


def test_fetch_that_gets_no_answer_names_curls_exit(fetch: Step) -> None:
    result = run_fetch(fetch, Stubs(curl_exit=28))

    assert result.returncode == 1
    assert "got HTTP 000 (curl_exit=28)." in result.stdout
    assert fetch.exported() == {}
    assert fetch.temporary_files() == []


# --- the environment-copy test's environments ----------------------------------

COPY_STEP = "Environment copy test (project-level key)"
COPY_CLEANUP_STEP = "Delete the environment-copy test's environments"
COPY_ENV_PREFIX = "python-sdk-ci-123-1-copy"
COPY_ENVS = [f"{COPY_ENV_PREFIX}-source", f"{COPY_ENV_PREFIX}-target"]


class CopyCleanup(Step):
    """Runs the step that deletes the environment-copy test's environments."""

    def run(self, *, prefix: str, exits: tuple[int, ...] = ()) -> subprocess.CompletedProcess[str]:
        env = {"COPY_ENV_PREFIX": prefix, "PROJECT_API_KEY": PROJECT_API_KEY}
        return self.run_with(env, Stubs(python_exits=exits))


@pytest.fixture
def copy_cleanup(workflow: dict[str, Any], tmp_path: Path) -> CopyCleanup:
    return CopyCleanup(find_step(workflow, "pytest", COPY_CLEANUP_STEP), tmp_path)


def test_the_copy_cleanup_runs_after_a_cancel(
    workflow: dict[str, Any],
) -> None:
    copy = find_step(workflow, "pytest", COPY_STEP)
    cleanup = find_step(workflow, "pytest", COPY_CLEANUP_STEP)
    # Whatever happened before. No RUN_E2E or event, as for every cleanup step: on a pull
    # request or in a release the copy step never starts and records no prefix.
    assert copy["if"] == "env.RUN_E2E == 'true' && github.event_name == 'push'"
    assert cleanup["if"] == "always()"
    assert cleanup["continue-on-error"] is True
    each = SCOPE_SECONDS + ENVIRONMENT_SECONDS
    assert cleanup["timeout-minutes"] * 60 > len(COPY_ENVS) * each + 60
    assert cleanup["env"]["COPY_ENV_PREFIX"] == "${{ env.COPY_ENV_PREFIX }}"
    assert cleanup["env"]["PROJECT_API_KEY"] == "${{ secrets.PERMITIO_SDK_CI_PROJECT_API_KEY }}"
    # Last in the job, so a copy in flight when the run was cancelled has the most time
    # to land before its target is deleted.
    assert workflow["jobs"]["pytest"]["steps"][-1] == cleanup


def test_with_no_prefix_the_copy_cleanup_runs_nothing(copy_cleanup: CopyCleanup) -> None:
    # The copy step never started: a pull request, a release, or an earlier step failed.
    result = copy_cleanup.run(prefix="")

    assert result.returncode == 0, result.stdout + result.stderr
    assert copy_cleanup.python_calls() == []
    assert "did not start" in result.stdout


def test_the_copy_cleanup_deletes_both_environments_by_key(copy_cleanup: CopyCleanup) -> None:
    result = copy_cleanup.run(prefix=COPY_ENV_PREFIX)

    assert result.returncode == 0, result.stdout + result.stderr
    calls = [script_args(call) for call in copy_cleanup.python_calls()]
    assert [(args.command, args.id, args.key) for args in calls] == [
        ("delete", "", key) for key in COPY_ENVS
    ]
    assert {args.summary for args in calls} == {str(copy_cleanup.summary)}


@pytest.mark.parametrize("exits", [(1, 0), (0, 1), (1, 1), (2, 0)])
def test_a_leak_of_either_fails_the_copy_cleanup_after_both_are_tried(
    copy_cleanup: CopyCleanup, exits: tuple[int, ...]
) -> None:
    result = copy_cleanup.run(prefix=COPY_ENV_PREFIX, exits=exits)

    assert result.returncode == 1
    assert len(copy_cleanup.python_calls()) == len(COPY_ENVS)


# --- the sweep ------------------------------------------------------------------

SWEEP_WORKFLOW = WORKFLOWS / "scratch-env-sweep.yml"
SWEEP_DELETES = (
    "${{ (github.event_name == 'workflow_dispatch' && inputs.delete) || "
    "(github.event_name == 'schedule' && vars.SCRATCH_ENV_SWEEP == 'delete') }}"
)
# GitHub stops a job on its hosted runners after 6 hours.
LONGEST_JOB_MINUTES = 360


@pytest.fixture(scope="module")
def sweep_workflow() -> dict[str, Any]:
    return read_workflow(SWEEP_WORKFLOW)


def test_the_sweep_runs_on_a_schedule_or_by_hand_only(sweep_workflow: dict[str, Any]) -> None:
    # A push or a pull request never runs it, so merging it deletes nothing.
    assert set(sweep_workflow["on"]) == {"schedule", "workflow_dispatch"}
    assert sweep_workflow["on"]["workflow_dispatch"]["inputs"] == {
        "delete": {
            "description": "Delete the leftovers. Unticked, the run only lists them.",
            "type": "boolean",
            "default": False,
        }
    }
    assert sweep_workflow["permissions"] == {"contents": "read"}
    assert sweep_workflow["concurrency"]["cancel-in-progress"] is False


def test_the_sweep_deletes_only_when_a_person_asked(sweep_workflow: dict[str, Any]) -> None:
    # A manual run with `delete` ticked, or a scheduled run once the repository variable
    # SCRATCH_ENV_SWEEP is `delete`. Anything else lists the leftovers.
    step = find_step(sweep_workflow, "sweep", "Sweep")
    assert step["env"]["DELETE"] == SWEEP_DELETES


def test_the_sweep_works_on_test_ymls_project_and_keys(
    workflow: dict[str, Any], sweep_workflow: dict[str, Any]
) -> None:
    # The project is the one the key belongs to, which the script asks the API for: no
    # workflow names it.
    sweep_step = find_step(sweep_workflow, "sweep", "Sweep")
    for job, _ in CREATE_STEPS:
        project_step = find_step(workflow, job, PROJECT_STEP)
        assert sweep_step["env"]["PROJECT_API_KEY"] == project_step["env"]["PROJECT_API_KEY"]
    assert "PROJECT_ID" not in sweep_workflow["env"]
    assert "PROJECT_ID" not in workflow["env"]
    assert workflow["env"]["ENV_NAME"] == ENV_NAME


def test_the_sweep_age_is_past_the_end_of_any_run_that_could_use_the_environment(
    workflow: dict[str, Any], sweep_workflow: dict[str, Any]
) -> None:
    hours = float(sweep_workflow["env"]["MAX_AGE_HOURS"])
    assert hours >= MIN_AGE_HOURS
    assert hours * 60 >= LONGEST_JOB_MINUTES
    for job in ("pytest", "e2e-unpinned-pdp"):
        assert workflow["jobs"][job]["timeout-minutes"] < hours * 60


def test_every_scratch_environment_key_test_yml_makes_is_one_the_sweep_takes(
    workflow: dict[str, Any], tmp_path: Path
) -> None:
    run = ("49056408497", "2")
    legs = workflow["jobs"]["e2e-unpinned-pdp"]["strategy"]["matrix"]["include"]
    keys = []
    for job, name in CREATE_STEPS:
        step_suffix = find_step(workflow, job, name)["env"]["ENV_SUFFIX"]
        suffixes = [step_suffix]
        if step_suffix == "${{ matrix.env-suffix }}":
            suffixes = [leg["env-suffix"] for leg in legs]
        for suffix in suffixes:
            step = Step(find_step(workflow, job, name), tmp_path / f"{job}-{suffix}")
            run_create(step, Stubs(status="500"), run=run, suffix=suffix)
            keys.append(step.exported()["ENV_KEY"])
    prefix = find_step(workflow, "pytest", COPY_STEP)["env"]["COPY_ENV_PREFIX"]
    for expression, value in (
        ("${{ env.ENV_NAME }}", ENV_NAME),
        ("${{ github.run_id }}", run[0]),
        ("${{ github.run_attempt }}", run[1]),
    ):
        prefix = prefix.replace(expression, value)
    keys.extend(f"{prefix}-{end}" for end in ("source", "target"))

    assert len(keys) == 1 + len(legs) + 2
    for key in keys:
        assert key.startswith(f"{ENV_NAME}-{run[0]}-{run[1]}-"), key
        assert is_ci_key(key), key


class Sweep(Step):
    """Runs the sweep step against the stand-in python3."""

    def __init__(self, sweep_workflow: dict[str, Any], tmp_path: Path) -> None:
        super().__init__(find_step(sweep_workflow, "sweep", "Sweep"), tmp_path)
        self.inherited = {name: str(value) for name, value in sweep_workflow["env"].items()}

    def run(self, *, delete: str, exit_code: int = 0) -> subprocess.CompletedProcess[str]:
        env = {"PROJECT_API_KEY": PROJECT_API_KEY, "DELETE": delete}
        return self.run_with(env, Stubs(python_exits=(exit_code,)), inherited=self.inherited)


@pytest.fixture
def sweep(sweep_workflow: dict[str, Any], tmp_path: Path) -> Sweep:
    return Sweep(sweep_workflow, tmp_path)


@pytest.mark.parametrize(
    ("delete", "mode"),
    [("true", "delete"), ("false", "dry-run"), ("", "dry-run"), ("TRUE", "dry-run")],
)
def test_the_sweep_step_passes_delete_only_when_delete_is_true(
    sweep: Sweep, delete: str, mode: str
) -> None:
    result = sweep.run(delete=delete)

    assert result.returncode == 0, result.stdout + result.stderr
    [call] = sweep.python_calls()
    args = script_args(call)
    assert args.command == "sweep"
    assert args.delete is (mode == "delete")
    assert args.older_than_hours == float(sweep.inherited["MAX_AGE_HOURS"])
    assert args.summary == str(sweep.summary)
    assert args.github_output == str(sweep.output)
    assert sweep.outputs() == {"mode": mode, "exit": "0"}


@pytest.mark.parametrize("exit_code", [1, 2])
def test_the_sweep_step_fails_with_the_scripts_exit_and_records_it(
    sweep: Sweep, exit_code: int
) -> None:
    result = sweep.run(delete="true", exit_code=exit_code)

    assert result.returncode == exit_code
    assert sweep.outputs()["exit"] == str(exit_code)


def test_the_sweep_job_hands_the_scripts_counts_to_its_outputs(
    sweep_workflow: dict[str, Any],
) -> None:
    step = find_step(sweep_workflow, "sweep", "Sweep")
    assert step["id"] == "sweep"
    assert sweep_workflow["jobs"]["sweep"]["outputs"] == {
        name: f"${{{{ steps.sweep.outputs.{name} }}}}"
        for name in ("exit", "found", "deleted", "failed", "mode")
    }


def test_the_sweep_posts_to_slack_when_a_person_should_look(
    sweep_workflow: dict[str, Any],
) -> None:
    # On a scheduled run that found a leftover, which a leak left, or did not pass, and on
    # every manual run. always() rather than !cancelled(), so that a cancelled sweep, the
    # run cancelled included, still posts that it did not complete.
    notify = sweep_workflow["jobs"]["notify"]
    assert notify["needs"] == ["sweep"]
    assert " ".join(notify["if"].split()) == (
        "${{ always() && (github.event_name == 'workflow_dispatch' || "
        "(github.event_name == 'schedule' && "
        "(needs.sweep.result != 'success' || needs.sweep.outputs.found != '0'))) }}"
    )


def test_the_post_step_runs_the_slack_script_on_the_sweep_jobs_result_and_counts(
    sweep_workflow: dict[str, Any],
) -> None:
    # scratch-env-sweep-slack.test.ts tests what the script posts for each.
    steps = sweep_workflow["jobs"]["notify"]["steps"]
    (post,) = [step for step in steps if step.get("id") == "post"]
    assert post["run"] == "node .github/scripts/scratch-env-sweep-slack.ts"
    outputs = {"SWEEP_EXIT": "exit", "FOUND": "found", "DELETED": "deleted"}
    outputs |= {"FAILED": "failed", "MODE": "mode"}
    assert post["env"] == {
        "SWEEP_RESULT": "${{ needs.sweep.result }}",
        **{name: f"${{{{ needs.sweep.outputs.{output} }}}}" for name, output in outputs.items()},
        "PERMITIO_RND_SLACK_WEBHOOK_URL": "${{ secrets.PERMITIO_RND_SLACK_WEBHOOK_URL }}",
    }
    # The script reads MAX_AGE_HOURS from the workflow's env, as the sweep step does.
    assert "MAX_AGE_HOURS" in sweep_workflow["env"]
    (node,) = [
        step for step in steps if str(step.get("uses", "")).startswith("actions/setup-node@")
    ]
    assert node["with"]["node-version-file"] == ".nvmrc"
    assert steps.index(node) < steps.index(post)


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
    # At least create and fetch in `pytest` and `e2e-unpinned-pdp`, and their PDP health
    # probes.
    assert len(commands) >= 6, commands


def test_curl_commands_finds_continued_lines_and_skips_comments() -> None:
    script = "# curl in a comment\nx=$(curl -sS \\\n  --max-time 5 https://a)\necho curly\n"

    assert curl_commands(script) == ["x=$(curl -sS    --max-time 5 https://a)"]


# --- no secret on a command line ------------------------------------------------

# The variables the workflows hold secrets in. A process's command line is readable by
# every other process on the runner, and shows in error messages and traces.
SECRET_VARIABLES = [
    "PROJECT_API_KEY",
    "PERMITIO_SDK_CI_PROJECT_API_KEY",
    "ENV_API_KEY",
    "PDP_API_KEY",
    "ORG_PDP_API_KEY",
    "PROJECT_PDP_API_KEY",
    "PERMITIO_RND_SLACK_WEBHOOK_URL",
    "PERMITIO_SECURITY_ALERTS_SLACK_WEBHOOK_URL",
    "PERMITIO_SUPPORT_GITHUB_SLACK_WEBHOOK_URL",
    "GITHUB_TOKEN",
    "GH_TOKEN",
]
SECRET_VARIABLE = re.compile(rf"\$\{{?({'|'.join(SECRET_VARIABLES)})\b")
DOCKER = re.compile(r"(?<![\w-])docker(?![\w-])")
SCRATCH_ENVS = re.compile(r"scratch_envs\.py")


def commands(script: str, program: re.Pattern[str]) -> list[str]:
    """Each command line of a bash script that runs `program`, continuations joined."""
    joined = re.sub(r"\\\n", " ", script)
    return [
        line.strip()
        for line in joined.splitlines()
        if not line.lstrip().startswith("#") and program.search(line)
    ]


def test_no_curl_docker_or_scratch_envs_command_line_holds_a_secret() -> None:
    checked: list[str] = []
    for path in sorted(WORKFLOWS.glob("*.yml")):
        for job_id, job in read_workflow(path)["jobs"].items():
            for step in job.get("steps", []):
                run = str(step.get("run", ""))
                found = [commands(run, program) for program in (CURL, DOCKER, SCRATCH_ENVS)]
                for command in [line for lines in found for line in lines]:
                    where = f"{path.name}: {job_id}: {step.get('name')}"
                    assert not SECRET_VARIABLE.search(command), f"{where}: {command}"
                    checked.append(command)
    # The scratch environment's create, fetch and delete in two jobs, the copy test's
    # delete, the sweep, and the PDP starts.
    assert len([command for command in checked if SCRATCH_ENVS.search(command)]) >= 4, checked
    assert len(checked) >= 10, checked


@pytest.mark.parametrize(
    "command",
    [
        'curl -H "Authorization: Bearer ${PROJECT_API_KEY}" https://a',
        'docker run -e PDP_API_KEY="$ENV_API_KEY" image',
        "curl --max-time 5 https://hooks.example/$PERMITIO_RND_SLACK_WEBHOOK_URL",
        'curl --max-time 5 "${PERMITIO_SECURITY_ALERTS_SLACK_WEBHOOK_URL}"',
        'curl --max-time 5 -d x "$PERMITIO_SUPPORT_GITHUB_SLACK_WEBHOOK_URL"',
        'curl -H "Authorization: Bearer ${PERMITIO_SDK_CI_PROJECT_API_KEY}" https://a',
    ],
)
def test_the_secret_check_finds_a_secret_on_a_command_line(command: str) -> None:
    assert SECRET_VARIABLE.search(command)


def test_the_secret_check_passes_a_variable_docker_reads_from_the_environment() -> None:
    assert not SECRET_VARIABLE.search("docker run -d -e PDP_API_KEY -e PDP_DEBUG=true image")
