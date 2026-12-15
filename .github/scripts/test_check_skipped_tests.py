"""Tests for check_skipped_tests.py, the allowlist it reads and the steps that run it.

The script fails a test run that skipped a test without a ticket in its reason or in
the allowlist. These tests run it on planted JUnit XML reports, on reports a real pytest
writes, and on the committed allowlist; the last ones read test.yml with yq (mikefarah
v4) and check that the jobs that run the SDK's suite run it on their report.

Run with:
uv run --only-dev pytest -c .github/scripts/pytest.ini .github/scripts/test_check_skipped_tests.py
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape, quoteattr

import pytest

SCRIPT = Path(__file__).parent / "check_skipped_tests.py"
REPO_ROOT = Path(__file__).resolve().parents[2]
ALLOWLIST = Path(__file__).parent / "skipped_tests_allowlist.json"
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "test.yml"
NO_TICKET = "::error title=Skipped test without a ticket::"
DID_NOT_RUN = "::error title=Skipped-test check did not run::"


def report(*cases: tuple[str, str, str | None]) -> str:
    """A JUnit XML report as pytest writes it: (classname, name, skip reason or None)."""
    body = []
    for classname, name, reason in cases:
        marker = "" if reason is None else f"<skipped message={quoteattr(reason)}/>"
        names = f"classname={quoteattr(classname)} name={quoteattr(name)}"
        body.append(f"<testcase {names}>{marker}</testcase>")
    return f"<testsuites><testsuite name='pytest'>{''.join(body)}</testsuite></testsuites>"


def module_skips(*cases: tuple[str, str]) -> str:
    """A report of modules pytest skipped as it collected them: (module, skip reason).

    pytest writes each as a test case with no classname, the module as its name, the
    message "collection skipped" and the file, the line and the reason as the text.
    """
    body = []
    for dotted, reason in cases:
        where = (f"/repo/{dotted.replace('.', '/')}.py", 3, f"Skipped: {reason}")
        body.append(
            f"<testcase classname='' name={quoteattr(dotted)}>"
            f"<skipped message='collection skipped'>{escape(repr(where))}</skipped></testcase>"
        )
    return f"<testsuites><testsuite name='pytest'>{''.join(body)}</testsuite></testsuites>"


def plant(tmp_path: Path, text: str, name: str = "junit.xml") -> Path:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


def allowlist(tmp_path: Path, entries: list[dict[str, str]] | object) -> Path:
    document = {"skips": entries} if isinstance(entries, list) else entries
    return plant(tmp_path, json.dumps(document), "allowlist.json")


def module(root: Path, dotted: str) -> None:
    """Plant the test module a dotted classname names under root."""
    path = root.joinpath(*dotted.split(".")).with_suffix(".py")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("", encoding="utf-8")


def run(*args: str | Path, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 - runs the script under test with this Python
        [sys.executable, str(SCRIPT), *map(str, args)],
        capture_output=True,
        text=True,
        check=False,
        cwd=cwd,
    )


def entry(test: str, ticket: str = "PER-1", reason: str = "why") -> dict[str, str]:
    return {"test": test, "ticket": ticket, "reason": reason}


# --- the check -----------------------------------------------------------------


def test_passes_when_nothing_was_skipped(tmp_path: Path) -> None:
    junit = plant(tmp_path, report(("tests.test_a", "test_one", None)))

    result = run(junit)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "1 tests, 0 skipped" in result.stdout


@pytest.mark.parametrize("reason", ["blocked by PER-19415", "RDA-7: the API answers 500"])
def test_passes_a_skip_whose_reason_names_a_ticket(tmp_path: Path, reason: str) -> None:
    junit = plant(tmp_path, report(("tests.test_a", "test_one", reason)))

    result = run(junit)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "from the reason" in result.stdout


@pytest.mark.parametrize(
    "reason",
    ["pydantic 2 is installed", "", "UTF-8 only", "SHA-256 differs", "per-123 in lower case"],
)
def test_fails_a_skip_without_a_ticket(tmp_path: Path, reason: str) -> None:
    junit = plant(
        tmp_path, report(("tests.test_a", "test_one", None), ("tests.test_a", "test_two", reason))
    )

    result = run(junit)

    assert result.returncode == 1
    errors = [line for line in result.stdout.splitlines() if line.startswith("::error")]
    assert errors == [f"{NO_TICKET}tests.test_a::test_two: {reason}"]


def test_names_every_skip_without_a_ticket(tmp_path: Path) -> None:
    junit = plant(
        tmp_path,
        report(
            ("tests.a", "test_x", "no"), ("tests.b", "test_y", "PER-2"), ("tests.c", "test_z", "no")
        ),
    )

    result = run(junit)

    assert result.returncode == 1
    assert result.stdout.count(NO_TICKET) == 2
    assert f"{NO_TICKET}tests.a::test_x: no" in result.stdout
    assert f"{NO_TICKET}tests.c::test_z: no" in result.stdout


def test_an_xfail_needs_a_ticket_too(tmp_path: Path) -> None:
    text = (
        "<testsuites><testsuite><testcase classname='tests.a' name='test_x'>"
        "<skipped type='pytest.xfail' message='flaky'/></testcase></testsuite></testsuites>"
    )

    result = run(plant(tmp_path, text))

    assert result.returncode == 1
    assert f"{NO_TICKET}tests.a::test_x: flaky" in result.stdout


def test_a_reason_cannot_break_out_of_its_annotation(tmp_path: Path) -> None:
    junit = plant(tmp_path, report(("tests.a", "test_x", "line one\n::add-mask::x 100%")))

    result = run(junit)

    assert f"{NO_TICKET}tests.a::test_x: line one%0A::add-mask::x 100%25" in result.stdout
    assert "\n::add-mask::" not in result.stdout


def test_passes_a_module_skip_whose_reason_names_a_ticket(tmp_path: Path) -> None:
    junit = plant(tmp_path, module_skips(("tests.test_a", "waits for PER-31")))

    result = run(junit)

    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.splitlines()[0] == (
        "skipped: tests.test_a: PER-31 (from the reason):"
        " ('/repo/tests/test_a.py', 3, 'Skipped: waits for PER-31')"
    )


def test_fails_a_module_skip_without_a_ticket_and_shows_its_reason(tmp_path: Path) -> None:
    junit = plant(tmp_path, module_skips(("tests.test_a", "could not import 'aiohttp'")))

    result = run(junit)

    assert result.returncode == 1
    errors = [line for line in result.stdout.splitlines() if line.startswith("::error")]
    reason = "('/repo/tests/test_a.py', 3, \"Skipped: could not import 'aiohttp'\")"
    assert errors == [f"{NO_TICKET}tests.test_a: {reason}"]


@pytest.mark.parametrize(
    "text",
    ["<testsuites/>", "<testsuites><testsuite name='pytest' tests='0'/></testsuites>"],
    ids=["no suite", "empty suite"],
)
def test_fails_a_report_that_holds_no_test(tmp_path: Path, text: str) -> None:
    result = run(plant(tmp_path, text))

    assert result.returncode == 1
    assert "::error title=No tests ran::" in result.stdout


def test_reads_a_report_whose_root_is_the_suite(tmp_path: Path) -> None:
    text = "<testsuite><testcase classname='tests.a' name='test_x'/></testsuite>"

    result = run(plant(tmp_path, text))

    assert result.returncode == 0, result.stdout


@pytest.mark.parametrize(
    "text", ["", "not xml", "<html><body/></html>"], ids=["empty", "not xml", "other xml"]
)
def test_exits_2_on_a_report_it_cannot_read(tmp_path: Path, text: str) -> None:
    result = run(plant(tmp_path, text))

    assert result.returncode == 2
    assert result.stdout.startswith(DID_NOT_RUN)


def test_exits_2_on_a_missing_report(tmp_path: Path) -> None:
    result = run(tmp_path / "missing.xml")

    assert result.returncode == 2
    assert DID_NOT_RUN in result.stdout


# --- --no-skips ----------------------------------------------------------------


def test_no_skips_passes_when_every_test_ran(tmp_path: Path) -> None:
    junit = plant(tmp_path, report(("tests.a", "test_x", None), ("tests.a", "test_y", None)))

    result = run(junit, "--no-skips")

    assert result.returncode == 0, result.stdout
    assert "All 2 tests ran." in result.stdout


def test_no_skips_fails_any_skip_even_one_with_a_ticket_or_an_entry(tmp_path: Path) -> None:
    module(tmp_path, "tests.a")
    junit = plant(
        tmp_path,
        report(
            ("tests.a", "test_x", "PER-1"),
            ("tests.a", "test_y", "listed"),
            ("tests.a", "test_z", None),
        ),
    )
    listed = allowlist(tmp_path, [entry("tests.a::test_y")])

    result = run(junit, "--no-skips", "--allowlist", listed, "--root", tmp_path)

    assert result.returncode == 1
    assert "2 of 3 tests were skipped; this run must run them all." in result.stdout


# --- the allowlist -------------------------------------------------------------


def test_an_entry_for_a_module_covers_each_of_its_tests(tmp_path: Path) -> None:
    module(tmp_path, "tests.test_cloud")
    junit = plant(
        tmp_path,
        report(
            ("tests.test_cloud", "test_check", "cloud only"),
            ("tests.test_cloud.TestClass", "test_x[a]", "cloud only"),
        ),
    )
    listed = allowlist(tmp_path, [entry("tests.test_cloud", "PER-16676")])

    result = run(junit, "--allowlist", listed, "--root", tmp_path)

    assert result.returncode == 0, result.stdout
    assert result.stdout.count("PER-16676 (from the allowlist)") == 2


def test_an_entry_for_a_function_covers_each_of_its_parameters_only(tmp_path: Path) -> None:
    module(tmp_path, "tests.test_a")
    junit = plant(
        tmp_path,
        report(
            ("tests.test_a", "test_x[import permit]", "pydantic 2 is installed"),
            ("tests.test_a", "test_x[from permit.sync import Permit]", "pydantic 2 is installed"),
            ("tests.test_a", "test_x_other", "pydantic 2 is installed"),
            ("tests.test_ab", "test_x", "pydantic 2 is installed"),
        ),
    )
    listed = allowlist(tmp_path, [entry("tests.test_a::test_x")])

    result = run(junit, "--allowlist", listed, "--root", tmp_path)

    assert result.returncode == 1
    assert result.stdout.count(NO_TICKET) == 2
    assert f"{NO_TICKET}tests.test_a::test_x_other:" in result.stdout
    assert f"{NO_TICKET}tests.test_ab::test_x:" in result.stdout


def test_only_an_entry_for_its_module_covers_a_module_skip(tmp_path: Path) -> None:
    for dotted in ("tests.test_a", "tests.test_b", "tests.test_c"):
        module(tmp_path, dotted)
    junit = plant(
        tmp_path,
        module_skips(("tests.test_a", "no"), ("tests.test_b", "no"), ("tests.test_ab", "no")),
    )
    listed = allowlist(
        tmp_path,
        [entry("tests.test_a", "PER-7"), entry("tests.test_b::test_x"), entry("tests.test_c")],
    )

    result = run(junit, "--allowlist", listed, "--root", tmp_path)

    assert result.returncode == 1
    lines = result.stdout.splitlines()
    assert lines[0].startswith("skipped: tests.test_a: PER-7 (from the allowlist): ")
    errors = [line for line in lines if line.startswith("::error")]
    assert [error.split(": ", 1)[0] for error in errors] == [
        f"{NO_TICKET}tests.test_b",
        f"{NO_TICKET}tests.test_ab",
    ]


def test_an_entry_that_matches_no_skip_is_not_an_error(tmp_path: Path) -> None:
    # The jobs skip different tests (the cloud PDP module runs in one leg only), and a run
    # without the e2e tests skips none of theirs, so one run never sees every entry used.
    module(tmp_path, "tests.test_a")
    junit = plant(tmp_path, report(("tests.test_a", "test_x", None)))
    listed = allowlist(tmp_path, [entry("tests.test_a::test_y")])

    result = run(junit, "--allowlist", listed, "--root", tmp_path)

    assert result.returncode == 0, result.stdout


@pytest.mark.parametrize(
    ("document", "problem"),
    [
        ([entry("tests.test_a", ticket="")], "every value must be a non-empty string"),
        ([entry("tests.test_a", reason=" ")], "every value must be a non-empty string"),
        ([entry("tests.test_a", ticket="soon")], "'soon' is not a ticket id"),
        ([entry("tests.test_a", ticket="PER-1 and more")], "is not a ticket id"),
        ([entry("tests.test_gone")], "'tests.test_gone' names no test module"),
        ([entry("tests..test_a")], "names no test module"),
        ([entry("tests.test_a"), entry("tests.test_a")], "'tests.test_a' is listed twice"),
        ([{"test": "tests.test_a", "ticket": "PER-1"}], "must have exactly the keys"),
        ([{**entry("tests.test_a"), "expires": "never"}], "must have exactly the keys"),
        ([["tests.test_a"]], "must have exactly the keys"),
        ({"skips": {}}, '"skips" in'),
        ({"skip": []}, 'must be an object with one key, "skips"'),
        ([{"test": "tests.test_a", "ticket": 7, "reason": "why"}], "non-empty string"),
    ],
)
def test_exits_2_on_an_allowlist_it_cannot_use(
    tmp_path: Path, document: object, problem: str
) -> None:
    module(tmp_path, "tests.test_a")
    junit = plant(tmp_path, report(("tests.test_a", "test_x", None)))

    result = run(junit, "--allowlist", allowlist(tmp_path, document), "--root", tmp_path)

    assert result.returncode == 2
    assert result.stdout.startswith(DID_NOT_RUN)
    assert problem in result.stdout


def test_exits_2_on_an_allowlist_that_is_not_json(tmp_path: Path) -> None:
    junit = plant(tmp_path, report(("tests.test_a", "test_x", None)))

    result = run(junit, "--allowlist", plant(tmp_path, "{", "allowlist.json"))

    assert result.returncode == 2
    assert "cannot read the allowlist" in result.stdout


def test_the_summary_lists_each_skip_with_its_ticket(tmp_path: Path) -> None:
    module(tmp_path, "tests.a")
    junit = plant(
        tmp_path,
        report(
            ("tests.a", "test_x", None),
            ("tests.a", "test_y", "PER-9 | blocked"),
            ("tests.a", "test_z", "no"),
        ),
    )
    summary = tmp_path / "summary.md"
    summary.write_text("before\n", encoding="utf-8")

    run(junit, "--summary", summary)

    assert summary.read_text(encoding="utf-8").splitlines() == [
        "before",
        "### Skipped tests: 2 of 3",
        "",
        "| Test | Ticket | Reason |",
        "| --- | --- | --- |",
        "| `tests.a::test_y` | PER-9 | PER-9 \\| blocked |",
        "| `tests.a::test_z` | **none** | no |",
        "",
    ]


# --- reports a real pytest writes ------------------------------------------------

PLANTED_TESTS = """\
import pytest

