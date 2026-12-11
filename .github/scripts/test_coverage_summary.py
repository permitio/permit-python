"""Tests for coverage_summary.sh and the test.yml jobs that feed it.

test.yml's `Coverage report` job runs the script on the coverage data the `pytest` and
e2e-unpinned-pdp jobs upload. These tests run it in a planted project: a small `permit`
package, this repository's pyproject.toml, so coverage reads its [tool.coverage] settings,
and data files the dev group's coverage records there. They check what the job summary says
when the data combines, when there is none and when it cannot be read, with a stand-in
coverage for the failures real data cannot cause, and that the script exits 0 in each case
and 1 without its data directory or summary file.
The last tests read test.yml with yq (mikefarah v4): every pytest run of the two jobs is
measured, each job uploads its data, and the report job reads what they upload. They need
bash, yq and coverage on PATH; `uv run` puts the dev group's coverage there.

Run with:
uv run --only-dev pytest -c .github/scripts/pytest.ini .github/scripts/test_coverage_summary.py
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

SCRIPTS = Path(__file__).parent
REPO_ROOT = SCRIPTS.parents[1]
SCRIPT = SCRIPTS / "coverage_summary.sh"
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "test.yml"
HEADING = "## Coverage report\n\n"
NO_DATA = "_No coverage data was uploaded: no test job got as far as running pytest._\n"
NOT_SUMMARIZED = "_Coverage data was found but could not be summarized; the step log says why._\n"
# Five statements, four of which run: line 6 does not. With full.py's one statement, five of
# the package's six run, but only in the data of a run of each module combined: alone, a
# run of calc.py leaves full.py at 0% (66.7% in all), and a run of full.py leaves calc.py
# at 0% (16.7%).
CALC = """def covered():
    return 1


def uncovered():
    return 2


covered()
"""
TOTAL = "**Total line coverage: 83.3%**"


def tool(name: str) -> str:
    path = shutil.which(name)
    if path is None:
        pytest.fail(f"{name} is not on PATH; these tests need it")
    return path


@pytest.fixture
def project(tmp_path: Path) -> Path:
    """A checkout as the report job has it: the coverage settings and the measured sources."""
    root = tmp_path / "project"
    package = root / "permit"
    package.mkdir(parents=True)
    shutil.copy(REPO_ROOT / "pyproject.toml", root / "pyproject.toml")
    (package / "__init__.py").write_text("", encoding="utf-8")
    (package / "calc.py").write_text(CALC, encoding="utf-8")
    (package / "full.py").write_text("VALUE = 1\n", encoding="utf-8")
    (root / "run.py").write_text(
        "import importlib\nimport sys\n\nimportlib.import_module(f'permit.{sys.argv[1]}')\n",
        encoding="utf-8",
    )
    return root


def record(project: Path, data_dir: Path) -> None:
    """Measures a run of each module, as a test job measures its pytest runs.

    Moves the two data files to `data_dir`, as the report job downloads them.
    """
    data_dir.mkdir(exist_ok=True)
    for module in ("calc", "full"):
        subprocess.run(  # noqa: S603 - coverage measures the planted project's run.py
            [tool("coverage"), "run", "run.py", module],
            cwd=project,
            env={"PATH": os.environ["PATH"]},
            capture_output=True,
            check=True,
        )
    files = sorted(project.glob("coverage_data.*"))
    assert len(files) == 2, files
    for path in files:
        path.rename(data_dir / path.name)


def summarize(
    project: Path, data_dir: Path, extra_env: dict[str, str] | None = None
) -> tuple[subprocess.CompletedProcess[str], str]:
    """Runs the script from the project's root, as the report job does from the checkout's.

    Returns the run and what it appended to the job summary.
    """
    summary = project / "summary.md"
    summary.write_text("", encoding="utf-8")
    env = {"PATH": os.environ["PATH"], "GITHUB_STEP_SUMMARY": str(summary), **(extra_env or {})}
    completed = subprocess.run(  # noqa: S603 - bash runs the script under test
        [tool("bash"), "--noprofile", "--norc", str(SCRIPT), str(data_dir)],
        cwd=project,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    return completed, summary.read_text(encoding="utf-8")


def test_the_summary_has_the_total_and_the_files_with_lines_no_test_ran(
    project: Path, tmp_path: Path
) -> None:
    data = tmp_path / "data"
    record(project, data)

    completed, summary = summarize(project, data)

    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert summary.startswith(f"{HEADING}{TOTAL}\n")
    table = re.search(r"\| permit/calc\.py +\| +5 \| +1 \| +80\.0% \| +6 \|", summary)
    assert table, summary
    assert "full.py" not in summary
    assert summary.rstrip().endswith("</details>")
    # The per-file table goes to the step log too.
    assert re.search(r"permit/calc\.py +5 +1 +80\.0% +6", completed.stdout), completed.stdout


@pytest.mark.parametrize("make_dir", [True, False], ids=["empty directory", "no directory"])
def test_no_data_is_written_as_such(project: Path, tmp_path: Path, *, make_dir: bool) -> None:
    # The report job's download step leaves no directory when no artifact matched.
    data = tmp_path / "data"
    if make_dir:
        data.mkdir()

    completed, summary = summarize(project, data)

    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert summary == f"{HEADING}{NO_DATA}"


def test_data_coverage_cannot_read_is_written_as_such(project: Path, tmp_path: Path) -> None:
    data = tmp_path / "data"
    data.mkdir()
    (data / "coverage_data.runner.1.Xcorrupt").write_text("not a database", encoding="utf-8")

    completed, summary = summarize(project, data)

    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert summary == f"{HEADING}{NOT_SUMMARIZED}"
    assert "coverage_data.runner.1.Xcorrupt" in completed.stderr


def test_a_corrupt_file_leaves_the_rest_of_the_data_summarized(
    project: Path, tmp_path: Path
) -> None:
    data = tmp_path / "data"
    record(project, data)
    (data / "coverage_data.runner.3.Xcorrupt").write_text("not a database", encoding="utf-8")

    completed, summary = summarize(project, data)

    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert summary.startswith(f"{HEADING}{TOTAL}\n")
    assert "coverage_data.runner.3.Xcorrupt" in completed.stderr


# Stands in for coverage: `report --format=total` prints $TOTAL, and the call $FAIL names
# (combine, total, markdown or text) exits 1.
STAND_IN = """
import os
import sys

