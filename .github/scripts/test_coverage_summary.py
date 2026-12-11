"""Tests for coverage_summary.sh and the test.yml jobs that feed it.

test.yml's `Coverage report` job runs the script on the coverage data the `pytest` and
e2e-unpinned-pdp jobs upload, downloaded to a directory per artifact. These tests run it in
a planted project: a small `permit` package, this repository's pyproject.toml, so coverage
reads its [tool.coverage] settings, and data files the dev group's coverage records there,
in a directory per artifact. They check what the job summary says when the data combines,
in full or in part, when there is none and when it cannot be read, with a stand-in coverage
for the failures real data cannot cause, and that the script exits 0 in each case and 1
without its data directory or summary file.
The last tests read test.yml with yq (mikefarah v4): every pytest run of the two jobs is
measured, each job puts its data in a directory named after its artifact and uploads it, and
the report job reads what they upload. They need bash, yq and coverage on PATH; `uv run`
puts the dev group's coverage there.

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
# The artifacts the data comes from, as the report job downloads them: one directory each.
PYDANTIC_V1 = "coverage-data-pytest-pydantic-v1"
PYDANTIC_V2 = "coverage-data-pytest-pydantic-v2"
UNPINNED_PDP = "coverage-data-e2e-unpinned-pdp-pdp-latest"
CORRUPT = "coverage_data.runner.9.Xcorrupt"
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


def measure(project: Path, module: str) -> None:
    """Measures a run of one module, as a test job measures a pytest run."""
    subprocess.run(  # noqa: S603 - coverage measures the planted project's run.py
        [tool("coverage"), "run", "run.py", module],
        cwd=project,
        env={"PATH": os.environ["PATH"]},
        capture_output=True,
        check=True,
    )


def record(project: Path, artifact_dir: Path, module: str) -> None:
    """Measures a run of one module.

    Moves the data file to `artifact_dir`, as the report job downloads an artifact's files.
    """
    artifact_dir.mkdir(parents=True, exist_ok=True)
    measure(project, module)
    (path,) = project.glob("coverage_data.*")
    path.rename(artifact_dir / path.name)


def record_both_lanes(project: Path, data_dir: Path) -> None:
    """A run of calc.py in one artifact and of full.py in another: 83.3% when both combine."""
    record(project, data_dir / PYDANTIC_V1, "calc")
    record(project, data_dir / PYDANTIC_V2, "full")


def plant_corrupt(artifact_dir: Path) -> None:
    """A data file coverage cannot read, in `artifact_dir`.

    Its content names the directory: combine deletes a file that repeats another's bytes as
    a duplicate, unread.
    """
    artifact_dir.mkdir(parents=True, exist_ok=True)
    (artifact_dir / CORRUPT).write_text(f"not a database: {artifact_dir}", encoding="utf-8")


def artifacts_line(*names: str) -> str:
    listed = ", ".join(f"`{name}`" for name in names)
    return f"Coverage data artifacts: {listed}.\n\n"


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


def test_the_summary_names_the_artifacts_and_has_the_total_and_the_files_no_test_ran(
    project: Path, tmp_path: Path
) -> None:
    data = tmp_path / "data"
    record_both_lanes(project, data)

    completed, summary = summarize(project, data)

    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert summary.startswith(f"{HEADING}{artifacts_line(PYDANTIC_V1, PYDANTIC_V2)}{TOTAL}\n")
    table = re.search(r"\| permit/calc\.py +\| +5 \| +1 \| +80\.0% \| +6 \|", summary)
    assert table, summary
    assert "full.py" not in summary
    assert summary.rstrip().endswith("</details>")
    # The per-file table goes to the step log too.
    assert re.search(r"permit/calc\.py +5 +1 +80\.0% +6", completed.stdout), completed.stdout


@pytest.mark.parametrize("layout", ["empty directory", "no directory", "empty artifact directory"])
def test_no_data_is_written_as_such(project: Path, tmp_path: Path, layout: str) -> None:
    # The report job's download step leaves no directory when no artifact matched.
    data = tmp_path / "data"
    if layout == "empty directory":
        data.mkdir()
    elif layout == "empty artifact directory":
        (data / PYDANTIC_V1).mkdir(parents=True)
        (data / PYDANTIC_V1 / "notes.txt").write_text("not data", encoding="utf-8")

    completed, summary = summarize(project, data)

    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert summary == f"{HEADING}{NO_DATA}"


def test_data_coverage_cannot_read_is_written_as_such(project: Path, tmp_path: Path) -> None:
    data = tmp_path / "data"
    plant_corrupt(data / PYDANTIC_V1)

    completed, summary = summarize(project, data)

    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert summary == f"{HEADING}{artifacts_line(PYDANTIC_V1)}{NOT_SUMMARIZED}"
    assert CORRUPT in completed.stderr


def test_an_artifact_without_data_files_is_not_named(project: Path, tmp_path: Path) -> None:
    data = tmp_path / "data"
    record_both_lanes(project, data)
    (data / UNPINNED_PDP).mkdir()
    (data / UNPINNED_PDP / "notes.txt").write_text("not data", encoding="utf-8")

    completed, summary = summarize(project, data)

    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert summary.startswith(f"{HEADING}{artifacts_line(PYDANTIC_V1, PYDANTIC_V2)}{TOTAL}\n")


@pytest.mark.parametrize(
    ("corrupt_in", "named", "left_out"),
    [
        (
            [UNPINNED_PDP],
            [UNPINNED_PDP, PYDANTIC_V1, PYDANTIC_V2],
            f"1 data file from `{UNPINNED_PDP}`",
        ),
        ([PYDANTIC_V2], [PYDANTIC_V1, PYDANTIC_V2], f"1 data file from `{PYDANTIC_V2}`"),
        (
            [PYDANTIC_V1, PYDANTIC_V2],
            [PYDANTIC_V1, PYDANTIC_V2],
            f"2 data files from `{PYDANTIC_V1}`, `{PYDANTIC_V2}`",
        ),
    ],
    ids=["in an artifact of its own", "next to usable data", "in two artifacts"],
)
def test_files_that_cannot_be_combined_are_named_by_artifact_and_left_out(
    project: Path, tmp_path: Path, corrupt_in: list[str], named: list[str], left_out: str
) -> None:
    data = tmp_path / "data"
    record_both_lanes(project, data)
    for artifact in corrupt_in:
        plant_corrupt(data / artifact)

    completed, summary = summarize(project, data)

    assert completed.returncode == 0, completed.stdout + completed.stderr
    # The usable data still combines in full: 83.3% needs both lanes.
    assert summary.startswith(
        f"{HEADING}{artifacts_line(*named)}"
        f"_Left out of the total: {left_out} that could not be combined; the step log says"
        f" why._\n\n{TOTAL}\n"
    ), summary
    for artifact in corrupt_in:
        assert str(data / artifact / CORRUPT) in completed.stderr


# Stands in for coverage: `report --format=total` prints $TOTAL, the call $FAIL names
# (combine, total, markdown or text) exits 1, and a combine that does not fail deletes the
# files it is given, as coverage's does.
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
if call == "combine":
    for path in args[1:]:
        os.remove(path)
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
    (data / PYDANTIC_V1).mkdir(parents=True)
    (data / PYDANTIC_V1 / "coverage_data.runner.1.Xa").write_text("", encoding="utf-8")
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
    assert summary == f"{HEADING}{artifacts_line(PYDANTIC_V1)}{NOT_SUMMARIZED}"


def test_a_table_that_cannot_be_written_is_written_as_such(
    project: Path, tmp_path: Path, stand_in_data: Path
) -> None:
    completed, summary = summarize(project, stand_in_data, stand_in(tmp_path, "markdown"))

    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert summary.startswith(f"{HEADING}{artifacts_line(PYDANTIC_V1)}{TOTAL}\n")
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


MOVE_STEP = "Put the coverage data in a directory named after its artifact"
UPLOAD_ROOT = "coverage-upload"


def upload_steps(workflow: dict[str, Any], job: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """The step that puts a job's data in its artifact's directory, and the upload after it."""
    steps: list[dict[str, Any]] = workflow["jobs"][job]["steps"]
    (index,) = [i for i, step in enumerate(steps) if step.get("name") == MOVE_STEP]
    return steps[index], steps[index + 1]


def run_move_step(
    step: dict[str, Any], checkout: Path, tmp_path: Path, artifact: str
) -> subprocess.CompletedProcess[str]:
    """Runs the step's script in `checkout` as GitHub runs a step with no `shell:`, `bash -e`.

    `artifact` stands for the ARTIFACT the step's env sets from the matrix.
    """
    assert "shell" not in step
    script = tmp_path / "move.sh"
    script.write_text(step["run"], encoding="utf-8")
    return subprocess.run(  # noqa: S603 - bash runs the workflow's own step script
        [tool("bash"), "--noprofile", "--norc", "-e", str(script)],
        cwd=checkout,
        env={"PATH": os.environ["PATH"], "ARTIFACT": artifact},
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.parametrize(
    ("job", "matrix_key"), [("pytest", "dependency-group"), ("e2e-unpinned-pdp", "env-suffix")]
)
def test_each_measured_job_uploads_its_data_whatever_its_tests_did(
    workflow: dict[str, Any], job: str, matrix_key: str
) -> None:
    move, upload = upload_steps(workflow, job)
    artifact = f"coverage-data-{job}-${{{{ matrix.{matrix_key} }}}}"
    for step in (move, upload):
        assert step["if"] == "${{ !cancelled() }}"
        # The report is advisory: neither step may fail the job.
        assert step["continue-on-error"] is True
    # The directory in the upload's root is named after the artifact.
    assert move["env"] == {"ARTIFACT": artifact}
    assert "actions/upload-artifact@" in upload["uses"]
    assert upload["with"] == {
        "name": artifact,
        "path": f"{UPLOAD_ROOT}/",
        "retention-days": 3,
        "if-no-files-found": "ignore",
    }


@pytest.mark.parametrize("job", MEASURED_JOBS)
def test_the_data_files_and_no_others_go_in_the_artifact_directory(
    workflow: dict[str, Any], tmp_path: Path, job: str
) -> None:
    move, _ = upload_steps(workflow, job)
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    data_files = ["coverage_data.runner.pid1.Xa.Hb", "coverage_data.runner.pid2.Xc.Hd"]
    for name in [*data_files, "pyproject.toml"]:
        (checkout / name).write_text("", encoding="utf-8")

    completed = run_move_step(move, checkout, tmp_path, PYDANTIC_V1)

    assert completed.returncode == 0, completed.stdout + completed.stderr
    files = {
        path.relative_to(checkout).as_posix() for path in checkout.rglob("*") if path.is_file()
    }
    assert files == {"pyproject.toml"} | {
        f"{UPLOAD_ROOT}/{PYDANTIC_V1}/{name}" for name in data_files
    }


@pytest.mark.parametrize("job", MEASURED_JOBS)
def test_no_data_leaves_nothing_to_upload(
    workflow: dict[str, Any], tmp_path: Path, job: str
) -> None:
    # No pytest run started, so no file: the upload finds nothing and uploads no artifact.
    move, _ = upload_steps(workflow, job)
    checkout = tmp_path / "checkout"
    checkout.mkdir()

    completed = run_move_step(move, checkout, tmp_path, PYDANTIC_V1)

    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert not (checkout / UPLOAD_ROOT).exists()


def test_the_summary_names_the_artifacts_the_jobs_upload(
    workflow: dict[str, Any], project: Path, tmp_path: Path
) -> None:
    # The upload's root is UPLOAD_ROOT, and merge-multiple downloads each artifact's tree
    # into the same directory: the report job reads UPLOAD_ROOT's layout, merged.
    for job, artifact, module in [
        ("pytest", PYDANTIC_V1, "calc"),
        ("e2e-unpinned-pdp", UNPINNED_PDP, "full"),
    ]:
        measure(project, module)
        move, _ = upload_steps(workflow, job)
        completed = run_move_step(move, project, tmp_path, artifact)
        assert completed.returncode == 0, completed.stdout + completed.stderr

    completed, summary = summarize(project, project / UPLOAD_ROOT)

    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert summary.startswith(f"{HEADING}{artifacts_line(UNPINNED_PDP, PYDANTIC_V1)}{TOTAL}\n")


def test_the_report_job_reads_what_the_measured_jobs_upload(workflow: dict[str, Any]) -> None:
    report = workflow["jobs"]["coverage-report"]
    assert report["needs"] == MEASURED_JOBS
    assert report["if"] == "${{ !cancelled() && github.event_name != 'release' }}"
    assert report["continue-on-error"] is True
    (install,) = [s for s in report["steps"] if s.get("name") == "Install coverage"]
    assert install["run"] == "uv sync --locked --only-group coverage"
    (download,) = [s for s in report["steps"] if "download-artifact" in str(s.get("uses", ""))]
    assert download["with"]["pattern"] == "coverage-data-*"
    # Each artifact holds its own directory, so merging them keeps a directory per artifact,
    # where download-artifact without merge-multiple puts a lone artifact's files in `path`.
    assert download["with"]["merge-multiple"] is True
    (summary,) = [s for s in report["steps"] if "coverage_summary.sh" in str(s.get("run", ""))]
    assert summary["run"].split() == [
        "uv",
        "run",
        "--locked",
        "--only-group",
        "coverage",
        ".github/scripts/coverage_summary.sh",
        download["with"]["path"],
    ]
