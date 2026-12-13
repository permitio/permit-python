"""Tests for check_release_version.py and the publish workflow step that runs it.

The script fails a release whose tag names another version than the one
pyproject.toml declares at the tagged commit. These tests run it as the build job
of python-sdk-publish.yml does, against planted pyproject.toml files. The last
tests read that job with yq (mikefarah v4), check that the step runs before the
version is set and the package built, and run the step's bash with a stand-in for
`uv run --no-project python` that runs the script with this Python. They also run
the step after it, which fails a release while SECURITY.md still holds the
YYYY-MM-DD placeholder for the date 3.x security fixes end.

Run with:
uv run --only-dev pytest -c .github/scripts/pytest.ini .github/scripts/test_check_release_version.py
"""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Any

import pytest

SCRIPT = Path(__file__).parent / "check_release_version.py"
REPO_ROOT = Path(__file__).resolve().parents[2]
PUBLISH_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "python-sdk-publish.yml"
CHECK_STEP = "Check the release tag against pyproject.toml"

sys.path.insert(0, str(Path(__file__).parent))

import check_release_version  # noqa: E402 - importable only once sys.path has its directory

MISMATCH = "::error title=Release tag does not match pyproject.toml::"
INVALID_TAG = "::error title=Invalid release tag::"
UNREADABLE = "::error title=Unreadable project version::"


def plant_pyproject(directory: Path, project: str) -> Path:
    pyproject = directory / "pyproject.toml"
    pyproject.write_text(f'[build-system]\nrequires = ["uv_build"]\n\n{project}', encoding="utf-8")
    return pyproject


def with_version(directory: Path, version: str) -> Path:
    return plant_pyproject(directory, f'[project]\nname = "permit"\nversion = "{version}"\n')


def run_script(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 - runs the script under test with this Python
        [sys.executable, str(SCRIPT), *args],
        capture_output=True,
        text=True,
        check=False,
    )


def check(tag: str, pyproject: Path) -> subprocess.CompletedProcess[str]:
    return run_script(tag, str(pyproject))


def test_a_tag_that_names_the_declared_version_passes(tmp_path: Path) -> None:
    pyproject = with_version(tmp_path, "3.1.0")

    result = check("v3.1.0", pyproject)

    assert result.returncode == 0, result.stdout
    assert result.stdout == f"The release tag 'v3.1.0' matches version 3.1.0 in {pyproject}.\n"
    assert result.stderr == ""


@pytest.mark.parametrize("tag", ["3.1.0", "3.1.0rc1", "3.1.0.post1", "3.2.0"])
def test_a_tag_without_the_v_fails_before_the_version_is_compared(tmp_path: Path, tag: str) -> None:
    # The pypi environment deploys only from tags matching v[0-9]*.
    result = check(tag, with_version(tmp_path, "3.1.0"))

    assert result.returncode == 1
    assert result.stdout == (
        f"{INVALID_TAG}{tag!r} has no v prefix. The pypi environment deploys only from tags "
        f"matching v[0-9]*, so this release would build and then fail to publish. Use v{tag}.\n"
    )


@pytest.mark.parametrize(
    "tag", ["v3.1.0rc1", "v3.1.0.post1", "v3.1.0b2", "v3.1.0.dev0", "v3.1.0a1.post2.dev3"]
)
def test_the_suffix_of_a_tag_is_not_compared(tmp_path: Path, tag: str) -> None:
    result = check(tag, with_version(tmp_path, "3.1.0"))

    assert result.returncode == 0, result.stdout


def test_the_suffix_of_the_declared_version_is_not_compared(tmp_path: Path) -> None:
    result = check("v3.1.0", with_version(tmp_path, "3.1.0rc1"))

    assert result.returncode == 0, result.stdout


@pytest.mark.parametrize(
    ("tag", "declared", "named"),
    [
        ("v3.1.0", "3.0.0", "3.1.0"),
        ("v3.1.1rc1", "3.1.0", "3.1.1"),
        ("v13.1.0", "3.1.0", "13.1.0"),
        ("v3.1.0", "3.1.01", "3.1.0"),
        ("v3.10.0", "3.1.0", "3.10.0"),
    ],
)
def test_a_tag_that_names_another_version_fails(
    tmp_path: Path, tag: str, declared: str, named: str
) -> None:
    pyproject = with_version(tmp_path, declared)

    result = check(tag, pyproject)

    assert result.returncode == 1
    assert result.stdout == (
        f"{MISMATCH}The release tag {tag!r} names version {named}, but {pyproject} at this "
        f"commit declares {declared}. Bump the version in a pull request (uv version --no-sync "
        f"{named}), merge it, and create the release with its tag on that commit.\n"
    )


