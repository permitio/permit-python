"""Tests for check_dist_contents.py and the two workflow steps that run it.

The script checks the wheel and sdist a build wrote: both must ship permit's
py.typed and _sync_types.pyi, and neither may ship a package beside permit. These
tests run it against wheels and sdists they write, then read the release build in
python-sdk-publish.yml and the compatibility job in test.yml with yq (mikefarah
v4) and check that both steps run this one script.

Run with:
uv run --only-dev pytest -c .github/scripts/pytest.ini .github/scripts/test_check_dist_contents.py
"""

from __future__ import annotations

import io
import json
import shutil
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parent / "check_dist_contents.py"
REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = REPO_ROOT / ".github" / "workflows"
CHECK_STEP = "Check the wheel and sdist contents"

VERSION = "3.1.0"
PACKAGE = ["permit/__init__.py", "permit/py.typed", "permit/_sync_types.pyi"]
DIST_INFO = [f"permit-{VERSION}.dist-info/{name}" for name in ("METADATA", "WHEEL", "RECORD")]
SDIST_FILES = ["PKG-INFO", "pyproject.toml", "README.md", "LICENSE"]
ERROR = "::error title=Wrong distribution contents::"


def write_wheel(dist: Path, names: list[str], version: str = VERSION) -> Path:
    wheel = dist / f"permit-{version}-py3-none-any.whl"
    with zipfile.ZipFile(wheel, "w") as wheel_file:
        for name in names:
            wheel_file.writestr(name, "")
    return wheel


def write_sdist(dist: Path, names: list[str], version: str = VERSION) -> Path:
    """Writes an sdist of empty files, and a directory entry for each name ending in /."""
    sdist = dist / f"permit-{version}.tar.gz"
    with tarfile.open(sdist, "w:gz") as sdist_file:
        for name in names:
            info = tarfile.TarInfo(name.rstrip("/"))
            if name.endswith("/"):
                info.type = tarfile.DIRTYPE
                sdist_file.addfile(info)
            else:
                sdist_file.addfile(info, io.BytesIO(b""))
    return sdist


def good_wheel(version: str = VERSION) -> list[str]:
    return [*PACKAGE, *(name.replace(VERSION, version) for name in DIST_INFO)]


def good_sdist(version: str = VERSION) -> list[str]:
    root = f"permit-{version}"
    return [f"{root}/", *(f"{root}/{name}" for name in SDIST_FILES + PACKAGE)]


def run_script(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 - runs the script under test with this Python
        [sys.executable, str(SCRIPT), *args],
        capture_output=True,
        text=True,
        check=False,
    )


def check(dist: Path) -> subprocess.CompletedProcess[str]:
    return run_script(str(dist))


def output(result: subprocess.CompletedProcess[str]) -> str:
    return result.stdout + result.stderr


def assert_fails(result: subprocess.CompletedProcess[str], *named: str) -> None:
    """The check failed with an error annotation that names each of `named`."""
    assert result.returncode == 1, output(result)
    assert ERROR in result.stdout, result.stdout
    for name in named:
        assert name in result.stdout, result.stdout


@pytest.fixture
def dist(tmp_path: Path) -> Path:
    directory = tmp_path / "dist"
    directory.mkdir()
    return directory


def test_a_good_wheel_and_sdist_pass(dist: Path) -> None:
    write_wheel(dist, good_wheel())
    write_sdist(dist, good_sdist())

    result = check(dist)

    assert result.returncode == 0, output(result)
    shipped = "ships permit/py.typed and permit/_sync_types.pyi and no package beside permit"
    assert result.stdout == (
        f"permit-{VERSION}-py3-none-any.whl {shipped}\npermit-{VERSION}.tar.gz {shipped}\n"
    )
    assert result.stderr == ""


def test_a_prerelease_version_passes(dist: Path) -> None:
    write_wheel(dist, good_wheel("3.1.0rc1"), "3.1.0rc1")
    write_sdist(dist, good_sdist("3.1.0rc1"), "3.1.0rc1")

    result = check(dist)

    assert result.returncode == 0, output(result)


@pytest.mark.parametrize("dropped", ["permit/py.typed", "permit/_sync_types.pyi"])
def test_a_wheel_without_a_typing_file_fails(dist: Path, dropped: str) -> None:
    wheel = write_wheel(dist, [name for name in good_wheel() if name != dropped])
    write_sdist(dist, good_sdist())

    assert_fails(check(dist), wheel.name, dropped)


@pytest.mark.parametrize("dropped", ["permit/py.typed", "permit/_sync_types.pyi"])
def test_an_sdist_without_a_typing_file_fails(dist: Path, dropped: str) -> None:
    write_wheel(dist, good_wheel())
    sdist = write_sdist(dist, [name for name in good_sdist() if not name.endswith(dropped)])

    assert_fails(check(dist), sdist.name, dropped)


