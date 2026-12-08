"""ty, run on planted type errors with this repository's ``[tool.ty]`` settings.

The ty hook in .pre-commit-config.yaml passing shows only that ty reported nothing. These
tests copy pyproject.toml into a scratch project, plant files in it and run ty there as the
hook runs it, ``ty check`` with no file names, to show that the settings make ty check every
directory they name, skip the paths they exclude, fail on a warning, check for Python 3.10
and leave a ``# type: ignore`` comment to mypy.
"""

import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

if sys.version_info >= (3, 11):
    import tomllib
else:
    import tomli as tomllib

REPO_ROOT = Path(__file__).resolve().parents[1]
PYPROJECT = REPO_ROOT / "pyproject.toml"
CLEAN = "checked: int = 1\n"
TYPE_ERROR = 'checked: int = "not an int"\n'


def load_pyproject() -> dict[str, Any]:
    with PYPROJECT.open("rb") as file:
        pyproject: dict[str, Any] = tomllib.load(file)
    return pyproject


TY_SRC: dict[str, list[str]] = load_pyproject()["tool"]["ty"]["src"]


def plant(path: Path, source: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source)


def run_ty(project: Path) -> subprocess.CompletedProcess[str]:
    """``ty check`` in ``project``, as the hook runs it, apart from user-level ty settings."""
    env = {name: value for name, value in os.environ.items() if not name.startswith("TY_")}
    env["XDG_CONFIG_HOME"] = str(project / "no-user-config")
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "ty",
            "check",
            "--python",
            sys.executable,
            "--output-format",
            "concise",
            "--color",
            "never",
        ],
        cwd=project,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.fixture
def project(tmp_path: Path) -> Path:
    """A scratch project: this repository's pyproject.toml, a clean file in each checked dir."""
    shutil.copyfile(PYPROJECT, tmp_path / "pyproject.toml")
    for directory in TY_SRC["include"]:
        plant(tmp_path / directory / "clean.py", CLEAN)
    return tmp_path


def test_ty_checks_the_directories_mypy_checks() -> None:
    assert TY_SRC["include"] == load_pyproject()["tool"]["mypy"]["files"]


def test_ty_passes_on_the_clean_project(project: Path) -> None:
    result = run_ty(project)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "All checks passed" in result.stdout


@pytest.mark.parametrize("directory", TY_SRC["include"])
def test_ty_fails_on_a_type_error_in_each_checked_directory(project: Path, directory: str) -> None:
    plant(project / directory / "nested" / "planted.py", TYPE_ERROR)

    result = run_ty(project)

    assert result.returncode == 1, result.stdout + result.stderr
    assert f"{directory}/nested/planted.py:1:" in result.stdout
    assert "error[invalid-assignment]" in result.stdout


@pytest.mark.parametrize("excluded", TY_SRC["exclude"])
def test_ty_skips_each_excluded_path(project: Path, excluded: str) -> None:
    assert (REPO_ROOT / excluded).exists(), f"[tool.ty.src] excludes {excluded}, which is gone"
    planted = project / excluded
    if not excluded.endswith(".py"):
        planted /= "planted.py"
    plant(planted, TYPE_ERROR)

    result = run_ty(project)

    assert result.returncode == 0, result.stdout + result.stderr


def test_a_type_ignore_comment_does_not_silence_ty(project: Path) -> None:
    # Bare, since ty only ever reads a `# type: ignore` without codes.
    plant(project / "permit" / "planted.py", 'checked: int = "x"  # type: ignore\n')

    result = run_ty(project)

    assert result.returncode == 1, result.stdout + result.stderr
    assert "permit/planted.py:1:" in result.stdout


def test_a_ty_ignore_comment_for_the_rule_silences_ty(project: Path) -> None:
    plant(
        project / "permit" / "planted.py",
        'checked: int = "x"  # type: ignore[assignment]  # ty: ignore[invalid-assignment]\n',
    )

    result = run_ty(project)

    assert result.returncode == 0, result.stdout + result.stderr


def test_a_warning_fails_the_run(project: Path) -> None:
    plant(project / "permit" / "planted.py", "checked: int = 1  # ty: ignore[invalid-assignment]\n")

    result = run_ty(project)

    assert result.returncode == 1, result.stdout + result.stderr
    assert "warning[unused-ignore-comment]" in result.stdout


def test_ty_checks_for_python_3_10(project: Path) -> None:
    # A match statement needs Python 3.10, and the standard library has tomllib from 3.11.
    plant(project / "permit" / "since_3_10.py", "match 1:\n    case _:\n        pass\n")
    plant(project / "permit" / "since_3_11.py", "import tomllib\n")

    result = run_ty(project)

    assert result.returncode == 1, result.stdout + result.stderr
    assert "since_3_10.py" not in result.stdout
    assert "permit/since_3_11.py:1:" in result.stdout
    assert "`tomllib`" in result.stdout