@pytest.mark.parametrize(
    "tag",
    [
        "",
        "v",
        "3.1",
        "v3",
        "release-3.1.0",
        "3.1.0-rc.1",
        "3.1.0+local",
        "V3.1.0",
        "vv3.1.0",
        "v3.1.0-rc.1",
        "v3.1.0+local",
        "v3.1.0rc1\n",
        "v3.1.0\n::warning::a second command",
        " v3.1.0",
        "v3.1.0 ",
        "v٣.1.0",
        # A leading zero names another version than the text says.
        "v03.1.0",
        "v3.01.0",
        "v3.1.01",
        "03.1.0",
        # Not a version as PEP 440 normalizes it. A fourth number would publish a final
        # release, 3.1.0.1, from a commit that declares 3.1.0.
        "v3.1.0.1",
        "v3.1.0.0",
        "v3.1.0foo",
        "v3.1.0.",
        "v3.1.0rc",
        "v3.1.0c1",
        "v3.1.0rc01",
        "v3.1.0post1",
        "v3.1.0.post1rc1",
        "3.1.0.1",
    ],
    ids=repr,
)
def test_a_tag_not_in_the_release_form_fails(tmp_path: Path, tag: str) -> None:
    result = check(tag, with_version(tmp_path, "3.1.0"))

    assert result.returncode == 1
    assert result.stdout.startswith(INVALID_TAG)
    assert len(result.stdout.splitlines()) == 1, "the message must be one workflow command"


def test_a_message_cannot_start_another_workflow_command() -> None:
    assert check_release_version.annotation_text("50%\r\n::warning::x") == (
        "50%25%0D%0A::warning::x"
    )


@pytest.mark.parametrize(
    "project",
    [
        "",
        '[project]\nname = "permit"\ndynamic = ["version"]\n',
        '[project]\nname = "permit"\nversion = 3\n',
        '[project]\nname = "permit"\nversion = "three"\n',
        '[project]\nname = "permit"\nversion = "3.1"\n',
        'project = "permit"\n',
        "[project\n",
    ],
    ids=[
        "no-project-table",
        "dynamic-version",
        "not-a-string",
        "not-a-version",
        "no-patch-number",
        "project-not-a-table",
        "invalid-toml",
    ],
)
def test_a_project_without_a_version_to_compare_exits_2(tmp_path: Path, project: str) -> None:
    result = check("v3.1.0", plant_pyproject(tmp_path, project))

    assert result.returncode == 2
    assert result.stdout.startswith(UNREADABLE)


def test_a_missing_pyproject_exits_2(tmp_path: Path) -> None:
    result = check("v3.1.0", tmp_path / "pyproject.toml")

    assert result.returncode == 2
    assert result.stdout.startswith(f"{UNREADABLE}cannot read {tmp_path / 'pyproject.toml'}")


@pytest.mark.parametrize("args", [[], ["v3.1.0"], ["v3.1.0", "pyproject.toml", "extra"]])
def test_a_wrong_number_of_arguments_exits_2(args: list[str]) -> None:
    result = run_script(*args)

    assert result.returncode == 2
    assert result.stdout == "::error title=Usage::check_release_version.py TAG PYPROJECT\n"


def test_the_check_reads_the_committed_pyproject() -> None:
    pyproject = REPO_ROOT / "pyproject.toml"
    version = tomllib.loads(pyproject.read_text(encoding="utf-8"))["project"]["version"]

    assert check(f"v{version}", pyproject).returncode == 0
    assert check("v0.0.0", pyproject).returncode == 1


# --- the publish workflow -------------------------------------------------------------


def tool(name: str) -> str:
    path = shutil.which(name)
    if path is None:
        pytest.fail(f"{name} is not on PATH; these tests read the publish workflow with it")
    return path


@pytest.fixture(scope="module")
def build_steps() -> list[dict[str, Any]]:
    completed = subprocess.run(  # noqa: S603 - yq reads the workflow file under test
        [tool("yq"), "-o=json", ".jobs.build.steps", str(PUBLISH_WORKFLOW)],
        capture_output=True,
        text=True,
        check=True,
    )
    steps: list[dict[str, Any]] = json.loads(completed.stdout)
    return steps


def step_index(steps: list[dict[str, Any]], name: str) -> int:
    indexes = [index for index, step in enumerate(steps) if step.get("name") == name]
    assert len(indexes) == 1, f"expected one build step named {name!r}, found {len(indexes)}"
    return indexes[0]


def test_the_build_job_checks_the_tag_before_it_sets_the_version_or_builds(
    build_steps: list[dict[str, Any]],
) -> None:
    check_at = step_index(build_steps, CHECK_STEP)

    assert step_index(build_steps, "Checkout code") < check_at
    assert check_at < step_index(build_steps, "Set version from release tag")
    assert check_at < step_index(build_steps, "Build Python package")
    step = build_steps[check_at]
    # Nothing may skip the check or let the job go on past its failure.
    assert "if" not in step
    assert "continue-on-error" not in step
    # The tag reaches the shell through the environment, never as a template expression.
    assert step["env"] == {"RELEASE_TAG": "${{ github.event.release.tag_name }}"}
    assert "${{" not in step["run"]


