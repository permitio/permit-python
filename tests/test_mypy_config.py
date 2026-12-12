"""mypy, run on planted type errors with this repository's ``[tool.mypy]`` settings.

Two hooks in .pre-commit-config.yaml run mypy. The ``mypy`` hook runs it with no file names,
on the ``files`` set; its ``exclude`` leaves out the 4.0 migration skill's scanner, which mypy
would map to the same module, ``scan``, as the 3.x skill's. The ``mypy-4-migration-scanner``
hook names that scanner on the command line. These tests copy pyproject.toml into a scratch
project, plant files in it and run mypy there as each hook runs it, to show that the two runs
together leave no Python file of the 4.0 skill unchecked.
"""

import os
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
PYPROJECT = REPO_ROOT / "pyproject.toml"
PRE_COMMIT_CONFIG = REPO_ROOT / ".pre-commit-config.yaml"
SCANNER_3 = "skills/permit-python-3-migration/scripts/scan.py"
SCANNER_4 = "skills/permit-python-4-migration/scripts/scan.py"
CLEAN = "checked: int = 1\n"
TYPE_ERROR = 'checked: int = "not an int"\n'


def mypy_files() -> list[str]:
    with PYPROJECT.open("rb") as file:
        files: list[str] = tomllib.load(file)["tool"]["mypy"]["files"]
    return files


def plant(path: Path, source: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source)


def run_mypy(project: Path, *file_names: str) -> subprocess.CompletedProcess[str]:
    """Run mypy in ``project`` on ``file_names``, or on its ``files`` set when there are none."""
    env = {name: value for name, value in os.environ.items() if not name.startswith("MYPY")}
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "mypy",
            "--cache-dir",
            str(project / ".mypy_cache"),
            "--no-color-output",
            *file_names,
        ],
        cwd=project,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.fixture
def project(tmp_path: Path) -> Path:
    """A scratch project: this repository's pyproject.toml, both skills' scanners, clean.

    Each checked directory gets a clean file of its own name, since mypy refuses two files
    that map to one module.
    """
    shutil.copyfile(PYPROJECT, tmp_path / "pyproject.toml")
    for number, directory in enumerate(mypy_files()):
        plant(tmp_path / directory / f"clean_{number}.py", CLEAN)
    plant(tmp_path / SCANNER_3, CLEAN)
    plant(tmp_path / SCANNER_4, CLEAN)
    return tmp_path


def test_both_scanners_are_in_the_repository() -> None:
    assert (REPO_ROOT / SCANNER_3).is_file()
    assert (REPO_ROOT / SCANNER_4).is_file()


def test_mypy_passes_on_the_clean_project_with_both_scanners(project: Path) -> None:
    result = run_mypy(project)

    assert result.returncode == 0, result.stdout + result.stderr


def test_mypy_checks_a_module_beside_the_4_0_scanner(project: Path) -> None:
    plant(project / "skills/permit-python-4-migration/scripts/planted.py", TYPE_ERROR)

    result = run_mypy(project)

    assert result.returncode == 1, result.stdout + result.stderr
    assert "skills/permit-python-4-migration/scripts/planted.py:1: error:" in result.stdout


def test_the_scanner_hook_checks_the_4_0_scanner_the_mypy_run_leaves_out(project: Path) -> None:
    assert f"entry: uv run --locked mypy {SCANNER_4}\n" in PRE_COMMIT_CONFIG.read_text()
    plant(project / SCANNER_4, TYPE_ERROR)

    assert run_mypy(project).returncode == 0
    result = run_mypy(project, SCANNER_4)

    assert result.returncode == 1, result.stdout + result.stderr
    assert f"{SCANNER_4}:1: error:" in result.stdout