pytestmark = pytest.mark.filterwarnings("ignore")


def test_runs() -> None:
    pass


@pytest.mark.skipif(True, reason="pydantic 2 is installed")
@pytest.mark.parametrize("first_import", ["import permit", "from permit import x"])
def test_listed(first_import: str) -> None:
    pass


def test_with_a_ticket() -> None:
    pytest.skip("the API answers 500 (PER-17228)")


class TestGroup:
    def test_unlisted(self) -> None:
        pytest.skip("no reason anyone wrote down")
"""


# pytest exits 5 when it collects no test, so one module runs.
MODULE_SKIPS = {
    "test_runs.py": "def test_runs() -> None:\n    pass\n",
    "test_waiting.py": (
        "import pytest\n\npytest.skip('waits for PER-31', allow_module_level=True)\n\n\n"
        "def test_never_collected() -> None:\n    pass\n"
    ),
    "test_optional.py": (
        "import pytest\n\npytest.importorskip('a_module_that_is_not_installed')\n\n\n"
        "def test_never_collected() -> None:\n    pass\n"
    ),
}


def pytest_report(tmp_path: Path, modules: dict[str, str] | None = None) -> Path:
    """Run a real pytest on planted modules and return the JUnit XML report it wrote."""
    package = tmp_path / "tests"
    package.mkdir()
    for name, source in (modules or {"test_planted.py": PLANTED_TESTS}).items():
        (package / name).write_text(source, encoding="utf-8")
    (tmp_path / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    junit = tmp_path / "junit.xml"
    subprocess.run(  # noqa: S603 - runs pytest on the planted module with this Python
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "-p",
            "no:cacheprovider",
            "-p",
            "no:asyncio",
            "-c",
            str(tmp_path / "pytest.ini"),
            "--rootdir",
            str(tmp_path),
            f"--junitxml={junit}",
            "tests",
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=True,
    )
    return junit


def test_reads_the_report_pytest_writes(tmp_path: Path) -> None:
    junit = pytest_report(tmp_path)
    listed = allowlist(tmp_path, [entry("tests.test_planted::test_listed", "PER-16236")])

    result = run(junit, "--allowlist", listed, "--root", tmp_path)

    assert result.returncode == 1
    lines = result.stdout.splitlines()
    assert (
        lines.count(
            "skipped: tests.test_planted::test_listed[import permit]:"
            " PER-16236 (from the allowlist): pydantic 2 is installed"
        )
        == 1
    )
    assert (
        "skipped: tests.test_planted::test_with_a_ticket: PER-17228 (from the reason):"
        " the API answers 500 (PER-17228)"
    ) in lines
    errors = [line for line in lines if line.startswith("::error")]
    assert errors == [
        f"{NO_TICKET}tests.test_planted.TestGroup::test_unlisted: no reason anyone wrote down"
    ]


def test_reads_the_module_skips_pytest_writes(tmp_path: Path) -> None:
    junit = pytest_report(tmp_path, MODULE_SKIPS)

    result = run(junit, "--allowlist", allowlist(tmp_path, []), "--root", tmp_path)

    assert result.returncode == 1
    lines = result.stdout.splitlines()
    assert any(
        line.startswith("skipped: tests.test_waiting: PER-31 (from the reason): ")
        and line.endswith("'Skipped: waits for PER-31')")
        for line in lines
    ), lines
    errors = [line for line in lines if line.startswith("::error")]
    assert len(errors) == 1
    assert errors[0].startswith(f"{NO_TICKET}tests.test_optional: ")
    assert "could not import 'a_module_that_is_not_installed'" in errors[0]

    listed = allowlist(tmp_path, [entry("tests.test_optional", "PER-8")])
    result = run(junit, "--allowlist", listed, "--root", tmp_path)

    assert result.returncode == 0, result.stdout


# --- the committed allowlist ----------------------------------------------------


def test_the_committed_allowlist_is_usable(tmp_path: Path) -> None:
    junit = plant(tmp_path, report(("tests.test_cloud_pdp_e2e", "test_check", "cloud only")))

    result = run(junit, "--allowlist", ALLOWLIST, cwd=REPO_ROOT)

    assert result.returncode == 0, result.stdout + result.stderr


def test_each_committed_entry_names_a_test_that_exists() -> None:
    # The module must exist (the script checks that); a function entry must name a test
    # function in it, so a renamed test does not leave an entry behind.
    entries = json.loads(ALLOWLIST.read_text(encoding="utf-8"))["skips"]
    for item in entries:
        dotted, _, function = item["test"].partition("::")
        path = REPO_ROOT.joinpath(*dotted.split(".")).with_suffix(".py")
        if function:
            assert f"def {function}(" in path.read_text(encoding="utf-8"), item["test"]


# --- the workflow steps ----------------------------------------------------------

CHECK_JOBS = ["pytest", "e2e-unpinned-pdp"]


def tool(name: str) -> str:
    path = shutil.which(name)
    if path is None:
        pytest.fail(f"{name} is not on PATH; these tests read the workflow with it")
    return path


@pytest.fixture(scope="module")
def workflow() -> dict[str, Any]:
    completed = subprocess.run(  # noqa: S603 - yq reads the workflow file under test
        [tool("yq"), "-o=json", ".", str(WORKFLOW)], capture_output=True, text=True, check=True
    )
    loaded: dict[str, Any] = json.loads(completed.stdout)
    return loaded


COPY_TEST = "tests/test_environment_copy_e2e.py"
COPY_STEP = "Environment copy test (project-level key)"
# The expression a step reads the CI project's key with, not a key.
PROJECT_KEY_EXPRESSION = "${{ secrets.PERMITIO_SDK_CI_PROJECT_API_KEY }}"


def steps_running(workflow: dict[str, Any], job: str, text: str) -> list[dict[str, Any]]:
    return [
        s
        for s in workflow["jobs"][job]["steps"]
        if text in str(s.get("run", "")) and s.get("name") != COPY_STEP
    ]


@pytest.mark.parametrize("job", CHECK_JOBS)
def test_every_pytest_run_of_the_suite_writes_the_report_the_check_reads(
    workflow: dict[str, Any], job: str
) -> None:
    runs = steps_running(workflow, job, "pytest")
    suite_runs = [s for s in runs if "check_skipped_tests.py" not in s["run"]]
    assert suite_runs, f"no step of {job} runs pytest"
    for step in suite_runs:
        assert '--junitxml="${RUNNER_TEMP}/junit.xml"' in step["run"], step["name"]
    (check,) = steps_running(workflow, job, "check_skipped_tests.py")
    assert '"${RUNNER_TEMP}/junit.xml"' in check["run"]
    assert "--allowlist .github/scripts/skipped_tests_allowlist.json" in check["run"]
    assert "continue-on-error" not in check
    steps = workflow["jobs"][job]["steps"]
    assert all(steps.index(step) < steps.index(check) for step in suite_runs)


def test_only_one_step_runs_the_environment_copy_test_and_only_it_has_the_project_key(
    workflow: dict[str, Any],
) -> None:
    # copy_async() takes a project-level key, which only this step gets. Every run of the
    # suite with the scratch environment's key leaves the module out, so none skips it.
    steps = workflow["jobs"]["pytest"]["steps"]
    (copy,) = [s for s in steps if s.get("name") == COPY_STEP]
    # Every package in uv.lock runs beside the key, so the step runs on a push to main
    # only: never on a pull request, whose lock may hold a dependency nobody reviewed.
    assert copy["if"] == "env.RUN_E2E == 'true' && github.event_name == 'push'"
    assert workflow["on"]["push"] == {"branches": ["main"]}
    # A failure here fails the job: the test is not advisory.
    assert "continue-on-error" not in copy
    assert copy["env"]["PROJECT_PDP_API_KEY"] == PROJECT_KEY_EXPRESSION
    assert set(copy["env"]) == {
        "PROJECT_PDP_API_KEY",
        "PERMIT_API_COVERAGE_RECORD",
        "COPY_ENV_PREFIX",
    }
    # Unique to the run and the attempt, so a later step can delete what the test made.
    assert copy["env"]["COPY_ENV_PREFIX"] == (
        "${{ env.ENV_NAME }}-${{ github.run_id }}-${{ github.run_attempt }}-copy"
    )
    # Its own record: the recorder overwrites its file, and the job's record is another.
    assert copy["env"]["PERMIT_API_COVERAGE_RECORD"] == (
        "${{ runner.temp }}/api-coverage/e2e-environment-copy.jsonl"
    )
    check = next(s for s in steps if "check_skipped_tests.py" in str(s.get("run", "")))
    upload = next(s for s in steps if s.get("name") == "Upload the request record")
    assert steps.index(check) < steps.index(copy) < steps.index(upload)

    for job in CHECK_JOBS:
        for step in steps_running(workflow, job, "pytest"):
            if "check_skipped_tests.py" in step["run"] or '-m "not e2e"' in step["run"]:
                continue
            assert step["env"]["PROJECT_PDP_API_KEY"] == "${{ env.ENV_API_KEY }}", step["name"]
            assert f"--ignore={COPY_TEST}" in step["run"], f"{job}: {step['name']}"

    test_steps_with_the_project_key = [
        f"{job_id}: {step.get('name')}"
        for job_id, job in workflow["jobs"].items()
        for step in job.get("steps", [])
        if PROJECT_KEY_EXPRESSION in json.dumps(step.get("env", {}))
        and "pytest" in str(step.get("run", ""))
    ]
    assert test_steps_with_the_project_key == [f"pytest: {COPY_STEP}"]


# How the copy step starts pytest: under coverage, which exits with pytest's exit code.
MEASURED_PYTEST = ["coverage", "run", "-m", "pytest"]
# Stands in for uv in the copy step: `uv run --no-sync coverage run -m pytest ...` logs its
# arguments and writes PLANTED_JUNIT to its --junitxml file, or exits PYTEST_EXIT;
# `uv run --no-sync python ...` runs the real check_skipped_tests.py with this Python.
STAND_IN_UV = """#!/usr/bin/env bash
set -euo pipefail
[ "$1 $2" = "run --no-sync" ] || { echo "unexpected uv call: $*" >&2; exit 2; }
shift 2
printf '%s\\n' "--- call" "$@" >> "${UV_LOG}"
if [ "$1" = python ]; then
  shift
  exec "${PYTHON}" "$@"