def uv_stand_in(directory: Path) -> Path:
    """A `uv` that runs `uv run --no-project python ARGS` as this Python with ARGS."""
    bin_dir = directory / "bin"
    bin_dir.mkdir()
    uv = bin_dir / "uv"
    uv.write_text(
        "#!/bin/sh\n"
        'if [ "$1 $2 $3" != "run --no-project python" ]; then\n'
        '  echo "unexpected uv call: $*" >&2\n'
        "  exit 97\n"
        "fi\n"
        "shift 3\n"
        f'exec {shlex.quote(sys.executable)} "$@"\n',
        encoding="utf-8",
    )
    uv.chmod(0o755)
    return bin_dir


def run_check_step(
    build_steps: list[dict[str, Any]], tmp_path: Path, tag: str
) -> subprocess.CompletedProcess[str]:
    """Runs the step as `shell: bash` does, in a checkout whose pyproject.toml says 3.1.0."""
    step = build_steps[step_index(build_steps, CHECK_STEP)]
    assert step["shell"] == "bash"
    checkout = tmp_path / "checkout"
    (checkout / ".github" / "scripts").mkdir(parents=True)
    shutil.copy(SCRIPT, checkout / ".github" / "scripts" / SCRIPT.name)
    with_version(checkout, "3.1.0")
    script = tmp_path / "step.sh"
    script.write_text(step["run"], encoding="utf-8")
    path = f"{uv_stand_in(tmp_path)}{os.pathsep}{os.environ['PATH']}"
    return subprocess.run(  # noqa: S603 - bash runs the workflow's own step script
        [tool("bash"), "--noprofile", "--norc", "-eo", "pipefail", str(script)],
        env={"PATH": path, "RELEASE_TAG": tag},
        cwd=checkout,
        capture_output=True,
        text=True,
        check=False,
    )


def test_the_step_passes_a_tag_that_names_the_declared_version(
    build_steps: list[dict[str, Any]], tmp_path: Path
) -> None:
    result = run_check_step(build_steps, tmp_path, "v3.1.0")

    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout == "The release tag 'v3.1.0' matches version 3.1.0 in pyproject.toml.\n"


@pytest.mark.parametrize(
    ("tag", "annotation"),
    [("v3.2.0", MISMATCH), ("3.1.0", INVALID_TAG), ("v3.1.0 && echo injected", INVALID_TAG)],
)
def test_the_step_fails_a_tag_the_script_rejects(
    build_steps: list[dict[str, Any]], tmp_path: Path, tag: str, annotation: str
) -> None:
    result = run_check_step(build_steps, tmp_path, tag)

    assert result.returncode == 1, result.stdout + result.stderr
    assert result.stdout.startswith(annotation)
    assert "injected\n" not in result.stdout


PLACEHOLDER_STEP = "Check SECURITY.md has no date placeholder"


def test_the_build_job_checks_security_md_before_it_builds(
    build_steps: list[dict[str, Any]],
) -> None:
    placeholder_at = step_index(build_steps, PLACEHOLDER_STEP)

    assert step_index(build_steps, "Checkout code") < placeholder_at
    assert placeholder_at < step_index(build_steps, "Build Python package")
    step = build_steps[placeholder_at]
    assert "if" not in step
    assert "continue-on-error" not in step
    assert "${{" not in step["run"]


def run_placeholder_step(
    build_steps: list[dict[str, Any]], tmp_path: Path, security_md: str | None
) -> subprocess.CompletedProcess[str]:
    """Runs the step as `shell: bash` does, in a checkout with this SECURITY.md, or none."""
    step = build_steps[step_index(build_steps, PLACEHOLDER_STEP)]
    assert step["shell"] == "bash"
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    if security_md is not None:
        (checkout / "SECURITY.md").write_text(security_md, encoding="utf-8")
    script = tmp_path / "step.sh"
    script.write_text(step["run"], encoding="utf-8")
    return subprocess.run(  # noqa: S603 - bash runs the workflow's own step script
        [tool("bash"), "--noprofile", "--norc", "-eo", "pipefail", str(script)],
        env={"PATH": os.environ["PATH"]},
        cwd=checkout,
        capture_output=True,
        text=True,
        check=False,
    )


def test_the_step_passes_a_security_md_with_the_date(
    build_steps: list[dict[str, Any]], tmp_path: Path
) -> None:
    security_md = "| 3.2.x   | Security fixes until 2027-12-31 |\n"

    result = run_placeholder_step(build_steps, tmp_path, security_md)

    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout == ""


def test_the_step_fails_a_security_md_with_the_placeholder(
    build_steps: list[dict[str, Any]], tmp_path: Path
) -> None:
    security_md = "# Security\n\n| 3.2.x   | Security fixes until YYYY-MM-DD |\n"

    result = run_placeholder_step(build_steps, tmp_path, security_md)

    assert result.returncode == 1, result.stdout + result.stderr
    assert result.stdout.startswith("3:| 3.2.x   | Security fixes until YYYY-MM-DD |\n")
    assert "::error title=Date placeholder in SECURITY.md::Replace YYYY-MM-DD" in result.stdout


def test_the_step_fails_without_a_security_md(
    build_steps: list[dict[str, Any]], tmp_path: Path
) -> None:
    result = run_placeholder_step(build_steps, tmp_path, None)

    assert result.returncode == 1, result.stdout + result.stderr
    assert "::error title=Unreadable SECURITY.md::" in result.stdout