@pytest.mark.parametrize(
    ("stray", "named"),
    [
        ("tests/__init__.py", "tests"),
        ("conftest.py", "conftest.py"),
        ("permit-3.0.0.dist-info/METADATA", "permit-3.0.0.dist-info"),
    ],
)
def test_a_wheel_with_something_beside_permit_fails(dist: Path, stray: str, named: str) -> None:
    wheel = write_wheel(dist, [*good_wheel(), stray])
    write_sdist(dist, good_sdist())

    assert_fails(check(dist), wheel.name, named)


def test_an_sdist_with_a_directory_beside_permit_fails(dist: Path) -> None:
    write_wheel(dist, good_wheel())
    sdist = write_sdist(dist, [*good_sdist(), f"permit-{VERSION}/tests/test_x.py"])

    assert_fails(check(dist), sdist.name, "['tests']")


@pytest.mark.parametrize(
    "stray",
    [
        ["tests/__init__.py", "conftest.py"],
        ["tests/"],
        ["permit-3.0.0/permit/__init__.py"],
        ["/permit-3.1.0/permit/__init__.py"],
        ["./permit-3.1.0/tests/__init__.py"],
    ],
    ids=["archive-root files", "archive-root directory", "another root", "absolute", "dot root"],
)
def test_an_sdist_with_an_entry_outside_its_root_directory_fails(
    dist: Path, stray: list[str]
) -> None:
    # Every sdist entry sits under permit-<version>/. One outside it would reach a
    # consumer who unpacks the sdist, and the check below the root never sees it.
    write_wheel(dist, good_wheel())
    sdist = write_sdist(dist, [*good_sdist(), *stray])

    assert_fails(
        check(dist),
        sdist.name,
        f"outside its permit-{VERSION}/ directory",
        *(name.rstrip("/") for name in stray),
    )


@pytest.mark.parametrize(
    ("wheels", "sdists"),
    [(0, 1), (1, 0), (2, 1), (1, 2), (0, 0)],
)
def test_anything_but_one_wheel_and_one_sdist_fails(dist: Path, wheels: int, sdists: int) -> None:
    for version in ["3.1.0", "3.1.1"][:wheels]:
        write_wheel(dist, good_wheel(version), version)
    for version in ["3.1.0", "3.1.1"][:sdists]:
        write_sdist(dist, good_sdist(version), version)

    assert_fails(check(dist), f"expected one wheel and one sdist in {dist}")


def test_a_wheel_and_an_sdist_that_both_fail_are_both_reported(dist: Path) -> None:
    wheel = write_wheel(dist, [*good_wheel(), "tests/__init__.py"])
    sdist = write_sdist(dist, [*good_sdist(), "tests/__init__.py"])

    assert_fails(check(dist), wheel.name, sdist.name)


@pytest.mark.parametrize("corrupt", ["wheel", "sdist"])
def test_an_artifact_that_cannot_be_read_fails(dist: Path, corrupt: str) -> None:
    wheel = write_wheel(dist, good_wheel())
    sdist = write_sdist(dist, good_sdist())
    broken = wheel if corrupt == "wheel" else sdist
    broken.write_bytes(b"not an archive")

    result = check(dist)

    assert_fails(result, f"cannot read {broken.name}")
    assert "Traceback" not in output(result)


@pytest.mark.parametrize("args", [[], ["dist", "more"]])
def test_anything_but_one_argument_is_a_usage_error(args: list[str]) -> None:
    result = run_script(*args)

    assert result.returncode == 2
    assert result.stdout == "::error title=Usage::check_dist_contents.py DIST\n"


# --- the two workflow steps -----------------------------------------------------


def read_workflow(path: Path) -> dict[str, object]:
    yq = shutil.which("yq")
    if yq is None:
        pytest.fail("yq is not on PATH; these tests read the workflows with it")
    completed = subprocess.run(  # noqa: S603 - yq reads the workflow file under test
        [yq, "-o=json", ".", str(path)],
        capture_output=True,
        text=True,
        check=True,
    )
    workflow: dict[str, object] = json.loads(completed.stdout)
    return workflow


@pytest.mark.parametrize(
    ("workflow", "job"),
    [("python-sdk-publish.yml", "build"), ("test.yml", "compatibility")],
)
def test_the_release_build_and_the_pull_request_check_run_this_script(
    workflow: str, job: str
) -> None:
    # One copy of the check: a pull request that passes it cannot build artifacts the
    # release then rejects, and loosening it shows in both places.
    jobs = read_workflow(WORKFLOWS / workflow)["jobs"]
    assert isinstance(jobs, dict)
    steps = [step for step in jobs[job]["steps"] if step.get("name") == CHECK_STEP]
    assert len(steps) == 1, f"expected one {CHECK_STEP!r} step in {workflow} {job}"
    run = steps[0]["run"]
    assert "python .github/scripts/check_dist_contents.py " in run
    assert "<<" not in run, f"{workflow} {job} still holds its own copy of the check"