fi
for arg in "$@"; do
  case "${arg}" in
  --junitxml=*) cp "${PLANTED_JUNIT}" "${arg#--junitxml=}" ;;
  esac
done
exit "${PYTEST_EXIT:-0}"
"""


COPY_ENV_PREFIX = "python-sdk-ci-123-1-copy"


def run_copy_step(
    workflow: dict[str, Any], tmp_path: Path, junit: str, pytest_exit: int = 0
) -> tuple[subprocess.CompletedProcess[str], list[list[str]]]:
    """Run the copy step's bash as GitHub runs it, with the stand-in uv on PATH."""
    (copy,) = [s for s in workflow["jobs"]["pytest"]["steps"] if s.get("name") == COPY_STEP]
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "uv").write_text(STAND_IN_UV, encoding="utf-8")
    (bin_dir / "uv").chmod(0o755)
    script = plant(tmp_path, copy["run"], "step.sh")
    log = tmp_path / "uv.log"
    completed = subprocess.run(  # noqa: S603 - bash runs the workflow's own step script
        [tool("bash"), "--noprofile", "--norc", "-e", str(script)],
        env={
            "PATH": f"{bin_dir}:/usr/bin:/bin",
            "PYTHON": sys.executable,
            "UV_LOG": str(log),
            "PLANTED_JUNIT": str(plant(tmp_path, junit, "planted.xml")),
            "PYTEST_EXIT": str(pytest_exit),
            "RUNNER_TEMP": str(tmp_path),
            "GITHUB_STEP_SUMMARY": str(tmp_path / "summary.md"),
            "GITHUB_ENV": str(tmp_path / "github_env"),
            "COPY_ENV_PREFIX": COPY_ENV_PREFIX,
        },
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    calls = [chunk.splitlines() for chunk in log.read_text(encoding="utf-8").split("--- call\n")]
    return completed, calls[1:]


COPY_CASE = (
    "tests.test_environment_copy_e2e",
    "test_copy_async_copies_an_environment_into_a_new_one",
)


def test_the_copy_step_runs_only_the_copy_module_and_checks_its_report(
    workflow: dict[str, Any], tmp_path: Path
) -> None:
    completed, calls = run_copy_step(workflow, tmp_path, report((*COPY_CASE, None)))

    assert completed.returncode == 0, completed.stdout + completed.stderr
    junit = tmp_path / "junit-environment-copy.xml"
    assert calls == [
        [*MEASURED_PYTEST, "--cache-clear", f"--junitxml={junit}", COPY_TEST],
        [
            "python",
            ".github/scripts/check_skipped_tests.py",
            str(junit),
            "--no-skips",
            "--summary",
            str(tmp_path / "summary.md"),
        ],
    ]


def test_the_copy_step_fails_when_the_test_skips(workflow: dict[str, Any], tmp_path: Path) -> None:
    # What the test does with a key that is not project-level: it tested nothing.
    skipped = report((*COPY_CASE, "copy_async() needs a project-level API key (PER-20664)"))

    completed, _ = run_copy_step(workflow, tmp_path, skipped)

    assert completed.returncode == 1, completed.stdout + completed.stderr


def test_the_copy_step_fails_when_the_test_fails(workflow: dict[str, Any], tmp_path: Path) -> None:
    completed, calls = run_copy_step(workflow, tmp_path, report((*COPY_CASE, None)), 1)

    assert completed.returncode == 1
    assert [call[: len(MEASURED_PYTEST)] for call in calls] == [MEASURED_PYTEST]


def test_the_copy_step_records_its_prefix_before_the_test_runs(
    workflow: dict[str, Any], tmp_path: Path
) -> None:
    # A cancel or the job's timeout kills pytest before its teardown deletes the two
    # environments, and the cleanup step finds them by this prefix.
    completed, _ = run_copy_step(workflow, tmp_path, report((*COPY_CASE, None)), 1)

    assert completed.returncode == 1
    recorded = (tmp_path / "github_env").read_text(encoding="utf-8").splitlines()
    assert recorded == [f"COPY_ENV_PREFIX={COPY_ENV_PREFIX}"]


def test_the_environment_copy_test_has_no_allowlist_entry() -> None:
    # Only one step runs it, and a skip there means it tested nothing.
    entries = json.loads(ALLOWLIST.read_text(encoding="utf-8"))["skips"]
    assert not [item for item in entries if item["test"].startswith("tests.test_environment_copy")]


def test_the_cloud_leg_must_run_every_test(workflow: dict[str, Any]) -> None:
    legs = workflow["jobs"]["e2e-unpinned-pdp"]["strategy"]["matrix"]["include"]
    assert {leg["pdp"]: leg["all-must-run"] for leg in legs} == {
        "latest PDP image": False,
        "cloud PDP": True,
    }
    (check,) = steps_running(workflow, "e2e-unpinned-pdp", "check_skipped_tests.py")
    assert check["env"]["ALL_MUST_RUN"] == "${{ matrix.all-must-run }}"
    assert "--no-skips" in check["run"]