args = sys.argv[1:]
if args[0] == "combine":
    call = "combine"
else:
    call = {
        "report --format=total": "total",
        "report --format=markdown --skip-covered": "markdown",
        "report --skip-covered": "text",
    }[" ".join(args)]
if os.environ["FAIL"] == call:
    sys.exit(1)
print(os.environ["TOTAL"] if call == "total" else f"the {call} output")
"""


def stand_in(tmp_path: Path, fail: str = "", total: str = "83.3") -> dict[str, str]:
    """Puts the stand-in coverage first on PATH; returns the environment it reads."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    coverage = bin_dir / "coverage"
    coverage.write_text(f"#!{sys.executable}\n{STAND_IN}", encoding="utf-8")
    coverage.chmod(0o755)
    return {"PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "FAIL": fail, "TOTAL": total}


@pytest.fixture
def stand_in_data(tmp_path: Path) -> Path:
    """A data file for the stand-in to be called on; it never reads it."""
    data = tmp_path / "data"
    data.mkdir()
    (data / "coverage_data.runner.1.Xa").write_text("", encoding="utf-8")
    return data


@pytest.mark.parametrize(
    ("fail", "total"),
    [("combine", "83.3"), ("total", "83.3"), ("", "No data to report."), ("", "")],
    ids=["combine fails", "total fails", "total is text", "total is empty"],
)
def test_a_total_that_cannot_be_read_is_written_as_such(
    project: Path, tmp_path: Path, stand_in_data: Path, fail: str, total: str
) -> None:
    completed, summary = summarize(project, stand_in_data, stand_in(tmp_path, fail, total))

    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert summary == f"{HEADING}{NOT_SUMMARIZED}"


def test_a_table_that_cannot_be_written_is_written_as_such(
    project: Path, tmp_path: Path, stand_in_data: Path
) -> None:
    completed, summary = summarize(project, stand_in_data, stand_in(tmp_path, "markdown"))

    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert summary.startswith(f"{HEADING}{TOTAL}\n")
    assert "_The per-file table could not be written._" in summary
    assert summary.rstrip().endswith("</details>")


def test_a_table_that_cannot_be_printed_to_the_log_says_so(
    project: Path, tmp_path: Path, stand_in_data: Path
) -> None:
    completed, summary = summarize(project, stand_in_data, stand_in(tmp_path, "text"))

    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert "the markdown output" in summary
    assert "The per-file table could not be printed to the log." in completed.stderr


@pytest.mark.parametrize(
    ("args", "env", "message"),
    [
        ([], {"GITHUB_STEP_SUMMARY": "summary.md"}, "usage: coverage_summary.sh DATA_DIR"),
        (["data"], {}, "GITHUB_STEP_SUMMARY is required"),
    ],
    ids=["no data directory", "no summary file"],
)
def test_a_call_without_its_inputs_fails(
    tmp_path: Path, args: list[str], env: dict[str, str], message: str
) -> None:
    completed = subprocess.run(  # noqa: S603 - bash runs the script under test
        [tool("bash"), "--noprofile", "--norc", str(SCRIPT), *args],
        cwd=tmp_path,
        env={"PATH": os.environ["PATH"], **env},
        capture_output=True,
        text=True,
        check=False,
    )

    assert completed.returncode == 1
    assert message in completed.stderr
    assert not (tmp_path / "summary.md").exists()


# --- the jobs in test.yml ----------------------------------------------------------

MEASURED_JOBS = ["pytest", "e2e-unpinned-pdp"]
PYTEST_RUN = re.compile(r"uv run --no-sync (?P<prefix>.*?)pytest\b")


@pytest.fixture(scope="module")
def workflow() -> dict[str, Any]:
    completed = subprocess.run(  # noqa: S603 - yq reads the workflow file under test
        [tool("yq"), "-o=json", ".", str(WORKFLOW)], capture_output=True, text=True, check=True
    )
    loaded: dict[str, Any] = json.loads(completed.stdout)
    return loaded


@pytest.mark.parametrize("job", MEASURED_JOBS)
def test_every_pytest_run_of_the_suite_is_measured(workflow: dict[str, Any], job: str) -> None:
    prefixes = [
        match["prefix"]
        for step in workflow["jobs"][job]["steps"]
        for match in PYTEST_RUN.finditer(str(step.get("run", "")))
    ]
    assert prefixes, f"no step of {job} runs pytest"
    assert set(prefixes) == {"coverage run -m "}, prefixes


@pytest.mark.parametrize(
    ("job", "matrix_key"), [("pytest", "dependency-group"), ("e2e-unpinned-pdp", "env-suffix")]
)
def test_each_measured_job_uploads_its_data_whatever_its_tests_did(
    workflow: dict[str, Any], job: str, matrix_key: str
) -> None:
    (upload,) = [
        step
        for step in workflow["jobs"][job]["steps"]
        if str(step.get("with", {}).get("name", "")).startswith("coverage-data-")
    ]
    assert upload["if"] == "${{ !cancelled() }}"
    # The report is advisory: a failed upload must not fail the job.
    assert upload["continue-on-error"] is True
    assert upload["with"] == {
        "name": f"coverage-data-{job}-${{{{ matrix.{matrix_key} }}}}",
        "path": "coverage_data.*",
        "retention-days": 3,
        "if-no-files-found": "ignore",
    }


def test_the_report_job_reads_what_the_measured_jobs_upload(workflow: dict[str, Any]) -> None:
    report = workflow["jobs"]["coverage-report"]
    assert report["needs"] == MEASURED_JOBS
    assert report["if"] == "${{ !cancelled() && github.event_name != 'release' }}"
    assert report["continue-on-error"] is True
    (download,) = [s for s in report["steps"] if "download-artifact" in str(s.get("uses", ""))]
    assert download["with"]["pattern"] == "coverage-data-*"
    assert download["with"]["merge-multiple"] is True
    (summary,) = [s for s in report["steps"] if "coverage_summary.sh" in str(s.get("run", ""))]
    assert summary["run"].split() == [
        "uv",
        "run",
        "--frozen",
        "--only-group",
        "coverage",
        ".github/scripts/coverage_summary.sh",
        download["with"]["path"],
    ]
