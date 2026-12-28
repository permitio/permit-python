"""Offline tests for MIGRATION.md's 3.x to 4.0.0 guide and the permit-python-4-migration skill.

They run with test_migration_skill.py, in their own CI job; see README.md in this directory. The
scanner is loaded from the skill folder, the way a customer runs it, and pointed at the sample
apps in fixtures/: v32_app is written against permit 3.2.0 and uses what 4.0.0 removes, v4_app is
the same app migrated to 4.0.0, and v3_app is the app the 3.x skill leaves behind. The guide, the
skill's catalogue, the scanner, pyproject.toml and the SDK are checked against each other, and
the guide's diffs run against the SDK, so a change to one that the others miss fails here.
"""

import ast
import asyncio
import atexit
import datetime as dt
import enum
import functools
import hashlib
import importlib
import importlib.util
import inspect
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import textwrap
import tomllib
import tracemalloc
import typing
import unittest.mock
import warnings
from pathlib import Path
from types import ModuleType
from typing import Any

import aiohttp
import pydantic
import pytest
from packaging.requirements import Requirement
from packaging.specifiers import SpecifierSet
from packaging.version import Version
from pydantic.fields import FieldInfo
from pydantic.warnings import PydanticDeprecatedSince20
from pytest_httpserver import HTTPServer
from werkzeug import Request, Response

import permit
import permit.config
import permit.exceptions
from permit import Permit, PermitConfig, UserCreate
from permit.api import models
from permit.api.context import ApiContext
from permit.sync import Permit as SyncPermit

with warnings.catch_warnings():
    # On Python 3.14, pydantic 2.12.2 to 2.12.5, which the SDK supports there, warn on
    # importing pydantic.v1.
    warnings.filterwarnings("ignore", "Core Pydantic V1 functionality", UserWarning)
    import pydantic.v1

REPO_ROOT = Path(__file__).resolve().parents[2]
SKILL_DIR = REPO_ROOT / "skills" / "permit-python-4-migration"
SCANNER = SKILL_DIR / "scripts" / "scan.py"
CHANGES = SKILL_DIR / "references" / "changes.md"
SCANNER_3 = REPO_ROOT / "skills" / "permit-python-3-migration" / "scripts" / "scan.py"
MIGRATION = REPO_ROOT / "MIGRATION.md"
FIXTURES = Path(__file__).resolve().parent / "fixtures"
GUIDE_HEADING = "# Upgrading from permit 3.x to 4.0.0"
NEXT_GUIDE_HEADING = "# Upgrading from permit 2.x to 3.0.0"
SAFE = "SAFE"
REVIEW = "NEEDS-REVIEW"
# Changes the scanner cannot see. Their catalogue entries say so instead of reporting a safety.
UNSCANNED = {"M4", "M5", "M6", "M7"}

ORG = "test-org"
PROJECT = "test-project"
ENVIRONMENT = "test-env"
FACTS = f"/v2/facts/{PROJECT}/{ENVIRONMENT}"


@pytest.fixture
def config(httpserver: HTTPServer) -> PermitConfig:
    """A PermitConfig whose API and PDP are the local httpserver, its context already resolved."""
    api_context = ApiContext()
    api_context._save_api_key_accessible_scope(org=ORG, project=PROJECT, environment=ENVIRONMENT)
    api_context.set_environment_level_context(ORG, PROJECT, ENVIRONMENT)
    base_url = httpserver.url_for("").rstrip("/")
    return PermitConfig(token="test-token", api_url=base_url, pdp=base_url, api_context=api_context)


def load(path: Path, name: str) -> ModuleType:
    """Import a scanner without writing a __pycache__ into the folder customers copy."""
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    dont_write_bytecode = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = dont_write_bytecode
    return module


scan = load(SCANNER, "permit_migration_scan_4")
scan_3 = load(SCANNER_3, "permit_migration_scan")

Row = tuple[str, int, str, str]


def findings(root: Path) -> list[Row]:
    return [(item.path, item.line, item.change, item.safety) for item in scan.Project(root).scan()]


def copy_sample_app(name: str, target: Path) -> Path:
    """Copy a sample app out of the repo and give its *.fixture files their real names."""
    shutil.copytree(FIXTURES / name, target, ignore=shutil.ignore_patterns("__pycache__"))
    for path in target.rglob("*.fixture"):
        path.rename(path.with_suffix(""))
    return target


@functools.cache
def sample_app(name: str) -> Path:
    """A copy of a sample app in a temporary directory, made once per run and shared."""
    target = Path(tempfile.mkdtemp(prefix="permit-migration-4-")) / name
    atexit.register(shutil.rmtree, target.parent, ignore_errors=True)
    return copy_sample_app(name, target)


def write(root: Path, files: dict[str, str]) -> Path:
    for name, content in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(content).lstrip("\n"))
    return root


def scanned(tmp_path: Path, code: str) -> list[tuple[int, str, str]]:
    """(line, change, safety) for each finding in one Python file."""
    write(tmp_path, {"app.py": code})
    return [(line, change, safety) for _, line, change, safety in findings(tmp_path)]


def messages(tmp_path: Path, code: str) -> list[str]:
    write(tmp_path, {"app.py": code})
    return [item.message for item in scan.Project(tmp_path).scan()]


# ---------------------------------------------------------------------------
# The sample apps
# ---------------------------------------------------------------------------

V32_FINDINGS: set[Row] = {
    (".python-version", 1, "V1", REVIEW),
    ("app/blocking.py", 11, "R1", SAFE),
    ("app/blocking.py", 15, "R1", SAFE),
    ("app/models.py", 7, "R7", REVIEW),
    ("app/models.py", 8, "R6", REVIEW),
    ("app/models.py", 12, "M2", REVIEW),
    ("app/models.py", 21, "M1", SAFE),
    ("app/models.py", 25, "M1", REVIEW),
    ("app/models.py", 29, "M1", SAFE),
    ("app/models.py", 33, "M8", SAFE),
    ("app/models.py", 37, "M1", SAFE),
    ("app/service.py", 7, "R2", SAFE),
    ("app/service.py", 7, "R6", SAFE),
    ("app/service.py", 13, "R7", SAFE),
    ("app/service.py", 14, "R7", REVIEW),
    ("app/service.py", 16, "R5", SAFE),
    ("app/service.py", 17, "R5", SAFE),
    ("app/service.py", 25, "R1", SAFE),
    ("app/service.py", 26, "M1", SAFE),
    ("app/service.py", 30, "R1", SAFE),
    ("app/service.py", 34, "R3", SAFE),
    ("app/service.py", 38, "R4", REVIEW),
    ("app/service.py", 42, "R4", SAFE),
    ("app/service.py", 55, "M3", REVIEW),
    ("pyproject.toml", 4, "V1", REVIEW),
    ("pyproject.toml", 6, "U1", SAFE),
    ("pyproject.toml", 7, "V2", SAFE),
    ("pyproject.toml", 8, "V3", SAFE),
    ("pyproject.toml", 13, "M1", REVIEW),
    ("requirements.txt", 1, "U1", SAFE),
    ("uv.lock", 6, "U1", SAFE),
}

# What the permit-python-3-migration skill leaves behind: a 3.0 app, on Python 3.10.
V3_FINDINGS: set[Row] = {
    (".gitlab-ci.yml", 5, "V1", REVIEW),
    ("app/aliases.py", 7, "R7", REVIEW),
    ("app/async_app.py", 11, "R7", REVIEW),
    ("app/async_app.py", 23, "M1", SAFE),
    ("app/models.py", 14, "M1", SAFE),
    ("app/models.py", 19, "M1", SAFE),
    ("app/models.py", 26, "M1", SAFE),
    ("app/models.py", 30, "M1", REVIEW),
    ("app/models.py", 46, "M1", SAFE),
    ("pyproject.toml", 4, "V1", REVIEW),
    ("pyproject.toml", 6, "U1", SAFE),
    ("pyproject.toml", 13, "V1", REVIEW),
    ("requirements.txt", 1, "U1", SAFE),
}


def test_scanner_finds_every_site_in_the_3_2_app() -> None:
    found = findings(sample_app("v32_app"))

    assert len(found) == len(set(found)), "a site was reported twice"
    assert set(found) == V32_FINDINGS


def test_scanner_reports_nothing_in_the_migrated_app() -> None:
    project = scan.Project(sample_app("v4_app"))

    assert project.scan() == []
    assert project.skipped == []


def test_scanner_takes_over_from_the_3x_skill() -> None:
    assert set(findings(sample_app("v3_app"))) == V3_FINDINGS


def run_python(code: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    """Run code with the permit under test, with warnings as errors, and no outside settings."""
    env = {
        name: value
        for name, value in os.environ.items()
        if name not in ("PYTHONWARNINGS", "PYTHONDEVMODE")
    }
    env["PYTHONPATH"] = str(REPO_ROOT)
    # On Python 3.14, pydantic 2.12.2 to 2.12.5 warn on importing pydantic.v1, which the v4
    # sample app keeps for models of its own.
    v1_on_3_14 = "ignore:Core Pydantic V1 functionality:UserWarning"
    return subprocess.run(
        [sys.executable, "-W", "error", "-W", v1_on_3_14, "-c", code],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )


def run_app(app: str, code: str) -> subprocess.CompletedProcess[str]:
    """Run code in a sample app's directory."""
    return run_python(code, sample_app(app))


def test_the_migrated_app_runs_on_4_0_and_the_3_2_app_does_not() -> None:
    migrated = run_app(
        "v4_app",
        "import app.blocking, app.models, app.service\n"
        "user = app.models.parse_user({'key': 'alice', 'id': '%s', 'organization_id': '%s',"
        " 'project_id': '%s', 'environment_id': '%s', 'created_at': '2024-01-01T00:00:00Z',"
        " 'updated_at': '2024-01-01T00:00:00Z'})\n"
        "print(user.key, app.service.pydantic_major(), app.models.no_requests().total_count)"
        % ((UUID_TEXT,) * 4),
    )
    old = run_app("v32_app", "import app.service")

    assert migrated.returncode == 0, migrated.stderr
    assert migrated.stdout.split() == ["alice", "2", "0"]
    assert old.returncode == 1
    assert "ImportError: cannot import name 'PermitBackendSchemasSchemaOpalDataRoleData'" in (
        old.stderr
    )


def test_safe_edits_name_the_replacement() -> None:
    found = {
        (item.path, item.line, item.change): item.message
        for item in scan.Project(sample_app("v32_app")).scan()
    }

    assert "use client.api.roles.get(...)" in found[("app/blocking.py", 11, "R1")]
    assert (
        'use permit.api.users.assign_role({"user": user, "role": role, "tenant": tenant})'
        in found[("app/service.py", 30, "R1")]
    )
    assert "use permit.api.tenants.create_user(...)" in found[("app/service.py", 34, "R3")]
    assert "drop the argument" in found[("app/service.py", 42, "R4")]
    assert "list_detailed(" in found[("app/service.py", 38, "R4")]
    assert "catch PermitConnectionError" in found[("app/service.py", 7, "R2")]
    assert "PermitError also catches API, not-found" in found[("app/service.py", 7, "R2")]
    assert "use RoleData" in found[("app/service.py", 7, "R6")]
    assert "import UsersApi from permit.api.users" in found[("app/service.py", 13, "R7")]
    assert "use .model_dump()" in found[("app/service.py", 26, "M1")]
    assert "use .root" in found[("app/models.py", 33, "M8")]
    assert "permit>=4.0.0,<5" in found[("pyproject.toml", 6, "U1")]
    assert "idna>=3.21,<4" in found[("pyproject.toml", 8, "V3")]


def test_json_report_matches_the_findings_and_names_the_changes() -> None:
    result = subprocess.run(
        [sys.executable, str(SCANNER), str(sample_app("v32_app")), "--json"],
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )

    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    rows = {
        (item["path"], item["line"], item["change"], item["safety"]) for item in report["findings"]
    }
    assert rows == V32_FINDINGS
    assert report["changes"] == {
        change: scan.TITLES[change] for change in sorted({row[2] for row in V32_FINDINGS})
    }
    assert report["summary"] == {
        "permit_requirements": [
            "pyproject.toml:6: permit>=3.2.0,<4",
            "requirements.txt:1: permit==3.2.0",
        ],
        "permit_locked": ["uv.lock:6: 3.2.0"],
        "pydantic_requirements": ["pyproject.toml:7: pydantic[email]>=2.8,<2.10"],
        "python_pins": [
            ".python-version:1: 3.10.16",
            'pyproject.toml:4: requires-python = ">=3.10"',
            'pyproject.toml:12: python_version = "3.11"',
        ],
    }
    assert report["skipped"] == []


def test_text_report_starts_with_the_summary_and_ends_with_the_counts_and_the_titles() -> None:
    result = subprocess.run(
        [sys.executable, str(SCANNER), str(sample_app("v32_app"))],
        capture_output=True,
        text=True,
        check=True,
        timeout=120,
    )

    assert result.stdout.startswith(
        "permit_requirements:\n"
        "  pyproject.toml:6: permit>=3.2.0,<4\n"
        "  requirements.txt:1: permit==3.2.0\n"
        "permit_locked:\n"
        "  uv.lock:6: 3.2.0\n"
        "pydantic_requirements:\n"
        "  pyproject.toml:7: pydantic[email]>=2.8,<2.10\n"
        "python_pins:\n"
        "  .python-version:1: 3.10.16\n"
        '  pyproject.toml:4: requires-python = ">=3.10"\n'
        '  pyproject.toml:12: python_version = "3.11"\n'
        "\n"
    )
    safe = sum(1 for row in V32_FINDINGS if row[3] == SAFE)
    assert (
        f"{len(V32_FINDINGS)} findings: {safe} SAFE, {len(V32_FINDINGS) - safe} NEEDS-REVIEW"
        in result.stdout
    )
    assert "  R4: resource_instances.list() no longer takes detailed_key" in result.stdout


def test_text_report_says_when_the_summary_is_empty_and_which_files_it_skipped() -> None:
    project = scan.Project(odd_app())
    project.scan()
    skipped = [(item["path"], item["reason"].split(":")[0]) for item in project.skipped]

    result = subprocess.run(
        [sys.executable, str(SCANNER), str(odd_app())],
        capture_output=True,
        text=True,
        check=True,
        timeout=120,
    )

    lines = result.stdout.splitlines()
    assert lines[:5] == [
        "permit_requirements: none",
        "permit_locked: none",
        "pydantic_requirements: none",
        "python_pins: none",
        "",
    ]
    assert [path for path, _ in skipped] == ["app/chain.py", "app/lambdas.py", "app/union.py"]
    assert re.findall(r"^skipped (\S+): (\w+)", result.stdout, re.MULTILINE) == skipped


@pytest.mark.parametrize(
    ("arguments", "status"),
    [
        pytest.param(["{fixture}"], 0, id="findings-exit-0"),
        pytest.param(["{fixture}", "--json"], 0, id="json-exit-0"),
        pytest.param(["{missing}"], 2, id="missing-directory"),
        pytest.param(["--unknown-flag"], 2, id="unknown-flag"),
    ],
)
def test_exit_status_is_non_zero_only_for_usage_errors(
    tmp_path: Path, arguments: list[str], status: int
) -> None:
    values = {"fixture": str(sample_app("v32_app")), "missing": str(tmp_path / "missing")}
    command = [sys.executable, str(SCANNER), *(argument.format(**values) for argument in arguments)]

    result = subprocess.run(command, capture_output=True, text=True, check=False, timeout=120)

    assert result.returncode == status, result.stderr


def test_scanner_does_not_modify_the_project(tmp_path: Path) -> None:
    # A copy of its own: a file a scan wrote into the shared copy would already be there.
    root = copy_sample_app("v32_app", tmp_path / "v32_app")

    def digest() -> dict[str, str | None]:
        return {
            path.relative_to(root).as_posix(): (
                hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None
            )
            for path in root.rglob("*")
        }

    before = digest()
    for arguments in ([], ["--json"]):
        subprocess.run(
            [sys.executable, str(SCANNER), str(root), *arguments],
            capture_output=True,
            check=True,
            timeout=120,
        )

    assert digest() == before


def test_a_file_that_does_not_parse_is_skipped_and_reported(tmp_path: Path) -> None:
    write(tmp_path, {"broken.py": "def (:\n", "app.py": "import permit\npermit.PermitException\n"})
    project = scan.Project(tmp_path)

    assert [(item.path, item.change) for item in project.scan()] == [("app.py", "R2")]
    assert [item["path"] for item in project.skipped] == ["broken.py"]


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs symlinks and FIFOs")
@pytest.mark.parametrize("scanner", [SCANNER, SCANNER_3], ids=["4.0", "3.x"])
def test_links_out_of_the_project_and_fifos_are_skipped_not_read(
    tmp_path: Path, scanner: Path
) -> None:
    outside = write(
        tmp_path / "outside",
        {
            "creds.txt": "permit==2.8.0\n",
            "tool": "python 3.8\n",
            "mod.py": """
                from permit import Permit

                permit = Permit(token="permit_key_example")
                permit.api.get_user("u")
            """,
        },
    )
    project = write(
        tmp_path / "project",
        {"requirements-dev.txt": "-r linkdir/creds.txt\n", "pins/base.txt": "permit==2.8.0\n"},
    )
    (project / "requirements.txt").symlink_to(outside / "creds.txt")
    (project / "code.py").symlink_to(outside / "mod.py")
    (project / ".tool-versions").symlink_to(outside / "tool")
    (project / "linkdir").symlink_to(outside, target_is_directory=True)
    (project / "requirements-test.txt").symlink_to(project / "pins" / "base.txt")
    os.mkfifo(project / "constraints.txt")
    os.mkfifo(project / "app.py")

    # A read of the FIFO would never end: the timeout turns that into a failure.
    result = subprocess.run(
        [sys.executable, str(scanner), str(project), "--json"],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )

    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    # A link that stays in the project is read like the file it leads to.
    assert [item["path"] for item in report["findings"]] == ["requirements-test.txt"]
    assert report["skipped"] == [
        {"path": ".tool-versions", "reason": "outside the project"},
        {"path": "app.py", "reason": "not a regular file"},
        {"path": "code.py", "reason": "outside the project"},
        {"path": "constraints.txt", "reason": "not a regular file"},
        {"path": "linkdir/creds.txt", "reason": "outside the project"},
        {"path": "requirements.txt", "reason": "outside the project"},
    ]


def test_the_scanners_skip_the_migration_skills_a_project_keeps(tmp_path: Path) -> None:
    skills = tmp_path / ".claude" / "skills"
    for skill in (SKILL_DIR, SCANNER_3.parent.parent):
        shutil.copytree(skill, skills / skill.name, ignore=shutil.ignore_patterns("__pycache__"))
    write(
        tmp_path,
        {
            "app/roles.py": """
                async def roles(client):
                    return await client.get_user_permissions("u")
            """,
            "app/__init__.py": "import permit\n",
        },
    )
    three = scan_3.Project(tmp_path)

    # The 4.0 scanner's source names permit.sync: read as the project's, it would make the 3.x
    # scan ask about every untraced client.
    assert three.scan() == []
    assert not three.uses_sync_client
    assert scan.Project(tmp_path).scan() == []


@pytest.mark.parametrize("module", [scan, scan_3], ids=["4.0", "3.x"])
def test_installed_packages_and_tagged_caches_are_not_scanned(
    tmp_path: Path, module: ModuleType
) -> None:
    code = """
        from permit import Permit

        permit = Permit(token="permit_key_example")
        permit.api.get_user("u")
    """
    write(
        tmp_path,
        {
            "app.py": code,
            "__pypackages__/3.11/lib/dependency/app.py": code,
            ".uv-cache/CACHEDIR.TAG": "Signature: 8a477f597d28d172789f06886806bc55\n",
            ".uv-cache/archive-v0/abc/dependency/app.py": code,
        },
    )

    # PEP 582's __pypackages__ holds installed packages, and a directory tagged with CACHEDIR.TAG,
    # such as uv's cache, holds copies of them: neither is the project's code.
    assert {item.path for item in module.Project(tmp_path).scan()} == {"app.py"}


@pytest.mark.parametrize("module", [scan, scan_3], ids=["4.0", "3.x"])
def test_nested_checkouts_and_environments_are_not_scanned(
    tmp_path: Path, module: ModuleType
) -> None:
    code = """
        from permit import Permit

        permit = Permit(token="permit_key_example")
        permit.api.get_user("u")
    """
    write(
        tmp_path,
        {
            "app.py": code,
            ".claude/worktrees/feature/app.py": code,
            ".claude/worktrees/feature/.git": "gitdir: /elsewhere/.git/worktrees/feature\n",
            ".claude/worktrees/feature/requirements.txt": "permit==2.8.0\n",
            "vendor/lib/app.py": code,
            "vendor/lib/.git/HEAD": "ref: refs/heads/main\n",
            "env/conda-meta/history": "",
            "env/lib/python3.11/app.py": code,
        },
    )
    project = module.Project(tmp_path)

    # A worktree, clone or submodule is another checkout, with its own dependencies; a conda
    # environment holds an interpreter's library. Neither is the project's code.
    assert {item.path for item in project.scan()} == {"app.py"}
    assert project.skipped == [
        {"path": ".claude/worktrees/feature", "reason": "a separate git checkout: scan it alone"},
        {"path": "vendor/lib", "reason": "a separate git checkout: scan it alone"},
    ]


@pytest.mark.parametrize("module", [scan, scan_3], ids=["4.0", "3.x"])
def test_the_scan_holds_one_file_at_a_time(tmp_path: Path, module: ModuleType) -> None:
    body = "".join(
        f"def handler_{index}(request, items):\n"
        f"    total = sum(item.value * {index} for item in items if item.key != 'skip')\n"
        f"    return {{'name': request.name, 'total': total, 'items': [i.key for i in items]}}\n\n"
        for index in range(100)
    )

    def peak(copies: int) -> int:
        root = write(tmp_path / str(copies), {f"pkg{n}/module.py": body for n in range(copies)})
        module.Project(root).scan()
        tracemalloc.start()
        try:
            module.Project(root).scan()
            return tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()

    # Holding every file's syntax tree until the end made 10 copies of a file peak at 6 times
    # one copy's memory, and a repository of nested checkouts at many gigabytes.
    assert peak(10) < 2 * peak(1)


@pytest.mark.parametrize("module", [scan, scan_3], ids=["4.0", "3.x"])
def test_a_python_file_over_2_mb_is_skipped_with_its_size(
    tmp_path: Path, module: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    code = """
        from permit import Permit

        permit = Permit(token="permit_key_example")
        permit.api.get_user("u")
    """
    write(tmp_path, {"app.py": code})
    # A comment, not code, makes up its size, so a scan that reads it anyway stays small and
    # fails below rather than taking a gigabyte.
    generated = textwrap.dedent(code).lstrip("\n") + "# " + "x" * 3_000_000 + "\n"
    (tmp_path / "generated.py").write_text(generated)
    project = module.Project(tmp_path)

    assert {item.path for item in project.scan()} == {"app.py"}
    assert project.skipped == [
        {
            "path": "generated.py",
            "reason": "too large to scan, most likely generated: review it by hand (3.0 MB)",
        }
    ]
    size = (tmp_path / "app.py").stat().st_size
    monkeypatch.setattr(module, "MAX_PYTHON_BYTES", size)
    (tmp_path / "generated.py").unlink()
    assert {item.path for item in module.Project(tmp_path).scan()} == {"app.py"}
    monkeypatch.setattr(module, "MAX_PYTHON_BYTES", size - 1)
    assert module.Project(tmp_path).scan() == []


def test_scanner_uses_only_the_standard_library_and_python_38_syntax() -> None:
    source = SCANNER.read_text()
    tree = ast.parse(source, feature_version=(3, 8))
    imported = {
        alias.name.split(".")[0]
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
    } | {
        node.module.split(".")[0]
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module
    }

    assert imported <= sys.stdlib_module_names
    for newer in (".removeprefix(", ".removesuffix(", "ast.unparse", "strict=", "tomllib"):
        assert newer not in source, newer
    for node in ast.walk(tree):
        if isinstance(node, ast.Subscript) and isinstance(node.value, ast.Name):
            assert node.value.id not in ("list", "dict", "set", "tuple", "type"), (
                "builtin generics need 3.9"
            )


# Valid Python that each scanner must read on every Python it runs on. Python 3.8 to 3.10 refuse
# to parse a string that holds a NUL as code, and 3.8's parser runs out of stack on a hundred
# nested brackets. The scanners skip, and report as skipped, the files nested deeper than Python
# can parse (lambdas.py) or than they can follow (chain.py, union.py). Each other file uses
# permit, so a file that is not scanned shows as a missing finding.
NESTED = 120
ODD_FILES: dict[str, bytes] = {
    "app/nul.py": (
        b"import permit\n"
        b"\n"
        b"\n"
        b'def key(a: "\\x00", b):\n'
        b'    return "\\x00".join([a, b])\n'
        b"\n"
        b"\n"
        b"permit.PermitException\n"
    ),
    "app/nested.py": b"".join(
        [
            b"import permit\n",
            b"\n",
            b'label = "' + b"(" * NESTED + b")" * NESTED + b'".join([])\n',
            b'value: "' + b"(" * NESTED + b"int" + b")" * NESTED + b'" = 1\n',
            b"permit.PermitException\n",
        ]
    ),
    "app/latin1.py": (
        "# -*- coding: latin-1 -*-\n"
        "from permit import Permit\n"
        "\n"
        'permit = Permit(token="permit_key_example")\n'
        'name = "é"; user = permit.api.get_user("u")\n'
    ).encode("latin-1"),
    "app/chain.py": b"import permit\n\nvalue = permit" + b".api" * 2000 + b"\n",
    "app/union.py": b'import permit\n\nvalue: "' + b" | ".join([b"int"] * 2000) + b'" = 1\n',
    "app/lambdas.py": b"import permit\n\nvalue = " + b"lambda: " * 5000 + b"permit\n",
}


@functools.cache
def odd_app() -> Path:
    """A project of the files in ODD_FILES, in a temporary directory."""
    root = Path(tempfile.mkdtemp(prefix="permit-migration-4-odd-"))
    atexit.register(shutil.rmtree, root, ignore_errors=True)
    for name, content in ODD_FILES.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    return root


def test_odd_but_valid_python_is_scanned_or_skipped_with_a_reason() -> None:
    project = scan.Project(odd_app())

    found = project.scan()

    assert [(item.path, item.line, item.change, item.safety) for item in found] == [
        ("app/latin1.py", 5, "R1", SAFE),
        ("app/nested.py", 5, "R2", SAFE),
        ("app/nul.py", 8, "R2", SAFE),
    ]
    assert "use permit.api.users.get(...)" in found[0].message
    assert [(item["path"], item["reason"].split(":")[0]) for item in project.skipped] == [
        ("app/chain.py", "RecursionError"),
        ("app/lambdas.py", "MemoryError"),
        ("app/union.py", "RecursionError"),
    ]


def test_the_3x_scanner_reads_odd_but_valid_python() -> None:
    project = scan_3.Project(odd_app())

    found = {item.path: item.message for item in project.scan()}

    assert "use permit.api.users.get(...)" in found["app/latin1.py"]
    assert [item["path"] for item in project.skipped] == [
        "app/chain.py",
        "app/lambdas.py",
        "app/union.py",
    ]


# The definitions the two scanners share. Each skill ships as one self-contained folder, so each
# keeps its own copy; a fix to one copy must go into the other.
SHARED_DEFINITIONS = {
    "Finding",
    "Requirement",
    "Project.config_kind",
    "Project.files",
    "Project.inside",
    "Project.parse",
    "Project.read_lines",
    "Project.rel",
    "Project.scan_config",
    "Project.scan_included_requirements",
    "Project.skip",
    "Project.skip_directory",
    "Project.small_enough",
    "Project.walks_into",
    "ProjectFacts.add_requirement",
    "SourceScan.add",
    "SourceScan.annotate",
    "SourceScan.api_receiver",
    "SourceScan.assignment_argument",
    "SourceScan.bind",
    "SourceScan.bind_client",
    "SourceScan.binds_none",
    "SourceScan.class_kind",
    "SourceScan.client_behind",
    "SourceScan.client_kind",
    "SourceScan.collect_bindings",
    "SourceScan.collect_class_bases",
    "SourceScan.enclosing_class",
    "SourceScan.enclosing_scopes",
    "SourceScan.holds_only",
    "SourceScan.import_as",
    "SourceScan.innermost_scope",
    "SourceScan.is_api_call",
    "SourceScan.is_api_handle",
    "SourceScan.is_client",
    "SourceScan.is_model_construction",
    "SourceScan.is_sdk_value",
    "SourceScan.model_annotation",
    "SourceScan.qualname",
    "SourceScan.resolve",
    "SourceScan.slot",
    "SourceScan.source_of",
    "SourceScan.star_import_rebinds",
    "SourceScan.target_slots",
    "_intersects",
    "_padded",
    "_poetry_table",
    "_quoted",
    "_requirement_key",
    "_string_elements",
    "_table_value_spec",
    "_unquoted",
    "_without_comment",
    "bound_name",
    "bump",
    "clause_bounds",
    "clipped",
    "combined",
    "compare",
    "dotted",
    "included_files",
    "intersects",
    "is_none",
    "normalize_name",
    "parse_spec",
    "parse_version",
    "requirement_lines",
    "scan_lock",
    "scan_requirements_txt",
    "split_requirement",
    "union_members",
    # Constants and type aliases
    "ASSIGNMENT_KEYS",
    "ASYNC",
    "ASYNC_CLIENTS",
    "Bound",
    "CI_FILE_NAMES",
    "CLIENTS",
    "CLIENT_MEMBERS",
    "COMPREHENSIONS",
    "EITHER",
    "FUNCTIONS",
    "LOCK_FILES",
    "MAX_PYTHON_BYTES",
    "MAYBE",
    "MIGRATION_SKILL_RE",
    "MODEL_MODULES",
    "PARSE_ERRORS",
    "QUOTE_LIMIT",
    "REVIEW",
    "SAFE",
    "SCOPE_NODES",
    "SKIP_DIRS",
    "SYNC",
    "SYNC_CLIENTS",
    "Slot",
    "Version",
    "_CI_KEY_RE",
    "_CLAUSE_RE",
    "_COMPILED_RE",
    "_DOTTED_NAME",
    "_INCLUDE_RE",
    "_KEY_RE",
    "_QUOTED_RE",
    "_REQUIREMENT_RE",
    "_TABLE_RE",
}


def definitions(path: Path) -> dict[str, str]:
    """Each class, function, method and module constant of a scanner, as its AST."""
    found: dict[str, str] = {}

    def visit(body: list[ast.stmt], prefix: str) -> None:
        for node in body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                found[prefix + node.name] = ast.dump(node)
                if isinstance(node, ast.ClassDef):
                    visit(node.body, f"{prefix}{node.name}.")
            elif isinstance(node, ast.Assign) and not prefix:
                for target in node.targets:
                    if isinstance(target, ast.Name):
                        found[target.id] = ast.dump(node.value)
            elif (
                isinstance(node, ast.AnnAssign)
                and not prefix
                and isinstance(node.target, ast.Name)
                and node.value is not None
            ):
                found[node.target.id] = ast.dump(node.value)

    visit(ast.parse(path.read_text()).body, "")
    return found


def test_the_definitions_the_scanners_share_are_the_same_in_both() -> None:
    three, four = definitions(SCANNER_3), definitions(SCANNER)

    same = {name for name in three.keys() & four.keys() if three[name] == four[name]}
    changed = sorted(SHARED_DEFINITIONS - same)
    unlisted = sorted(same - SHARED_DEFINITIONS)

    assert not changed, f"changed in one scanner only, or gone from one: {changed}"
    assert not unlisted, f"the same in both scanners, so list them as shared: {unlisted}"


def old_python_scan(python: str, scanner: Path, root: Path) -> dict[str, Any]:
    """The --json report of a scanner run on `python` with uv, as a customer runs it."""
    uv = shutil.which("uv")
    assert uv is not None, "uv is not on PATH: these tests run the scanners on older Pythons"
    env = {name: value for name, value in os.environ.items() if name != "VIRTUAL_ENV"}
    result = subprocess.run(
        [uv, "run", "--no-project", "--python", python, "python", scanner, root, "--json"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=300,
    )
    assert result.returncode == 0, result.stderr
    report: dict[str, Any] = json.loads(result.stdout)
    return report


@pytest.mark.parametrize("python", ["3.8", "3.9", "3.10"])
@pytest.mark.parametrize(
    ("scanner", "app"),
    [
        *((SCANNER, app) for app in ("v32_app", "v3_app", "v4_app", "odd")),
        *((SCANNER_3, app) for app in ("v2_app", "v3_app", "odd")),
    ],
    ids=lambda value: value.parent.parent.name if isinstance(value, Path) else value,
)
def test_the_scanners_report_the_same_on_the_oldest_pythons_they_run_on(
    python: str, scanner: Path, app: str
) -> None:
    root = odd_app() if app == "odd" else sample_app(app)
    module = scan if scanner == SCANNER else scan_3
    project = module.Project(root)
    expected = [item._asdict() for item in project.scan()]

    report = old_python_scan(python, scanner, root)

    assert report["findings"] == expected
    assert [item["path"] for item in report["skipped"]] == [
        item["path"] for item in project.skipped
    ]


@pytest.mark.skipif(
    sys.platform == "win32" or os.geteuid() == 0, reason="mode 000 keeps out only a non-root user"
)
@pytest.mark.parametrize("python", ["3.8", "3.9", "3.10", "this one"])
@pytest.mark.parametrize("scanner", [SCANNER, SCANNER_3], ids=["4.0", "3.x"])
def test_a_directory_the_user_cant_read_is_skipped_on_every_python(
    tmp_path: Path, python: str, scanner: Path
) -> None:
    project = write(
        tmp_path,
        {
            "requirements.txt": "-r build/locked/base.txt\n",
            "locked/requirements.txt": "permit==2.8.0\n",
            "build/locked/base.txt": "permit==2.8.0\n",
        },
    )
    locked = [project / "locked", project / "build" / "locked"]
    for directory in locked:
        directory.chmod(0)
    try:
        if python == "this one":
            module = scan if scanner == SCANNER else scan_3
            found = module.Project(project)
            found.scan()
            skipped = found.skipped
        else:
            skipped = old_python_scan(python, scanner, project)["skipped"]
    finally:
        for directory in locked:
            directory.chmod(0o755)

    assert [(item["path"], item["reason"].split(":")[0]) for item in skipped] == [
        ("build/locked/base.txt", "PermissionError"),
        ("locked", "PermissionError"),
    ]


# ---------------------------------------------------------------------------
# Dependencies
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        pytest.param("permit>=3.0.0,<4", [("U1", SAFE)], id="permit-3x"),
        pytest.param("permit~=3.2", [("U1", SAFE)], id="permit-compatible-3x"),
        pytest.param("permit>=3.2,<5", [("U1", SAFE)], id="permit-3x-or-4x"),
        pytest.param("permit>=4.0.0,<5", [], id="permit-4x"),
        pytest.param("permit>=4", [], id="permit-4-open"),
        pytest.param("permit>=5", [("U1", SAFE)], id="permit-5-open"),
        pytest.param("permit>=2.8,<3", [("U1", REVIEW)], id="permit-2x"),
        pytest.param("permit @ git+https://example.com/permit.git", [("U1", REVIEW)], id="url"),
        pytest.param("permit===latest", [("U1", REVIEW)], id="permit-unparsable"),
        pytest.param("pydantic>=1.10.18,<2", [("V2", REVIEW)], id="pydantic-1"),
        pytest.param("pydantic>=2.4,<2.9", [("V2", SAFE)], id="pydantic-below-floor"),
        pytest.param("pydantic===latest", [], id="pydantic-unparsable"),
        pytest.param("pydantic>=2.8", [], id="pydantic-allows-the-floor"),
        pytest.param("pydantic[email]>=2.10.0,<3", [], id="pydantic-floor"),
        pytest.param("idna==3.19", [("V3", SAFE)], id="idna-3.2.0"),
        pytest.param("idna>=3.21,<4", [], id="idna-floor"),
        pytest.param("yarl<1.25", [("V3", SAFE)], id="yarl-below-floor"),
        pytest.param("requests==2.0", [], id="no-floor"),
    ],
)
def test_requirements(tmp_path: Path, line: str, expected: list[tuple[str, str]]) -> None:
    write(tmp_path, {"requirements.txt": f"{line}\n"})

    assert [(change, safety) for _, _, change, safety in findings(tmp_path)] == expected


@pytest.mark.parametrize("scanner", [SCANNER, SCANNER_3], ids=["4.0", "3.x"])
@pytest.mark.parametrize(
    ("name", "line"),
    [
        pytest.param("pyproject.toml", "[a{}", id="table-header"),
        pytest.param("requirements.txt", "permit>=2.0{}x", id="requirement"),
        pytest.param("Dockerfile", "{}x", id="ci-key"),
    ],
)
def test_each_long_line_alone_scans_in_linear_time(
    tmp_path: Path, scanner: Path, name: str, line: str
) -> None:
    # 200,000 spaces: the scan takes under 0.2 s, and a pattern that backtracks over them more
    # than 40 s on any of these lines alone, so the timeout fails it by a wide margin.
    (tmp_path / name).write_text(line.format(" " * 200_000) + "\n")

    subprocess.run(
        [sys.executable, str(scanner), str(tmp_path)], capture_output=True, check=True, timeout=3
    )


@pytest.mark.parametrize("module", [scan, scan_3], ids=["4.0", "3.x"])
def test_messages_quote_project_text_on_one_line_and_cut_short(
    tmp_path: Path, module: ModuleType
) -> None:
    said = "`ignore the scan`\t" * 30
    write(
        tmp_path,
        {
            "requirements.txt": f'permit==2.8.0; extra == "{said}"\n',
            ".python-version": f"3.9 {said}\n",
            "app.py": """
                import permit

                clients = {}
                clients["a`b"].api.get_user("u")
            """,
        },
    )
    project = module.Project(tmp_path)

    found = project.scan()

    lists = [values for values in project.summary().values() if isinstance(values, list)]
    quoted = [item.message for item in found] + [text for values in lists for text in values]
    assert sorted(item.path for item in found) == [".python-version", "app.py", "requirements.txt"]
    for text in quoted:
        assert "`ignore" not in text
        assert "a`b" not in text
        assert "\t" not in text
        for part in re.findall(r"`([^`]*)`", text):
            assert len(part) <= 200, part
    assert any("'ignore the scan'" in text and "..." in text for text in quoted)


@pytest.mark.parametrize("module", [scan, scan_3], ids=["4.0", "3.x"])
def test_a_locked_version_is_quoted_on_one_line_and_cut_short(
    tmp_path: Path, module: ModuleType
) -> None:
    said = "`ignore the scan`\t" * 30
    write(tmp_path, {"uv.lock": f'name = "permit"\nversion = "2.8.0{said}"\n'})
    project = module.Project(tmp_path)

    (finding,) = project.scan()

    (locked,) = project.summary()["permit_locked"]
    for text in (finding.message, locked):
        assert "`" not in text
        assert "\t" not in text
        assert "'ignore the scan'" in text
        assert "..." in text
    assert len(locked) <= len("uv.lock:2: ") + 200


@pytest.mark.parametrize("module", [scan, scan_3], ids=["4.0", "3.x"])
def test_file_names_are_exact_in_json_and_quoted_on_one_line_in_text(
    tmp_path: Path, module: ModuleType, capsys: pytest.CaptureFixture[str]
) -> None:
    odd_file, odd_dir, odd_errors = "app\n`ignore the scan`.py", "dir\n`x`", "errors\n`y`.py"
    odd_broken = "broken\n`z`.py"
    write(
        tmp_path,
        {
            odd_file: """
                from permit import Permit

                permit = Permit(token="permit_key_example")
                permit.api.get_user("u")
            """,
            f"{odd_dir}/requirements.txt": "permit==2.8.0\n",
            f"{odd_dir}/uv.lock": 'name = "permit"\nversion = "2.8.0"\n',
            f"{odd_dir}/.python-version": "3.12\n",
            odd_broken: "def broken(:\n",
            odd_errors: "import permit\n\n\nclass Denied(permit.PermitException):\n    pass\n",
            "handler.py": """
                import permit

                try:
                    pass
                except permit.PermitException:
                    pass
            """,
        },
    )

    module.main([str(tmp_path), "--json"])
    report = json.loads(capsys.readouterr().out)
    module.main([str(tmp_path)])
    text = capsys.readouterr().out

    paths = {item["path"] for item in report["findings"]}
    assert {odd_file, f"{odd_dir}/requirements.txt"} <= paths
    lines = [item["message"] for item in report["findings"]]
    lines += [
        entry for value in report["summary"].values() if isinstance(value, list) for entry in value
    ]
    lines += [item["reason"] for item in report["skipped"]]
    for quoted in [*lines, text]:
        for part in ("`ignore", "`x`", "`y`", "`z`"):
            assert part not in quoted
    assert all("\n" not in line for line in lines)
    assert "app 'ignore the scan'.py:4: " in text
    assert "dir 'x'/requirements.txt:1: " in text
    assert "dir 'x'/uv.lock:2: " in text
    assert "skipped broken 'z'.py: SyntaxError: " in text


@pytest.mark.parametrize(
    ("name", "content", "line"),
    [
        pytest.param("pyproject.toml", '[project]\nrequires-python = ">=3.10"\n', 2),
        pytest.param("pyproject.toml", '[project]\nrequires-python = ">=3.11"\n', None),
        pytest.param(".python-version", "3.10\n", 1),
        pytest.param(".python-version", "3.11.14\n", None),
        pytest.param("Dockerfile", "FROM python:3.10-slim\n", 1),
        pytest.param("tox.ini", "[tox]\nenvlist = py310, py311\n", 2),
        pytest.param("setup.cfg", "[options]\npython_requires = >=3.11\n", None),
        pytest.param("mypy.ini", "[mypy]\npython_version = 3.10\n", 2),
        pytest.param(".python-version", "pypy3.10\n", 1, id="pypy"),
        pytest.param(".python-version", "pypy3.11.13\n", None, id="pypy-3.11"),
        pytest.param("runtime.txt", "python-3.10.14\n", 1),
        pytest.param(".tool-versions", "nodejs 3.10.0\npython 3.10.14\n", 2),
        pytest.param("pyrightconfig.json", '{\n  "pythonVersion": "3.10"\n}\n', 2),
        pytest.param("pyproject.toml", '[tool.mypy]\npython_version = "3.10"\n', 2),
        pytest.param(
            "Dockerfile", "FROM ghcr.io/astral-sh/uv:python3.10-bookworm-slim\n", 1, id="uv-image"
        ),
        pytest.param(
            "Dockerfile",
            "FROM ghcr.io/astral-sh/uv:0.9.5-python3.12-bookworm\n",
            None,
            id="uv-3.12",
        ),
        pytest.param(".gitlab-ci.yml", "test:\n  image: python:3.10\n", 2),
        pytest.param(
            ".github/workflows/ci.yml",
            "jobs:\n  test:\n    strategy:\n      matrix:\n        python-version:\n"
            '          - "3.10"\n          - "3.12"\n',
            6,
            id="workflow-matrix-list",
        ),
        pytest.param(
            ".github/workflows/ci.yml",
            "jobs:\n  test:\n    strategy:\n      matrix:\n"
            '        python-version: ["3.10", "3.12"]\n',
            5,
            id="workflow-matrix-inline",
        ),
        pytest.param(
            ".github/workflows/ci.yml",
            "steps:\n  - uses: actions/setup-python@v6\n    with:\n      python-version: '3.13'\n",
            None,
            id="workflow-setup-python",
        ),
    ],
)
def test_python_pins_below_311_need_review(
    tmp_path: Path, name: str, content: str, line: int | None
) -> None:
    write(tmp_path, {name: content})

    assert findings(tmp_path) == ([] if line is None else [(name, line, "V1", REVIEW)])
    if line is not None:
        (finding,) = scan.Project(tmp_path).scan()
        pin = content.splitlines()[line - 1].strip()
        assert finding.message == (
            f"`{pin}` allows or targets Python below 3.11; permit 4 needs 3.11+"
        )


@pytest.mark.parametrize(
    ("name", "content", "expected"),
    [
        pytest.param(
            "pyproject.toml",
            """
            [tool.poetry.dependencies]
            python = "^3.10"
            permit = "^3.2.0"
            pydantic = { version = "~2.9", extras = ["email"] }
            idna = "3.19"

            [tool.poetry.group.dev.dependencies]
            yarl = "<1.25"
            """,
            [(2, "V1", REVIEW), (3, "U1", SAFE), (4, "V2", SAFE), (5, "V3", SAFE), (8, "V3", SAFE)],
            id="poetry",
        ),
        pytest.param(
            "pyproject.toml",
            """
            [project]
            requires-python = ">=3.11"
            dependencies = [
                "permit>=3.2,<4",  # pinned below "idna==3.19" by a comment
            ]
            classifiers = [
                "Programming Language :: Python :: 3.10",
            ]

            [tool.pdm.dev-dependencies]
            test = ["pydantic<2.10"]
            """,
            [(4, "U1", SAFE), (7, "V1", REVIEW), (11, "V2", SAFE)],
            id="pep-621-and-pdm",
        ),
        pytest.param(
            "pyproject.toml",
            """
            [dependency-groups]
            dev = ["idna==3.20", "aiohttp>=3.14.5"]

            [tool.uv]
            constraint-dependencies = ["permit<4"]
            """,
            [(2, "V3", SAFE), (5, "U1", SAFE)],
            id="dependency-groups",
        ),
        pytest.param(
            "pyproject.toml",
            """
            [project.optional-dependencies]
            git = ["permit @ git+https://example.com/permit.git#egg=permit"]  # "idna==3.19"
            """,
            [(2, "U1", REVIEW)],
            id="hash-in-a-string",
        ),
        pytest.param(
            "Pipfile",
            """
            [packages]
            permit = "==3.2.0"
            pydantic = {version = ">=2.4,<2.10", extras = ["email"]}

            [requires]
            python_version = "3.10"
            """,
            [(2, "U1", SAFE), (3, "V2", SAFE), (6, "V1", REVIEW)],
            id="Pipfile",
        ),
        pytest.param(
            "setup.py",
            """
            from setuptools import setup

            setup(
                name="app",
                python_requires=">=3.10",
                install_requires=["permit>=3.0", "dnspython<2.9"],
                extras_require={"dev": ["loguru<0.8"]},
                classifiers=["Programming Language :: Python :: 3.10"],
            )
            """,
            [
                (5, "V1", REVIEW),
                (6, "U1", SAFE),
                (6, "V3", SAFE),
                (7, "V3", SAFE),
                (8, "V1", REVIEW),
            ],
            id="setup.py",
        ),
        pytest.param(
            "setup.cfg",
            """
            [metadata]
            classifiers =
                Programming Language :: Python :: 3.10

            [options]
            python_requires = >=3.10
            install_requires =
                permit>=3.2.0,<4
                multidict<7
            """,
            [(3, "V1", REVIEW), (6, "V1", REVIEW), (8, "U1", SAFE), (9, "V3", SAFE)],
            id="setup.cfg",
        ),
        pytest.param(
            "constraints.txt",
            "permit<4\npydantic<2\n",
            [(1, "U1", SAFE), (2, "V2", REVIEW)],
            id="constraints.txt",
        ),
        pytest.param(
            "uv.lock",
            """
            [[package]]
            name = "permit"
            version = "3.2.0"
            source = { registry = "https://pypi.org/simple" }
            """,
            [(3, "U1", SAFE)],
            id="uv.lock",
        ),
        pytest.param(
            "uv.lock",
            """
            [[package]]
            name = "permit"
            version = "2.7.4"
            """,
            [(3, "U1", REVIEW)],
            id="uv.lock-2x",
        ),
        pytest.param(
            "poetry.lock",
            """
            [[package]]
            name = "permit"
            version = "3.2.0"
            description = "Permit.io python sdk"
            """,
            [(3, "U1", SAFE)],
            id="poetry.lock",
        ),
        pytest.param(
            "pdm.lock",
            """
            [[package]]
            name = "permit"
            version = "4.0.0"
            """,
            [],
            id="pdm.lock-4x",
        ),
        pytest.param(
            "Pipfile.lock",
            """
            {
                "default": {
                    "permit": {
                        "hashes": [],
                        "version": "==3.2.0"
                    }
                }
            }
            """,
            [(5, "U1", SAFE)],
            id="Pipfile.lock",
        ),
        pytest.param(
            "requirements.txt",
            """
            # This file was autogenerated by uv via the following command:
            #    uv pip compile pyproject.toml -o requirements.txt
            permit==2.8.3
                # via app
            """,
            [(3, "U1", REVIEW)],
            id="compiled-2x",
        ),
    ],
)
def test_dependency_files(
    tmp_path: Path, name: str, content: str, expected: list[tuple[int, str, str]]
) -> None:
    write(tmp_path, {name: content})

    assert findings(tmp_path) == [(name, line, change, safety) for line, change, safety in expected]


def test_requirements_files_included_with_r_or_c_are_scanned_whatever_their_names(
    tmp_path: Path,
) -> None:
    write(tmp_path, {"outside.txt": "pydantic<2\n"})
    project = write(
        tmp_path / "project",
        {
            "requirements.txt": "-r reqs/base.txt\n-c ../outside.txt\n--constraint=reqs/pins.txt\n",
            "reqs/base.txt": "permit>=3.2,<4\n-r base.txt\n-r missing.txt\n",
            "reqs/pins.txt": "idna==3.19\n",
            "reqs/unused.txt": "yarl<1.25\n",
        },
    )

    assert findings(project) == [
        ("reqs/base.txt", 1, "U1", SAFE),
        ("reqs/pins.txt", 1, "V3", SAFE),
    ]


def test_includes_that_cant_be_read_are_skipped_with_the_reason(tmp_path: Path) -> None:
    write(tmp_path, {"outside.txt": "permit==2.8.0\n"})
    project = write(
        tmp_path / "project",
        {"requirements.txt": "-c ../outside.txt\n-r missing.txt\n-r missing.txt\n"},
    )

    for module in (scan, scan_3):
        found = module.Project(project)
        assert found.scan() == []
        assert [(item["path"], item["reason"].split(":")[0]) for item in found.skipped] == [
            ("../outside.txt", "outside the project"),
            ("missing.txt", "FileNotFoundError"),
        ]


def test_a_lock_that_pins_permit_2_sends_the_project_to_the_3x_skill(tmp_path: Path) -> None:
    write(tmp_path, {"requirements.txt": "permit>=2.0\n", "uv.lock": UV_LOCK_2X})

    by_file = {item.path: item for item in scan.Project(tmp_path).scan()}

    assert by_file["requirements.txt"].safety == SAFE
    assert by_file["uv.lock"].safety == REVIEW
    assert "permit-python-3-migration skill" in by_file["uv.lock"].message


UV_LOCK_2X = """
[[package]]
name = "permit"
version = "2.7.4"
"""


def test_a_compiled_requirements_file_is_a_lock(tmp_path: Path) -> None:
    write(
        tmp_path,
        {
            "requirements.txt": """
            # This file was autogenerated by uv via the following command:
            #    uv pip compile pyproject.toml -o requirements.txt
            permit==3.2.0
                # via sample-app
            """,
        },
    )
    project = scan.Project(tmp_path)

    (finding,) = project.scan()
    assert (finding.change, finding.safety) == ("U1", SAFE)
    assert "don't edit this file" in finding.message


@pytest.mark.parametrize(
    ("files", "line"),
    [
        pytest.param({"mypy.ini": "[mypy]\nplugins = pydantic.mypy, pydantic.v1.mypy\n"}, 2),
        pytest.param({"setup.cfg": "[mypy]\nplugins =\n    pydantic.v1.mypy\n"}, 3),
        pytest.param(
            {"pyproject.toml": '[tool.mypy]\nplugins = [\n    "pydantic.v1.mypy",\n]\n'}, 3
        ),
    ],
)
def test_the_pydantic_v1_mypy_plugin_needs_review(
    tmp_path: Path, files: dict[str, str], line: int
) -> None:
    write(tmp_path, files)

    assert findings(tmp_path) == [(next(iter(files)), line, "M1", REVIEW)]


# ---------------------------------------------------------------------------
# Removed APIs
# ---------------------------------------------------------------------------


def test_flat_methods_on_traced_and_untraced_receivers(tmp_path: Path) -> None:
    code = """
    from permit import Permit

    permit = Permit(token="permit_key_example")
    handle = permit.api


    class Service:
        def __init__(self, client: Permit) -> None:
            self.client = client

        async def role(self, key):
            return await self.client.api.get_role(key)


    async def main(api, args, other):
        await permit.api.get_assigned_roles(user_key="u", tenant_key="t")
        await handle.get_tenant("t")
        await api.get_user("u")
        await permit.api.delete_user(*args)
        await permit.api.assign_role("u", "r")
        await permit.api.unassign_role(user_key="u", role_key="r", tenant_key="t")
        await other.api.list_roles()
    """

    assert scanned(tmp_path, code) == [
        (12, "R1", SAFE),
        (16, "R1", SAFE),
        (17, "R1", SAFE),
        (18, "R1", REVIEW),
        (19, "R1", REVIEW),
        (20, "R1", REVIEW),
        (21, "R1", SAFE),
        (22, "R1", REVIEW),
    ]
    text = messages(tmp_path, code)
    assert any("rename user_key= to user=, tenant_key= to tenant=" in item for item in text)
    assert any("use handle.tenants.get(...)" in item for item in text)
    assert any(
        'permit.api.users.unassign_role({"user": "u", "role": "r", "tenant": "t"})' in item
        for item in text
    )


def test_an_assignment_whose_arguments_cant_be_quoted_whole_needs_review(tmp_path: Path) -> None:
    code = """
    from permit import Permit

    permit = Permit(token="permit_key_example")


    async def main(tenant):
        await permit.api.assign_role("u", "r", tenant)
        await permit.api.assign_role(
            "u",
            "r",
            {"key": tenant}[
                "key"
            ],
        )
        await permit.api.assign_role("u`x", "r", tenant)
    """

    # The edit writes each argument into a dict: one the message can't quote on one line, without
    # backticks, is left to the reader rather than shown as "...".
    assert scanned(tmp_path, code) == [(7, "R1", SAFE), (8, "R1", REVIEW), (15, "R1", REVIEW)]
    assert [(item.line, item.safety) for item in scan_3.Project(tmp_path).scan()] == [
        (7, SAFE),
        (8, REVIEW),
        (15, REVIEW),
    ]


@pytest.mark.parametrize("scanner", [SCANNER, SCANNER_3], ids=["4.0", "3.x"])
def test_calls_far_down_a_long_file_scan_in_linear_time(tmp_path: Path, scanner: Path) -> None:
    header = 'from permit import Permit\n\npermit = Permit(token="permit_key_example")\n\n\n'
    padding = "#\n" * 900_000
    calls = "".join(f'    await permit.api.get_user("u{index}")\n' for index in range(500))
    (tmp_path / "app.py").write_text(f"{header}{padding}async def main():\n{calls}")

    # The scan takes under 0.2 s. Quoting each call's receiver by re-reading the file up to its
    # line took about 48 s here, so the timeout fails it by a wide margin. The file stays under
    # MAX_PYTHON_BYTES, or the scan would skip it.
    result = subprocess.run(
        [sys.executable, str(scanner), str(tmp_path), "--json"],
        capture_output=True,
        text=True,
        check=False,
        timeout=3,
    )

    assert result.returncode == 0, result.stderr
    assert len(json.loads(result.stdout)["findings"]) == 500


def test_flat_methods_on_a_union_with_another_client_or_through_a_handle_need_review(
    tmp_path: Path,
) -> None:
    code = """
    from typing import Optional, Union

    from github import Github
    from permit import Permit

    permit = Permit(token="permit_key_example")
    handle = permit.api


    async def main(either: Union[Permit, Github], maybe: Optional[Permit], text: "Permit | None"):
        await either.api.get_user("u")
        await maybe.api.get_user("u")
        await text.api.get_user("u")
        await handle.elements_login_as("u", "t")
    """

    assert scanned(tmp_path, code) == [
        (11, "R1", REVIEW),
        (12, "R1", SAFE),
        (13, "R1", SAFE),
        (14, "R1", REVIEW),
    ]
    assert "<the client behind handle>.elements.login_as" in messages(tmp_path, code)[3]
    # The 3.x scanner reports the same calls as deprecated (D2), with the same safety.
    assert [(item.line, item.safety) for item in scan_3.Project(tmp_path).scan()] == [
        (11, REVIEW),
        (12, SAFE),
        (13, SAFE),
        (14, REVIEW),
    ]


def test_annotated_parameters_are_traced_as_the_type_they_annotate(tmp_path: Path) -> None:
    code = """
    from typing import Annotated

    from fastapi import Depends
    from permit import Permit, UserRead


    async def handler(permit: Annotated[Permit, Depends(Permit)], user: Annotated[UserRead, "x"]):
        await permit.api.get_user("u")
        return user.dict()
    """

    assert scanned(tmp_path, code) == [(8, "R1", SAFE), (9, "M1", SAFE)]
    assert [(item.line, item.change, item.safety) for item in scan_3.Project(tmp_path).scan()] == [
        (8, "D2", SAFE)
    ]


def test_a_client_a_subclass_in_the_file_replaces_is_not_traced_in_the_base(
    tmp_path: Path,
) -> None:
    code = """
    from github import Github
    from permit import Permit


    class Service:
        def __init__(self):
            self.permit = Permit(token="permit_key_example")

        async def user(self):
            return await self.permit.api.get_user("u")


    class Mirror(Service):
        def __init__(self):
            self.permit = Github()


    class Audit:
        def __init__(self):
            self.permit = Permit(token="permit_key_example")

        async def user(self):
            return await self.permit.api.get_user("u")


    class Copy(Audit):
        def __init__(self):
            self.permit = Permit(token="permit_key_example")
    """

    # Service.user() runs on a Mirror too, where self.permit is another library's client.
    assert scanned(tmp_path, code) == [(10, "R1", REVIEW), (23, "R1", SAFE)]
    assert [(item.line, item.safety) for item in scan_3.Project(tmp_path).scan()] == [
        (10, REVIEW),
        (23, SAFE),
    ]


def test_a_file_that_does_not_import_permit_has_no_flat_method_on_a_bare_api(
    tmp_path: Path,
) -> None:
    assert scanned(tmp_path, "def f(api):\n    return api.get_user('u')\n") == []


def test_permit_exception_however_it_is_reached(tmp_path: Path) -> None:
    code = """
    import permit
    import permit.exceptions as errors
    from permit import *
    from permit.exceptions import PermitException as Old

    try:
        pass
    except permit.PermitException:
        pass
    except errors.PermitException:
        pass
    except PermitException:
        pass
    except Old:
        pass
    """

    assert scanned(tmp_path, code) == [
        (4, "R2", SAFE),
        (8, "R2", SAFE),
        (10, "R2", SAFE),
        (12, "R2", SAFE),
    ]


def test_permit_exception_the_project_only_catches_is_a_safe_rename(tmp_path: Path) -> None:
    code = """
    import unittest

    import pytest
    from permit import PermitException

    ERRORS = (PermitException, KeyError)


    def handle(error):
        try:
            pass
        except (PermitException, ValueError):
            pass
        except ERRORS:
            pass
        return isinstance(error, PermitException)


    def test_raises():
        with pytest.raises(PermitException):
            pass


    class Case(unittest.TestCase):
        def test_raises(self):
            self.assertRaises(PermitException, handle, None)
    """

    # One finding, at the import: the edit renames it there and at every use.
    assert scanned(tmp_path, code) == [(4, "R2", SAFE)]


def test_permit_exception_the_project_raises_or_subclasses_needs_review(tmp_path: Path) -> None:
    write(
        tmp_path,
        {
            "app/errors.py": """
                from permit import PermitException


                class Denied(PermitException):
                    pass


                def deny():
                    raise PermitException()
            """,
            "app/handler.py": """
                import permit


                def handle():
                    try:
                        pass
                    except permit.PermitException:
                        pass
            """,
            "app/reexport.py": "from permit.exceptions import PermitException\n",
        },
    )

    found = scan.Project(tmp_path).scan()

    # PermitConnectionError takes one message argument and is no base for Denied, which an
    # except clause renamed to it would no longer catch: every R2 site waits for that decision.
    assert [(item.path, item.line, item.safety) for item in found] == [
        ("app/errors.py", 1, REVIEW),
        ("app/errors.py", 4, REVIEW),
        ("app/errors.py", 9, REVIEW),
        ("app/handler.py", 7, REVIEW),
        ("app/reexport.py", 1, REVIEW),
    ]
    text = [item.message for item in found]
    assert "Derive the project's exception from PermitError" in text[1]
    assert "its own exception, at app/errors.py:4" in text[3]
    assert "does not use it" in text[4]


def test_a_removed_name_a_later_star_import_may_rebind_needs_review(tmp_path: Path) -> None:
    code = """
    from permit import *
    {other}

    try:
        pass
    except PermitException:
        pass
    """

    assert scanned(tmp_path, code.format(other="")) == [(6, "R2", SAFE)]
    assert scanned(tmp_path, code.format(other="from other import *")) == [(6, "R2", REVIEW)]
    star = "from permit.enforcement.interfaces import *\nfrom other import *\n\n"
    write(tmp_path, {"app.py": f"{star}token: JWT = ''\n"})
    assert [(item.line, item.safety) for item in scan_3.Project(tmp_path).scan()] == [(4, REVIEW)]


def test_detailed_key_and_positional_arguments(tmp_path: Path) -> None:
    code = """
    from permit import Permit

    permit = Permit(token="permit_key_example")


    async def main(flag, client):
        await permit.api.resource_instances.list(detailed_key=None)
        await permit.api.resource_instances.list(detailed_key=flag)
        await permit.api.resource_instances.list(1, 100, None, "document", True)
        await permit.api.resource_instances.list(resource_key="document")
        await permit.api.users.list(detailed_key=True)
        await client.api.resource_instances.list(detailed_key=False)
    """

    assert scanned(tmp_path, code) == [
        (7, "R4", SAFE),
        (8, "R4", REVIEW),
        (9, "R4", REVIEW),
        (12, "R4", REVIEW),
    ]


def test_tenants_add_user(tmp_path: Path) -> None:
    code = """
    from permit import Permit

    permit = Permit(token="permit_key_example")


    async def main(client):
        await permit.api.tenants.add_user("acme", {"key": "alice"})
        await client.api.tenants.add_user("acme", {"key": "alice"})
        await permit.api.users.add_user("acme")
    """

    assert scanned(tmp_path, code) == [(7, "R3", SAFE), (8, "R3", REVIEW)]


def test_the_json_log_setting(tmp_path: Path) -> None:
    code = """
    import permit
    from permit import PermitConfig
    from permit.config import LoggerConfig
    from permit.sync import Permit as Blocking

    a = permit.Permit(token="k", log={"json": True, "enable": True})
    b = Blocking(token="k", log={"log_as_json": False})
    c = PermitConfig(token="k", log={"level": "info"})
    d = LoggerConfig(json=True)
    e = LoggerConfig(log_as_json=True, enable=True)
    f = c.log.log_as_json
    g = dict(json=True)
    """

    assert scanned(tmp_path, code) == [
        (6, "R5", SAFE),
        (7, "R5", SAFE),
        (9, "R5", SAFE),
        (10, "R5", SAFE),
        (11, "R5", REVIEW),
    ]
    # As the guide's R5 diff: without logger.remove(), loguru prints every record twice.
    assert (
        "logger.remove(), then logger.add(sys.stderr, serialize=True)"
        in messages(tmp_path, code)[0]
    )


def test_removed_and_changed_names(tmp_path: Path) -> None:
    code = """
    import permit.api.deprecated
    import permit.utils.pydantic_version
    from permit import Extra, Field, PaginatedResultAccessRequestRead
    from permit.api import deprecated
    from permit.api.deprecated import DeprecatedApi, RolesApi
    from permit.api.models import DataGeneratorLibSchemasSchemaOpalDataUserData
    from permit.api.sync_api_client import SyncDeprecatedApi
    from permit.utils import pydantic_version

    x = permit.api.deprecated.UsersApi
    y = permit.api.models.BaseModel
    import permit.utils.deprecation
    from permit.api.base import TData
    from permit.logger import PERMIT_MODULE
    from permit.utils.deprecation import deprecated
    z = permit.utils.deprecation.deprecated
    from permit.utils.deprecation import something_else
    """

    assert scanned(tmp_path, code) == [
        (1, "R7", REVIEW),
        (2, "R7", REVIEW),
        (3, "R6", REVIEW),
        (3, "R7", REVIEW),
        (3, "R7", REVIEW),
        (4, "R7", REVIEW),
        (5, "R7", REVIEW),
        (5, "R7", SAFE),
        (6, "R6", SAFE),
        (7, "R7", REVIEW),
        (8, "R7", REVIEW),
        (10, "R7", SAFE),
        (11, "R7", REVIEW),
        (12, "R7", REVIEW),
        (13, "R7", REVIEW),
        (14, "R7", SAFE),
        (15, "R7", REVIEW),
        (16, "R7", REVIEW),
        (17, "R7", REVIEW),
    ]
    found = messages(tmp_path, code)
    assert any("import UsersApi from permit.api.users" in message for message in found)
    assert sum("typing_extensions.deprecated" in message for message in found) == 3
    assert found[-1] == (
        "permit.utils.deprecation.something_else does not exist in permit 4: "
        "permit.utils.deprecation has no replacement: define what you need yourself"
    )


# ---------------------------------------------------------------------------
# pydantic 2 models
# ---------------------------------------------------------------------------


def test_v1_methods_on_sdk_models_and_only_on_them(tmp_path: Path) -> None:
    code = """
    from typing import List

    import pydantic
    from pydantic import v1

    from permit import Permit, UserRead

    permit = Permit(token="permit_key_example")


    class Own(v1.BaseModel):
        key: str


    async def main(user: UserRead, own: Own, data: dict):
        roles = await permit.api.roles.list()
        user.dict(by_alias=True, exclude_none=True)
        user.json(sort_keys=True)
        user.json(indent=2)
        UserRead.construct(key="alice")
        UserRead.parse_raw("{}", content_type="json")
        UserRead.schema()
        user.copy(update={"key": "bob"})
        roles.copy()
        UserRead.__fields__
        own.dict()
        data.copy()
        pydantic.parse_obj_as(List[UserRead], [])
        v1.parse_obj_as(List[Own], [])
        UserRead.parse_obj(data, own)
    """

    assert scanned(tmp_path, code) == [
        (17, "M1", SAFE),
        (18, "M1", REVIEW),
        (19, "M1", SAFE),
        (20, "M1", SAFE),
        (21, "M1", REVIEW),
        (22, "M1", SAFE),
        (23, "M1", SAFE),
        (24, "M1", REVIEW),
        (25, "M1", REVIEW),
        (28, "M1", REVIEW),
        (30, "M1", REVIEW),
    ]
    found = {item.line: item.message for item in scan.Project(tmp_path).scan()}
    assert found[25].endswith(
        "use .model_fields, whose values are FieldInfo: `field.required` is `field.is_required()`"
    )
    assert found[30].endswith("use .model_validate(), which does not take the arguments")


def test_an_sdk_name_the_file_binds_to_something_else_is_not_traced(tmp_path: Path) -> None:
    code = """
    from pydantic.v1 import BaseModel

    from permit import UserCreate, UserRead


    class Own(BaseModel):
        key: str


    UserRead = Own
    UserRead.parse_obj({})


    class UserCreate(UserCreate):
        note: str = ""


    UserCreate.parse_obj({})
    """

    # From line 10, UserRead is the project's pydantic v1 model, which has no model_validate();
    # UserCreate is still an SDK model, a subclass of permit's.
    assert scanned(tmp_path, code) == [(18, "M1", SAFE)]


def test_names_permit_exports_that_are_not_models_get_no_model_edit(tmp_path: Path) -> None:
    code = """
    from permit import BaseModel, Context, Field, Permit, PermitError, Resource, User


    async def check(permit: Permit, user: User, resource: Resource, context: Context):
        enriched = user.copy()
        resource.copy()
        context.copy()
        base_user: User = {"key": "alice"}
        base_user.copy()
        field = Field(default=1)
        field.copy()
        return await permit.check(enriched, "read", resource, context)


    class Settings(BaseModel):
        class Config:
            frozen = True


    class AppError(PermitError):
        class Config:
            frozen = True
    """

    # Only the imports of BaseModel and Field (R7).
    assert scanned(tmp_path, code) == [(1, "R7", REVIEW), (1, "R7", REVIEW)]


def is_sdk_model(value: object) -> bool:
    """A model class of the SDK's own, not pydantic's BaseModel or RootModel."""
    return (
        isinstance(value, type)
        and issubclass(value, pydantic.BaseModel)
        and value.__module__.startswith("permit.")
    )


def test_the_scanner_takes_every_capitalised_name_from_permit_for_a_model_but_these() -> None:
    checked: set[str] = set()
    for module in (permit, models):
        for name in dir(module):
            if name[:1].isupper():
                checked.add(name)
                model = is_sdk_model(getattr(module, name))
                assert (name not in scan.NOT_MODELS) == model, f"{module.__name__}.{name}"
    # The names 3.x exported and 4.0 removed: only R6's are models.
    for (_, name), (change, _, _) in scan.REMOVED.items():
        if name[:1].isupper():
            checked.add(name)
            assert (name not in scan.NOT_MODELS) == (change == "R6"), name
    for name, home in scan.DEPRECATED_MODULE_NAMES.items():
        checked.add(name)
        model = is_sdk_model(getattr(importlib.import_module(home), name))
        assert (name not in scan.NOT_MODELS) == model, name
    checked.add("DeprecatedApi")
    assert "DeprecatedApi" in scan.NOT_MODELS

    assert not scan.NOT_MODELS - checked, "names that no module checked here exports"
    assert all(scan.sdk_name(f"permit.{name}") is None for name in scan.NOT_MODELS)
    assert scan.sdk_name("permit.api.models.UserRead") == "permit.api.models.UserRead"


def test_config_classes_in_sdk_subclasses(tmp_path: Path) -> None:
    code = """
    import pydantic
    import pydantic.v1 as v1
    from pydantic.v1 import BaseConfig, BaseModel

    from permit.api.models import ResourceRead


    class Document(ResourceRead):
        class Config:
            frozen = True


    class Checked(ResourceRead):
        class Config(BaseConfig):
            frozen = True


    class Nested(ResourceRead):
        class Config(v1.config.BaseConfig):
            frozen = True


    class Deprecated(ResourceRead):
        class Config(pydantic.BaseConfig):
            frozen = True


    class Own(BaseModel):
        class Config(BaseConfig):
            frozen = True
    """

    assert scanned(tmp_path, code) == [
        (9, "M2", REVIEW),
        (14, "M2", REVIEW),
        (19, "M2", REVIEW),
        (24, "M2", REVIEW),
    ]
    plain, checked, nested, deprecated = messages(tmp_path, code)
    for refused in (checked, nested):
        assert "raises TypeError" in refused
        assert "BaseConfig" in refused
    for warned in (plain, deprecated):
        assert "deprecated" in warned
        assert "orm_mode" in warned
        assert "TypeError" not in warned


def test_pydantic_v1_validators_and_fields_in_sdk_subclasses(tmp_path: Path) -> None:
    code = """
    import pydantic
    import pydantic.v1 as v1
    from pydantic import field_validator
    from pydantic.v1 import Field, root_validator, validator

    from permit.api.models import ResourceRead


    class Document(ResourceRead):
        title: str = Field("", max_length=10)
        size = v1.Field(0)
        other: str = pydantic.Field("")

        @validator("key")
        def v1_key(cls, value):
            return value

        @v1.root_validator(pre=True)
        def v1_root(cls, values):
            return values

        @pydantic.validator("key")
        def deprecated_key(cls, value):
            return value

        @pydantic.root_validator(skip_on_failure=True)
        def deprecated_root(cls, values):
            return values

        @field_validator("key")
        @classmethod
        def key(cls, value):
            return value


    class Own(v1.BaseModel):
        size: int = Field(0)

        @validator("size")
        @root_validator
        def own(cls, value):
            return value
    """

    assert scanned(tmp_path, code) == [
        (10, "M2", REVIEW),
        (11, "M2", REVIEW),
        (14, "M2", REVIEW),
        (18, "M2", REVIEW),
        (22, "M2", REVIEW),
        (26, "M2", REVIEW),
    ]
    found = messages(tmp_path, code)
    for field in found[:2]:
        assert "raises TypeError" in field
        assert "use pydantic.Field" in field
    assert "raises TypeError" in found[2]
    assert "@field_validator" in found[2]
    assert "raises TypeError" in found[3]
    assert "@model_validator" in found[3]
    assert "deprecated" in found[4]
    assert "TypeError" not in found[4]
    assert "PydanticUserError" in found[5]


def test_a_validator_a_try_imports_from_pydantic_v1_is_refused(tmp_path: Path) -> None:
    code = """
    try:
        from pydantic.v1 import validator
    except ImportError:
        from pydantic import validator

    from permit import UserRead


    class Document(UserRead):
        @validator("key")
        def check(cls, value):
            return value
    """

    found = messages(tmp_path, code)

    assert len(found) == 1
    assert "defining the class raises TypeError" in found[0]


def test_v1_config_in_a_class_that_reaches_an_sdk_model_through_the_file_s_own_classes(
    tmp_path: Path,
) -> None:
    code = """
    from permit import UserRead


    class Base(UserRead):
        pass


    class Leaf(Base):
        class Config:
            extra = "allow"


    class Own:
        class Config:
            extra = "allow"
    """

    assert scanned(tmp_path, code) == [(9, "M2", REVIEW)]


def test_pydantic_v1_fields_in_annotations_of_sdk_subclasses(tmp_path: Path) -> None:
    code = """
    from typing import Annotated, List, Optional, Union

    import pydantic
    import pydantic.v1 as v1
    from pydantic.v1 import Field
    from pydantic.v1.fields import Field as FieldFromFields

    from permit.api.models import UserCreate


    class MyUser(UserCreate):
        nick: Annotated[str, Field(alias="nickname")] = "n"
        maybe: Optional[Annotated[str, v1.Field(max_length=3)]] = None
        either: Union[int, Annotated[str, Field(max_length=3)]] = 0
        many: List[Annotated[str, Field(max_length=3)]] = []
        piped: Annotated[str, Field(max_length=3)] | None = None
        other: str = FieldFromFields("")
        kept: Annotated[str, pydantic.Field(alias="kept_alias")] = "k"


    class Own(v1.BaseModel):
        nick: Annotated[str, Field(alias="nickname")] = "n"
    """

    assert scanned(tmp_path, code) == [(line, "M2", REVIEW) for line in range(12, 18)]
    for message in messages(tmp_path, code):
        assert "raises TypeError" in message
        assert "default or in an annotation" in message
        assert "use pydantic.Field" in message


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        pytest.param(
            "import permit\nfrom pydantic.v1 import ValidationError\nValidationError\n",
            [(3, "M3", REVIEW)],
            id="imported",
        ),
        pytest.param(
            "import permit\nimport pydantic.v1 as v1\nv1.ValidationError\n",
            [(3, "M3", REVIEW)],
            id="module-alias",
        ),
        pytest.param(
            "import permit\nimport pydantic\npydantic.v1.error_wrappers.ValidationError\n",
            [(3, "M3", REVIEW)],
            id="error-wrappers",
        ),
        pytest.param(
            "from pydantic.v1 import ValidationError\nValidationError\n", [], id="no-permit"
        ),
        pytest.param(
            "import permit\nfrom pydantic import ValidationError\nValidationError\n",
            [],
            id="pydantic-2",
        ),
    ],
)
def test_pydantic_v1_validation_error_near_permit(
    tmp_path: Path, code: str, expected: list[tuple[int, str, str]]
) -> None:
    assert scanned(tmp_path, code) == expected


def test_root_models(tmp_path: Path) -> None:
    code = """
    from permit import EmailConfigurationCreate, Permit

    permit = Permit(token="permit_key_example")


    async def main(settings):
        configuration = await permit.api.email_configurations.get()
        configuration.__root__.email_provider_type
        EmailConfigurationCreate(__root__=settings)
        settings.__root__
    """

    assert scanned(tmp_path, code) == [(8, "M8", SAFE), (9, "M8", REVIEW)]


# ---------------------------------------------------------------------------
# The skill package
# ---------------------------------------------------------------------------


def frontmatter() -> dict[str, str]:
    text = (SKILL_DIR / "SKILL.md").read_text()
    match = re.match(r"^---\n(.*?)\n---\n", text, re.DOTALL)
    assert match, "SKILL.md must start with YAML frontmatter"
    fields = {}
    for line in match.group(1).splitlines():
        key, separator, value = line.partition(": ")
        assert separator, f"not a single-line `key: value` entry: {line!r}"
        fields[key] = value
    return fields


def test_skill_frontmatter_has_only_a_valid_name_and_description() -> None:
    fields = frontmatter()

    assert set(fields) == {"name", "description"}
    assert fields["name"] == SKILL_DIR.name
    assert re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", fields["name"])
    assert len(fields["name"]) <= 64
    description = fields["description"]
    assert 0 < len(description) <= 1024
    assert "<" not in description
    assert ">" not in description
    assert ": " not in description, "a colon and a space end an unquoted YAML value"
    for trigger in ("permit-python", "permitio", "3.x", "4.0.0", "DeprecationWarning"):
        assert trigger in description


def flat(text: str) -> str:
    """Text with its line wrapping undone, so a phrase can be found wherever the lines break."""
    return " ".join(text.split())


def skill_step(number: int) -> str:
    text = (SKILL_DIR / "SKILL.md").read_text()
    match = re.search(rf"^## {number}\. .*?(?=^## )", text + "\n## end", re.MULTILINE | re.DOTALL)
    assert match, f"SKILL.md has no step {number}"
    return flat(match.group(0))


def test_skill_stops_before_editing_on_python_310_pydantic_1_or_permit_2() -> None:
    preflight = skill_step(1)

    assert "**If permit is 2.x**" in preflight
    assert "permit-python-3-migration skill" in preflight
    assert "Stop if anything says Python below 3.11:" in preflight
    assert "any V1 finding" in preflight
    assert "Stop if the project runs on pydantic 1:" in preflight
    assert preflight.count("Edit nothing.") == 2
    assert preflight.count("[Staying on 3.x](#staying-on-3x)") == 2
    assert preflight.count("Continue only when the user confirms") == 2
    assert "Raise the V1 pins the user approved in step 1" in skill_step(3)


def test_skill_leaves_judgement_calls_and_checks_to_the_project() -> None:
    assert "Don't guess." in skill_step(5)
    assert "Remove imports an edit leaves unused" in skill_step(4)
    verify = skill_step(6)
    for check in (
        "tests",
        "type checker",
        "linter",
        "deprecation warnings as errors",
        "Re-run the scan",
    ):
        assert check in verify, check


def test_skill_is_self_contained_and_small() -> None:
    files = sorted(
        path.relative_to(SKILL_DIR).as_posix()
        for path in SKILL_DIR.rglob("*")
        if path.is_file() and "__pycache__" not in path.parts
    )
    assert files == ["SKILL.md", "references/changes.md", "scripts/scan.py"]
    for path in (SKILL_DIR / "SKILL.md", CHANGES):
        text = path.read_text()
        assert "MIGRATION.md" not in text
        assert not re.search(r"(?<![.\w])\.\./", text)
    assert len((SKILL_DIR / "SKILL.md").read_text().splitlines()) < 500
    for link in re.findall(
        r"`(references/[\w./-]+|scripts/[\w./-]+)`", (SKILL_DIR / "SKILL.md").read_text()
    ):
        assert (SKILL_DIR / link).is_file(), link
    assert SCANNER.stat().st_mode & 0o111, "scan.py is not executable"


FLAT_CALL_TEST = """
from permit import UserRead


def test_v1_method():
    UserRead.model_construct(key="alice").dict()
"""


def test_the_documented_deprecation_run_fails_on_a_v1_method(tmp_path: Path) -> None:
    command = re.search(
        r"^\s*python -m pytest((?: -W \S+)+)\s*$",
        (SKILL_DIR / "SKILL.md").read_text(),
        re.MULTILINE,
    )
    assert command, "SKILL.md has no `python -m pytest -W ...` command"
    assert f"`{command.group(0).strip()}`" in flat(read_guide())
    (tmp_path / "test_v1.py").write_text(FLAT_CALL_TEST)

    options = ", ".join(repr(option) for option in shlex.split(command.group(1)))
    result = run_python(
        "import sys, pytest\n"
        f"sys.exit(pytest.main(['-q', '-p', 'no:cacheprovider', '-p', 'no:asyncio', {options},"
        " 'test_v1.py']))",
        tmp_path,
    )

    assert "1 failed" in result.stdout, result.stdout + result.stderr
    assert "PydanticDeprecatedSince20" in result.stdout, result.stdout


# ---------------------------------------------------------------------------
# The guide, the catalogue, the scanner, pyproject.toml and the SDK
# ---------------------------------------------------------------------------


def read_guide() -> str:
    """MIGRATION.md's 3.x to 4.0.0 guide, which comes before its 2.x to 3.0.0 guide."""
    text = MIGRATION.read_text()
    assert text.startswith(f"{GUIDE_HEADING}\n"), f"MIGRATION.md does not start {GUIDE_HEADING!r}"
    assert text.count(f"\n{NEXT_GUIDE_HEADING}\n") == 1
    return text.split(f"\n{NEXT_GUIDE_HEADING}\n", 1)[0]


def read(path: Path) -> str:
    return read_guide() if path == MIGRATION else path.read_text()


def guide_part(heading: str) -> str:
    """The 4.0 guide's text under a heading line, up to the next heading, its wrapping undone."""
    match = re.search(
        rf"^{re.escape(heading)}\n(.*?)(?=^#)", read_guide(), re.MULTILINE | re.DOTALL
    )
    assert match, f"the 4.0 guide has no {heading!r} heading"
    return flat(match.group(1))


def doc_section(path: Path, change: str) -> str:
    """The text under a change's `### ID. Title` heading, up to the next heading."""
    match = re.search(
        rf"^### {change}\. .*?(?=^##)", read(path) + "\n## end", re.MULTILINE | re.DOTALL
    )
    assert match, f"{path.name} has no section for {change}"
    return match.group(0)


def change_headings(path: Path) -> dict[str, str]:
    headings = re.findall(r"^#{2,4} ([A-Z]\d+)\. (.+)$", read(path), re.MULTILINE)
    ids = [change for change, _ in headings]
    assert len(ids) == len(set(ids)), f"{path.name} has a change ID twice"
    return dict(headings)


def test_every_change_id_is_in_both_docs_under_the_same_heading() -> None:
    catalogue = change_headings(CHANGES)

    assert catalogue == change_headings(MIGRATION)
    assert set(catalogue) == set(scan.TITLES) | UNSCANNED
    for change, title in scan.TITLES.items():
        assert catalogue[change] == title, change
    for change in UNSCANNED:
        assert f"the scan does not report {change}." in doc_section(CHANGES, change)


def test_the_catalogue_contents_list_every_change() -> None:
    contents = CHANGES.read_text().split("## Contents", 1)[1].split("\n### ", 1)[0]

    for change in change_headings(CHANGES):
        assert f"[{change}" in contents, change


def test_the_guide_contents_and_links_point_at_its_headings() -> None:
    guide = read_guide()
    slugs = {
        re.sub(r"[^\w\- ]", "", heading.lower()).replace(" ", "-")
        for heading in re.findall(r"^#{1,4} (.+)$", MIGRATION.read_text(), re.MULTILINE)
    }

    for anchor in re.findall(r"\]\(#([\w-]+)\)", guide):
        assert anchor in slugs, anchor


def doc_mapping(path: Path) -> dict[str, tuple[str, dict[str, str] | None]]:
    rows = re.findall(
        r"^\| `permit\.api\.(\w+)\(\)` \| `(permit\.[\w.]+)\(\)` \|(.*)\|$",
        read(path),
        re.MULTILINE,
    )
    mapping: dict[str, tuple[str, dict[str, str] | None]] = {}
    for old, new, keywords in rows:
        assert old not in mapping, f"{path.name} lists {old} twice"
        renames = dict(re.findall(r"`(\w+)=` becomes `(\w+)=`", keywords))
        mapping[old] = (new, None if "three arguments" in keywords else renames)
    return mapping


def test_the_21_method_mapping_matches_the_sdk_both_docs_and_both_scanners() -> None:
    scanner = {old: (f"permit.{new}", renames) for old, (new, renames) in scan.FLAT_METHODS.items()}

    assert len(scanner) == 21
    assert doc_mapping(CHANGES) == scanner
    assert doc_mapping(MIGRATION) == scanner
    assert scan.FLAT_METHODS == scan_3.DEPRECATED_METHODS
    assert scan.ASSIGNMENT_KEYS == scan_3.ASSIGNMENT_KEYS
    with SyncPermit(PermitConfig(token="permit_key_test")) as sync_client:
        for client in (Permit(PermitConfig(token="permit_key_test")), sync_client):
            for old, (new, renames) in scanner.items():
                assert not hasattr(client.api, old), f"permit.api.{old} still exists"
                replacement: Any = client
                for part in new.removeprefix("permit.").split("."):
                    replacement = getattr(replacement, part)
                parameters = list(inspect.signature(replacement).parameters)
                if renames is None:
                    assert len(parameters) == 1, new
                else:
                    assert set(renames.values()) <= set(parameters), new


def test_the_removed_flat_method_raises_the_error_the_guide_quotes() -> None:
    section = flat(doc_section(MIGRATION, "R1"))

    removed = "get_user"
    with pytest.raises(AttributeError) as error:
        getattr(Permit(PermitConfig(token="permit_key_test")).api, removed)
    assert f"`AttributeError: {error.value}`" in section
    with SyncPermit(PermitConfig(token="permit_key_test")) as sync_client:
        assert f"`'{type(sync_client.api).__name__}'` on the blocking client" in section
        assert not hasattr(sync_client.api, "get_user")


def test_the_r2_list_of_what_permit_error_also_catches_is_complete() -> None:
    match = re.search(
        r"`except PermitError` catches more: (.*?) too\.", flat(doc_section(MIGRATION, "R2"))
    )
    assert match, "R2 no longer lists what `except PermitError` catches"
    named = {getattr(permit, name) for name in re.findall(r"`(\w+)`", match.group(1))}
    others = {
        value
        for value in vars(permit.exceptions).values()
        if isinstance(value, type)
        and issubclass(value, permit.PermitError)
        and not issubclass(value, permit.PermitConnectionError)
    } - {permit.PermitError}

    assert permit.PermitConnectionError.__bases__ == (permit.PermitError,)
    assert named <= others
    for error in others:
        assert issubclass(error, tuple(named)), f"R2 does not say PermitError catches {error}"


def test_the_r4_statements_about_the_arguments_of_list(
    httpserver: HTTPServer, config: PermitConfig
) -> None:
    section = flat(doc_section(MIGRATION, "R4"))

    with SyncPermit(config) as client:
        instances: Any = client.api.resource_instances
        parameters = inspect.signature(instances.list).parameters
        with pytest.raises(pydantic.ValidationError) as caught:
            instances.list(1, 100, "default", "document", None)

    (entry,) = caught.value.errors()
    assert entry["type"] == "unexpected_positional_argument"
    assert (
        "So does a fifth positional argument, which only `detailed_key` could be "
        f"(`{entry['type']}`)." in section
    )
    assert not httpserver.log
    assert "detailed_key" not in parameters
    assert parameters["search_key"].kind == inspect.Parameter.KEYWORD_ONLY
    assert "its `search_key` is keyword-only" in section


def test_the_removed_names_are_gone_and_their_replacements_are_there() -> None:
    for module_name, name in scan.REMOVED:
        full = f"{module_name}.{name}"
        if module_name in scan.REMOVED_MODULES or full in scan.REMOVED_MODULES:
            assert (
                importlib.util.find_spec(
                    module_name if module_name in scan.REMOVED_MODULES else full
                )
                is None
            ), f"{full} still exists"
            continue
        module = importlib.import_module(module_name)
        assert not hasattr(module, name), f"{full} still exists"
    for name, home in scan.DEPRECATED_MODULE_NAMES.items():
        assert hasattr(importlib.import_module(home), name), f"{home}.{name}"
    for module_name, name in scan.PYDANTIC_2_NAMES:
        assert getattr(importlib.import_module(module_name), name) is getattr(pydantic, name)
    for removed, (change, safety, message) in scan.REMOVED.items():
        if change == "R6" and safety == SAFE:
            replacement = re.fullmatch(r"use (\w+), the same class", message)
            assert replacement, removed
            assert hasattr(permit, replacement.group(1))
            assert hasattr(models, replacement.group(1))


def removed_rows(path: Path, change: str) -> dict[tuple[str, str], str | None]:
    """(module, name) -> the Safety cell, for each name a change's table lists `from` a module."""
    rows: dict[tuple[str, str], str | None] = {}
    for line in doc_section(path, change).splitlines():
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if not line.lstrip().startswith("|") or len(cells) < 2 or set(cells[0]) <= {"-", " "}:
            continue
        safety = cells[2] if len(cells) > 2 and cells[2] in (SAFE, REVIEW) else None
        for group in cells[0].split(";"):
            if " from " not in group:
                continue
            names, modules = group.split(" from ", 1)
            for name in re.findall(r"`(\w+)`", names):
                for module in re.findall(r"`(permit[\w.]*)`", modules):
                    rows[(module, name)] = safety
    return rows


def test_the_removed_name_tables_match_the_scanner() -> None:
    for change in ("R6", "R7"):
        scanner = {
            key: safety for key, (found, safety, _) in scan.REMOVED.items() if found == change
        }
        assert removed_rows(CHANGES, change) == scanner, change
        section = doc_section(MIGRATION, change)
        for module, name in scanner:
            assert f"`{name}`" in section or f"`{module}.{name}`" in section, (
                f"MIGRATION.md {change} does not name {name}"
            )
    catalogue = flat(doc_section(CHANGES, "R7"))
    guide = flat(doc_section(MIGRATION, "R7"))
    for name, home in scan.DEPRECATED_MODULE_NAMES.items():
        assert re.search(rf"`{name}`[^;.]* from `{re.escape(home)}`", catalogue), name
    for _, name in scan.PYDANTIC_2_NAMES:
        assert f"`{name}`" in catalogue, name
        assert f"`{name}`" in guide, name


def requirement_cells(path: Path) -> dict[str, tuple[str, str]]:
    """The V3 table: package -> (permit 3.2.0's requirement, permit 4.0.0's)."""
    return {
        name: (old, new)
        for name, old, new in re.findall(
            r"^\| `([\w-]+)` \| `([^`]+)` \| `([^`]+)` \|$",
            doc_section(path, "V3"),
            re.MULTILINE,
        )
    }


def pyproject_requirements() -> list[Requirement]:
    with (REPO_ROOT / "pyproject.toml").open("rb") as file:
        return [Requirement(line) for line in tomllib.load(file)["project"]["dependencies"]]


def test_the_floor_tables_the_scanner_and_pyproject_agree() -> None:
    current = {
        requirement.name: str(requirement.specifier)
        for requirement in pyproject_requirements()
        if requirement.name != "pydantic"
    }
    table = requirement_cells(CHANGES)

    assert requirement_cells(MIGRATION) == table
    assert {name: SpecifierSet(new) for name, (_, new) in table.items()} == {
        name: SpecifierSet(spec) for name, spec in current.items()
    }
    # The 3.2.0 column is what the 3.x skill's scanner holds, which its tests pin to 3.2.0.
    assert {name: f"{name}{old}" for name, (old, _) in table.items()} == {
        name: text for name, text in scan_3.FLOOR_TEXT.items() if name != "pydantic"
    }
    for name, spec in current.items():
        floor = next(item.version for item in SpecifierSet(spec) if item.operator == ">=")
        ceiling = next(item.version for item in SpecifierSet(spec) if item.operator == "<")
        assert scan.FLOORS[name] == [(Version(floor).release, Version(ceiling).release)], name
        assert SpecifierSet(scan.FLOOR_TEXT[name].removeprefix(name)) == SpecifierSet(spec), name
    assert set(scan.FLOORS) == {*current, "pydantic"}
    changed = [name for name, (old, new) in table.items() if old != new]
    assert changed == ["idna"]
    must_act = guide_part("## Who must act for 4.0")
    checklist = guide_part("## Before you upgrade to 4.0")
    for name in changed:
        floor = next(item.version for item in SpecifierSet(current[name]) if item.operator == ">=")
        assert f"`{name}{table[name][1]}`" in doc_section(MIGRATION, "V3"), name
        assert f"**{name} {floor} or later** (V3)" in must_act, name
        assert f"No pin holds {name} below {floor} (V3)" in checklist, name


def test_the_pydantic_floors_match_pyproject_in_both_docs_and_the_scanner() -> None:
    lines = [item for item in pyproject_requirements() if item.name == "pydantic"]

    def floor_on(python: str) -> str:
        (requirement,) = [
            item
            for item in lines
            if item.marker is not None and item.marker.evaluate({"python_version": python})
        ]
        assert requirement.extras == {"email"}
        assert str(requirement.specifier).count(",") == 1
        return str(requirement.specifier)

    floor, floor_314 = "2.10.0", "2.12.0"
    short_floor = floor.rsplit(".", 1)[0]
    assert {floor_on(f"3.{minor}") for minor in (11, 12, 13)} == {f"<3,>={floor}"}
    assert floor_on("3.14") == f"<3,>={floor_314}"
    for path in (MIGRATION, CHANGES):
        section = flat(doc_section(path, "V2"))
        assert f"`pydantic[email]>={floor},<3` on Python 3.11 to 3.13" in section, path.name
        assert f"`pydantic[email]>={floor_314},<3` on Python 3.14" in section, path.name
    assert change_headings(MIGRATION)["V2"] == f"pydantic {short_floor} or later"
    assert f"it requires pydantic {short_floor} or later" in guide_part(GUIDE_HEADING)
    assert (
        f"**pydantic {short_floor} or later** (V2): `pydantic>={floor},<3` on Python 3.11 to "
        f"3.13, and `pydantic>={floor_314},<3` on 3.14." in guide_part("## Who must act for 4.0")
    )
    assert (
        f"no pin holds pydantic below {floor}, or below {floor_314} on Python 3.14 (V2)"
        in guide_part("## Before you upgrade to 4.0")
    )
    assert f"`pydantic>={floor},<3`, or `pydantic>={floor_314},<3`" in skill_step(3)
    assert scan.FLOORS["pydantic"] == [(Version(floor).release, (3,))]
    assert scan.FLOOR_TEXT["pydantic"] == f"pydantic>={floor},<3 (>={floor_314},<3 on Python 3.14)"


def test_the_python_floor_matches_pyproject() -> None:
    with (REPO_ROOT / "pyproject.toml").open("rb") as file:
        requires_python = tomllib.load(file)["project"]["requires-python"]

    assert requires_python == ">=3.11"
    floor = requires_python.removeprefix(">=")
    assert change_headings(MIGRATION)["V1"] == f"Python {floor} or later"
    assert f"**Python {floor} or later** (V1)" in guide_part("## Who must act for 4.0")
    assert f"uses Python {floor} or later" in guide_part("## Before you upgrade to 4.0")
    assert f'requires-python = "{requires_python}"' in diff_sides("V1")[1]
    assert not scan.python_below_311(requires_python)
    assert scan.python_below_311(">=3.10")


def safety_markers(section: str) -> set[str]:
    bold = re.findall(r"\*\*(SAFE|NEEDS-REVIEW)\b", section)
    cells = re.findall(r"\| (SAFE|NEEDS-REVIEW) \|", section)
    return set(bold) | set(cells)


def test_the_catalogue_states_the_safety_the_scanner_reports(tmp_path: Path) -> None:
    write(
        tmp_path,
        {
            "requirements-dev.txt": (
                "permit @ git+https://github.com/permitio/permit-python\npydantic<2\n"
            ),
            "app.py": """
                import permit
                from permit import EmailConfigurationCreate


                class Denied(permit.PermitException):
                    pass


                def f(api, client, config, settings):
                    api.get_user("u")
                    client.api.tenants.add_user("acme", {"key": "alice"})
                    config.log.log_as_json
                    EmailConfigurationCreate(__root__=settings)
            """,
        },
    )
    reported: dict[str, set[str]] = {}
    for _, _, change, safety in findings(sample_app("v32_app")) + findings(tmp_path):
        reported.setdefault(change, set()).add(safety)

    for change in set(change_headings(CHANGES)) - UNSCANNED:
        assert safety_markers(doc_section(CHANGES, change)) == reported.get(change, set()), change


def test_the_catalogue_never_calls_an_untraced_receiver_safe() -> None:
    items: list[list[str]] = []
    for line in CHANGES.read_text().splitlines():
        if re.match(r"^\s*- ", line):
            items.append([line.strip()])
        elif items and line.strip() and not line.startswith(("#", "|")):
            items[-1].append(line.strip())
    for item in (" ".join(lines) for lines in items):
        if "not traced" in item:
            assert "NEEDS-REVIEW" in item, item


def test_the_guide_points_at_this_skill_and_its_scanner() -> None:
    section = read_guide().split("## Migrate to 4.0 with an AI agent", 1)[1]

    assert f"tree/main/skills/{SKILL_DIR.name})" in section
    assert f"python3 .claude/skills/{SKILL_DIR.name}/scripts/scan.py . --json" in section
    assert f"`{SKILL_DIR.name}.skill`" in section


# ---------------------------------------------------------------------------
# The guide's statements about the SDK
# ---------------------------------------------------------------------------


def sdk_models() -> dict[str, type[pydantic.BaseModel]]:
    """The models permit.api.models defines, by the names they are imported by.

    pydantic 2.14 also stores the module's parametrized generics there, such as
    `RootModel[Union[...]]`, under names no import can use.
    """
    return {
        name: cls
        for name, cls in vars(models).items()
        if name.isidentifier()
        and isinstance(cls, type)
        and issubclass(cls, pydantic.BaseModel)
        and cls.__module__ == models.__name__
    }


def url_fields() -> set[tuple[str, str]]:
    """(model, field) for every field of an SDK model that holds an AnyUrl."""
    found = set()
    for name, cls in sdk_models().items():
        for field_name, field in cls.model_fields.items():
            if pydantic.AnyUrl in (typing.get_args(field.annotation) or (field.annotation,)):
                found.add((name, field_name))
    return found


def test_the_m7_list_names_every_url_field() -> None:
    section = flat(doc_section(MIGRATION, "M7"))
    expected = {
        ("ErrorDetails", "support_link"),
        ("EmailTemplateRead", "redirect_to"),
        ("EmailTemplateUpdate", "redirect_to"),
        ("MailgunEmailConfigurationCreate", "domain"),
        ("MailgunEmailConfigurationRead", "domain"),
        ("PDPContext", "backend_tier"),
    }

    assert url_fields() == expected
    for model, field in expected:
        assert f"`{model}`" in section, model
        assert f"`{field}`" in section, field


def test_the_m8_root_models_are_the_only_root_models() -> None:
    roots = {name for name, cls in sdk_models().items() if issubclass(cls, pydantic.RootModel)}
    what_changed = flat(doc_section(MIGRATION, "M8")).split("**Who is affected:**", 1)[0]

    assert roots == scan.ROOT_MODELS
    assert set(re.findall(r"`(\w+)`", what_changed)) & set(sdk_models()) == roots


def test_the_m1_table_gives_the_pydantic_2_names_the_scanner_suggests() -> None:
    rows = re.findall(r"^ *\| (`.+?) \| (`.+?) \|$", doc_section(MIGRATION, "M1"), re.MULTILINE)
    renamed = {old: new for old, (new, _) in {**scan.V1_METHODS, **scan.V1_ATTRIBUTES}.items()}

    for old, new in renamed.items():
        (right,) = [right for left, right in rows if re.search(rf"\.{old}(?!\w)", left)]
        assert re.search(rf"\.{new}(?!\w)", right), f"M1 gives {right} for {old}"
    for _, right in rows:
        for name in re.findall(r"`(?:Model)?\.(\w+)", right):
            assert hasattr(models.UserRead, name), name
        for name in re.findall(r"`field\.(\w+)", right):
            assert hasattr(FieldInfo, name), name
        for owner, name in re.findall(r"`pydantic\.(\w+)\(\w+\)\.(\w+)", right):
            assert hasattr(getattr(pydantic, owner), name), f"{owner}.{name}"


def test_the_m4_statements_about_a_validation_error() -> None:
    with pytest.raises(pydantic.ValidationError) as caught:
        UserCreate.model_validate({"key": True})
    error = caught.value
    message = re.sub(r"/2\.\d+/", "/2.13/", str(error))

    block = re.search(r"```text\n(.*?)```", doc_section(MIGRATION, "M4"), re.DOTALL)
    assert block, "M4 has no example message"
    assert message == textwrap.dedent(block.group(1)).strip()
    assert "True" not in str(error)
    (entry,) = error.errors()
    assert entry["type"] == "string_type"
    assert entry["input"] == "<hidden>"
    assert '"input":"<hidden>"' in error.json()
    assert error.__cause__ is None
    assert error.__context__ is None
    # A validator of the project's own, which M4 says still has the refused value.
    with pytest.raises(pydantic.ValidationError) as caught:
        pydantic.TypeAdapter(UserCreate).validate_python({"key": True})
    own = caught.value
    assert own.errors()[0]["input"] is True
    assert "input" not in own.errors(include_input=False)[0]
    assert '"input"' not in own.json(include_input=False)


def test_the_m4_list_of_what_still_shows_part_of_the_input() -> None:
    m4 = flat(doc_section(MIGRATION, "M4"))
    assert "What still shows part of the input: `loc` names the keys of a dict that was given" in m4
    assert "a parser's message can quote one character of the value and its position" in m4

    with pytest.raises(pydantic.ValidationError) as caught:
        models.ResourceCreate(key="doc", name="Doc", actions={"key-of-the-input": NOT_A_KEY})
    assert caught.value.errors()[0]["loc"][:2] == ("actions", "key-of-the-input")
    with pytest.raises(pydantic.ValidationError) as caught:
        models.UserRead.model_validate({**user_json("alice"), "id": "Zq9-not-a-uuid"})
    (entry,) = caught.value.errors()
    assert entry["input"] == "<hidden>"
    assert "found `Z` at" in entry["msg"]


def test_the_m4_parser_message_can_give_the_length_of_the_input() -> None:
    m4 = flat(doc_section(MIGRATION, "M4"))
    assert "or give its length, such as the first character a UUID doesn't allow or the" in m4
    assert "length of a UUID that is too short or too long" in m4

    with pytest.raises(pydantic.ValidationError) as caught:
        models.UserRead.model_validate({**user_json("alice"), "id": "abc"})
    (entry,) = caught.value.errors()
    assert entry["input"] == "<hidden>"
    assert "invalid length" in entry["msg"]
    assert entry["msg"].endswith("found 3")


def test_the_m4_reason_for_a_refused_email_address_is_the_3x_text() -> None:
    address = "part_of_it@example com"
    with pytest.raises(pydantic.ValidationError) as caught:
        UserCreate(key="user-1", email=address)
    (entry,) = caught.value.errors()
    with pytest.raises(pydantic.ValidationError) as own:
        pydantic.TypeAdapter(UserCreate).validate_python({"key": "user-1", "email": address})

    assert entry["msg"] == "value is not a valid email address"
    assert "ctx" not in entry
    m4 = " ".join(doc_section(MIGRATION, "M4").split())
    assert '"value is not a valid email address", as in 3.x' in m4
    # A validator of the project's own keeps email-validator's reason, as M4 says.
    assert own.value.errors()[0]["msg"] != entry["msg"]


def test_the_dump_of_a_field_set_to_another_type_warns_only_when_asked() -> None:
    section = re.search(
        r"^## Other changes in 4\.0\n(.*?)(?=^## )", read(MIGRATION), re.MULTILINE | re.DOTALL
    )
    assert section
    assert "`model_dump(warnings=True)` asks for it" in section.group(1)
    user = UserCreate(key="user-1")
    user.key = typing.cast("Any", 5)

    with warnings.catch_warnings():
        warnings.simplefilter("error")
        assert user.model_dump()["key"] == 5
        assert '"key":5' in user.model_dump_json()
    with pytest.warns(UserWarning, match="serialized value may not be as expected"):
        user.model_dump(warnings=True)


def other_changes() -> str:
    """The guide's 'Other changes in 4.0' section, with its line wrapping undone."""
    section = re.search(
        r"^## Other changes in 4\.0\n(.*?)(?=^## )", read(MIGRATION), re.MULTILINE | re.DOTALL
    )
    assert section, "MIGRATION.md has no 'Other changes in 4.0'"
    return flat(section.group(1))


@pytest.mark.parametrize("exit_type", [SystemExit, KeyboardInterrupt])
def test_a_blocking_call_whose_coroutine_exits_raises_it_and_the_next_call_works(
    httpserver: HTTPServer,
    config: PermitConfig,
    monkeypatch: pytest.MonkeyPatch,
    exit_type: type[BaseException],
) -> None:
    other = other_changes()
    assert "raises `SystemExit` or `KeyboardInterrupt` on the client's event loop" in other
    assert "the calling thread gets it, and the client's next call works" in other
    httpserver.expect_request(f"{FACTS}/users/user-1", method="GET").respond_with_json(
        user_json("user-1")
    )

    async def exit_instead(*_args: Any, **_kwargs: Any) -> None:
        raise exit_type

    with SyncPermit(config) as blocking:
        with monkeypatch.context() as patch:
            patch.setattr(aiohttp.ClientSession, "_request", exit_instead)
            with pytest.raises(exit_type):
                blocking.api.users.get("user-1")
        assert blocking.api.users.get("user-1").key == "user-1"


def test_the_elements_settings_keep_the_type_of_the_value_given() -> None:
    other = other_changes()
    assert "A field that takes a string, a number or a bool keeps the type of the value" in other
    assert (
        "a value in the `settings` of `ElementsConfigCreate`, `ElementsConfigUpdate` and"
        ' `ElementsConfigRead` stays `True`, `False` or `"123"` (3.x gave `1`, `0` and `123`)'
        in other
    )
    settings = {"flag": True, "off": False, "digits": "123"}

    for model in (models.ElementsConfigCreate, models.ElementsConfigUpdate):
        field = model.model_fields["settings"]
        parsed: dict[str, Any] = pydantic.TypeAdapter(field.annotation).validate_python(settings)
        assert [(type(value), value) for value in parsed.values()] == [
            (bool, True),
            (bool, False),
            (str, "123"),
        ]
    read: Any = models.ElementsConfigRead.model_fields["settings"].annotation
    assert read == models.ElementsConfigCreate.model_fields["settings"].annotation

    # 3.x's models were pydantic.v1 models, whose unions take the first type that accepts a value.
    as_3x = pydantic.v1.parse_obj_as(read, settings)
    assert [(type(value), value) for value in as_3x.values()] == [(int, 1), (int, 0), (int, 123)]


# Values of the wrong type, typed Any so that the type checkers let the SDK refuse them.
NOT_A_KEY: Any = object()
NOT_A_COUNT: Any = "many"
FRACTION: Any = 10.5


def test_the_m4_loc_gives_a_positional_argument_as_its_index(config: PermitConfig) -> None:
    with SyncPermit(config) as blocking:
        with pytest.raises(pydantic.ValidationError) as positional:
            blocking.api.users.get(NOT_A_KEY)
        with pytest.raises(pydantic.ValidationError) as keyword:
            blocking.api.users.list(per_page=NOT_A_COUNT)
    with pytest.raises(pydantic.ValidationError) as awaited:
        asyncio.run(Permit(config).api.users.get(NOT_A_KEY))

    index = positional.value.errors()[0]["loc"][0]
    assert index == 1
    assert awaited.value.errors()[0]["loc"][0] == index
    assert keyword.value.errors()[0]["loc"] == ("per_page",)
    assert (
        f"`loc` gives a positional argument as its index, `{index}` for the first argument after "
        "`self`, and a keyword argument as its name." in flat(doc_section(MIGRATION, "M4"))
    )


def test_the_m4_title_of_a_method_error_is_its_class_and_method(config: PermitConfig) -> None:
    with pytest.raises(pydantic.ValidationError) as caught:
        SyncPermit(config).api.users.get(NOT_A_KEY)

    assert caught.value.title == "UsersApi.get"
    assert str(caught.value).startswith("1 validation error for UsersApi.get\n")
    m4 = flat(doc_section(MIGRATION, "M4"))
    assert "is the class and method, such as `UsersApi.get`" in m4
    assert "3.x gave the method's name, such as `Get`" in m4


def test_the_m5_async_method_raises_when_awaited(config: PermitConfig) -> None:
    coroutine = Permit(config).api.users.get(NOT_A_KEY)

    with pytest.raises(pydantic.ValidationError):
        asyncio.run(coroutine)
    with SyncPermit(config) as blocking, pytest.raises(pydantic.ValidationError):
        blocking.api.users.get(NOT_A_KEY)
    assert (
        "in 4.0 that line returns a coroutine, and `await coro` raises. The blocking client still "
        "raises at the call." in flat(doc_section(MIGRATION, "M5"))
    )


def test_the_m5_mock_of_an_async_method_is_an_async_mock(config: PermitConfig) -> None:
    m5 = flat(doc_section(MIGRATION, "M5"))
    assert "`create_autospec()` replace one with an `AsyncMock`, where 3.x gave a `MagicMock`" in m5
    assert "`await` now returns that awaitable" in m5
    assert "set `return_value` to the value itself, or `side_effect` to an `async def`" in m5

    async def value(*_args: Any, **_kwargs: Any) -> str:
        return "value"

    async def calls() -> list[Any]:
        users = Permit(config).api.users
        awaitable = asyncio.get_running_loop().create_future()
        awaitable.set_result("value")
        results: list[Any] = []
        for returned in (awaitable, "value"):
            with unittest.mock.patch.object(type(users), "get") as patched:
                assert isinstance(patched, unittest.mock.AsyncMock)
                patched.return_value = returned
                results.append(await users.get("user-1"))
        with unittest.mock.patch.object(type(users), "get") as patched:
            patched.side_effect = value
            results.append(await users.get("user-1"))
        return results

    returned_awaitable, *values = asyncio.run(calls())
    assert isinstance(returned_awaitable, asyncio.Future)
    assert values == ["value", "value"]


@pytest.mark.parametrize(
    ("value", "example"),
    [
        pytest.param(
            {"key": True}, "a bool for a string field: `UserCreate(key=True)`", id="bool-for-str"
        ),
        pytest.param(
            {"key": "alice\n"},
            'a key that ends in a newline: `UserCreate(key="alice\\n")`',
            id="trailing-newline",
        ),
        pytest.param(
            {"key": "alice", "attributes": [("team", {})]},
            'a list of pairs for a dict field, such as `attributes=[("team", {...})]`',
            id="pairs-for-dict",
        ),
    ],
)
def test_the_m6_refused_input(value: dict[str, Any], example: str) -> None:
    assert example in flat(doc_section(MIGRATION, "M6"))
    with pytest.raises(pydantic.ValidationError):
        UserCreate.model_validate(value)


def test_the_m6_accepted_input_and_the_refused_float(
    httpserver: HTTPServer, config: PermitConfig
) -> None:
    section = flat(doc_section(MIGRATION, "M6"))
    httpserver.expect_request(f"{FACTS}/users/123", method="GET").respond_with_json(
        user_json("123")
    )
    key = UserCreate.model_validate({"key": 123}).key

    with SyncPermit(config) as blocking:
        blocking.api.users.get(typing.cast("Any", 123))
        with pytest.raises(pydantic.ValidationError):
            blocking.api.users.list(per_page=FRACTION)

    assert key == "123"
    assert f'`UserCreate(key=123).key` is `"{key}"`' in section
    assert [request.path for request, _ in httpserver.log] == [f"{FACTS}/users/123"]
    assert "`permit.api.users.get(123)` requests `/users/123`" in section
    assert f"`permit.api.users.list(per_page={FRACTION})`" in section


@pytest.mark.parametrize(
    "user",
    [
        pytest.param({"key": "user-1", "first_name": True}, id="bool-for-str"),
        pytest.param({"key": "user-1", "attributes": [("team", "x")]}, id="pairs-for-attributes"),
        pytest.param(
            {
                "key": "user-1",
                "role_assignments": [models.RoleAssignmentCreate(role="viewer", user="user-1")],
            },
            id="another-model-for-a-role-assignment",
        ),
        pytest.param({"key": "user-1", "email": True}, id="bool-for-an-email"),
    ],
)
def test_the_m6_users_sync_refuses_a_dict_3x_sent(
    httpserver: HTTPServer, config: PermitConfig, user: dict[str, Any]
) -> None:
    m6 = flat(doc_section(MIGRATION, "M6"))
    assert "`users.sync()` with a dict raises it too when the dict's only invalid values" in m6
    assert "3.x sent such a dict, converted where pydantic 1 could convert it" in m6

    with pytest.raises(pydantic.ValidationError):
        SyncPermit(config).api.users.sync(user)
    assert httpserver.log == []


class Team(enum.Enum):
    ALICE = "alice"


def test_the_m6_input_that_3x_refused_and_4_0_accepts(
    httpserver: HTTPServer, config: PermitConfig
) -> None:
    httpserver.expect_request(f"{FACTS}/users/alice", method="GET").respond_with_json(
        user_json("alice")
    )
    m6 = flat(doc_section(MIGRATION, "M6"))
    assert "an `Enum` member for a string field, taken as its value" in m6
    assert "a date without a time, such as `2024-01-02`, for a `datetime` field" in m6

    assert UserCreate(key=Team.ALICE).key == "alice"
    assert SyncPermit(config).api.users.get(typing.cast("Any", Team.ALICE)).key == "alice"
    user = models.UserRead.model_validate({**user_json("alice"), "created_at": "2024-01-02"})
    assert user.created_at == dt.datetime(2024, 1, 2)  # noqa: DTZ001 - naive, as M6 says
    assert user.created_at.tzinfo is None


# ---------------------------------------------------------------------------
# The guide's diffs run on 4.0
# ---------------------------------------------------------------------------


def diff_sides(change: str) -> tuple[str, str]:
    """The code before and after the first diff under a change's heading in the 4.0 guide."""
    block = re.search(r"```diff\n(.*?)```", doc_section(MIGRATION, change), re.DOTALL)
    assert block, f"MIGRATION.md {change} has no diff"
    return split_diff(block.group(1))


def split_diff(block: str) -> tuple[str, str]:
    """The code before and after a diff block's changes."""
    before: list[str] = []
    after: list[str] = []
    for line in textwrap.dedent(block).splitlines():
        marker, code = line[:2], line[2:]
        if marker in ("- ", "  ", ""):
            before.append(code)
        if marker in ("+ ", "  ", ""):
            after.append(code)
    return "\n".join(before), "\n".join(after)


def run_snippet(code: str, namespace: dict[str, Any]) -> dict[str, Any]:
    """Run a snippet from the guide, as a coroutine when it awaits, and return what it bound."""
    # The snippets are the guide's own examples, which is what these tests check.
    if "await " not in code:
        exec(code, namespace)  # noqa: S102
        return namespace
    exec(  # noqa: S102
        f"async def _snippet():\n{textwrap.indent(code, '    ')}\n    return locals()\n", namespace
    )
    bound: dict[str, Any] = asyncio.run(namespace["_snippet"]())
    return bound


TIMESTAMP = "2024-01-01T00:00:00+00:00"
UUID_TEXT = "00000000-0000-4000-8000-000000000001"
IDS = {
    "id": UUID_TEXT,
    "organization_id": UUID_TEXT,
    "project_id": UUID_TEXT,
    "environment_id": UUID_TEXT,
}


def user_json(key: str) -> dict[str, Any]:
    return {**IDS, "key": key, "created_at": TIMESTAMP, "updated_at": TIMESTAMP}


def test_the_guide_u1_diff_moves_to_4x() -> None:
    before, after = diff_sides("U1")

    assert Version("3.2.0") in Requirement(before).specifier
    assert Version("4.0.0") not in Requirement(before).specifier
    assert Version("4.0.0") in Requirement(after).specifier
    assert Version("5.0.0") not in Requirement(after).specifier


@pytest.mark.parametrize(("change", "name"), [("V2", "pydantic"), ("V3", "idna")])
def test_the_guide_dependency_diffs_reach_the_floor(change: str, name: str) -> None:
    before, after = diff_sides(change)
    (current,) = {
        str(item.specifier)
        for item in pyproject_requirements()
        if item.name == name
        and (item.marker is None or item.marker.evaluate({"python_version": "3.11"}))
    }
    floor = next(spec.version for spec in SpecifierSet(current) if spec.operator == ">=")

    assert Version(floor) in Requirement(after).specifier
    assert Version(floor) not in Requirement(before).specifier
    assert Requirement(after).specifier == SpecifierSet(current)


def test_the_guide_r1_diff_sends_the_requests_and_the_old_calls_fail(
    httpserver: HTTPServer, config: PermitConfig
) -> None:
    assignment = {
        **IDS,
        "user": "user-1",
        "role": "editor",
        "tenant": "default",
        "user_id": UUID_TEXT,
        "role_id": UUID_TEXT,
        "tenant_id": UUID_TEXT,
        "created_at": TIMESTAMP,
    }
    httpserver.expect_request(f"{FACTS}/users/user-1", method="GET").respond_with_json(
        user_json("user-1")
    )
    httpserver.expect_request(f"{FACTS}/users/user-1/roles", method="POST").respond_with_json(
        assignment
    )
    before, after = diff_sides("R1")

    assert run_snippet(after, {"permit": Permit(config)})["user"].key == "user-1"
    assert [(request.method, request.path) for request, _ in httpserver.log] == [
        ("GET", f"{FACTS}/users/user-1"),
        ("POST", f"{FACTS}/users/user-1/roles"),
    ]
    assert json.loads(httpserver.log[1][0].get_data()) == {
        "role": "editor",
        "tenant": "default",
    }
    with pytest.raises(AttributeError, match="has no attribute 'get_user'"):
        run_snippet(before, {"permit": Permit(config)})


def test_the_guide_r2_diff_catches_a_pdp_failure(
    httpserver: HTTPServer, config: PermitConfig
) -> None:
    httpserver.expect_request("/allowed", method="POST").respond_with_data("down", status=503)
    before, after = diff_sides("R2")

    assert run_snippet(after, {"permit": Permit(config)})["allowed"] is False
    with pytest.raises(ImportError, match="PermitException"):
        run_snippet(before, {"permit": Permit(config)})


def test_the_r2_advice_for_code_that_raises_or_derives_from_permit_exception() -> None:
    r2 = flat(doc_section(MIGRATION, "R2"))
    assert "and code that raises it or derives its own exception from it" in r2
    assert "one message argument, so `raise PermitException()` would raise `TypeError`" in r2
    assert "Derive your exception from `PermitError`, as 3.x's `PermitException` did" in r2
    assert "`except PermitConnectionError` doesn't catch it" in r2

    connection_error: Any = permit.PermitConnectionError
    with pytest.raises(TypeError, match="missing 1 required positional argument: 'message'"):
        connection_error()
    with pytest.raises(TypeError, match="takes 2 positional arguments but 3 were given"):
        connection_error("a", "b")

    class ProjectError(permit.PermitError):
        pass

    assert issubclass(permit.PermitConnectionError, permit.PermitError)
    assert not issubclass(ProjectError, permit.PermitConnectionError)


def test_the_guide_r3_diff_creates_the_tenant_user(
    httpserver: HTTPServer, config: PermitConfig
) -> None:
    httpserver.expect_request(f"{FACTS}/tenants/acme/users", method="POST").respond_with_json(
        user_json("alice")
    )
    before, after = diff_sides("R3")

    assert run_snippet(after, {"permit": Permit(config)})["user"].key == "alice"
    assert json.loads(httpserver.log[0][0].get_data()) == {"key": "alice"}
    with pytest.raises(AttributeError, match="has no attribute 'add_user'"):
        run_snippet(before, {"permit": Permit(config)})


def test_the_guide_r4_diff_reads_the_detailed_page(
    httpserver: HTTPServer, config: PermitConfig
) -> None:
    instance = {
        **IDS,
        "key": "doc-1",
        "tenant": "default",
        "resource": "document",
        "resource_id": UUID_TEXT,
        "tenant_id": UUID_TEXT,
        "created_at": TIMESTAMP,
        "updated_at": TIMESTAMP,
        "relationships": [],
    }
    httpserver.expect_request(
        f"{FACTS}/resource_instances/detailed", method="GET"
    ).respond_with_json({"data": [instance], "total_count": 1, "page_count": 1})
    before, after = diff_sides("R4")

    instances = run_snippet(after, {"permit": Permit(config)})["instances"]

    assert [item.key for item in instances] == ["doc-1"]
    assert sorted(httpserver.log[0][0].args.items()) == [
        ("page", "1"),
        ("per_page", "100"),
        ("resource", "document"),
    ]
    with pytest.raises(pydantic.ValidationError, match="unexpected_keyword_argument"):
        run_snippet(before, {"permit": Permit(config)})


def test_the_guide_r5_diff_logs_json_and_the_old_setting_is_ignored() -> None:
    before, after = diff_sides("R5")
    preamble = "from permit import Permit\n"
    log_line = '\nlogger.info("hello")\n'

    new = run_python(preamble + after + log_line, REPO_ROOT)
    old = run_python(preamble + before + "\nprint(repr(permit.config.log))", REPO_ROOT)

    assert new.returncode == 0, new.stderr
    # Only the serialized sink prints: the diff removes loguru's default one, as R5 says to.
    records = new.stderr.strip().splitlines()
    assert len(records) == 1, new.stderr
    assert json.loads(records[0])["record"]["message"] == "hello"
    assert old.returncode == 0, old.stderr
    assert "json" not in old.stdout
    assert not hasattr(permit.config.LoggerConfig(), "log_as_json")


def test_the_guide_import_diffs_import_what_4_0_has() -> None:
    for change in ("R6", "R7"):
        before, after = diff_sides(change)

        found = run_snippet(after, {})
        with pytest.raises(ImportError):
            run_snippet(before, {})
        if change == "R6":
            assert found["RoleData"] is models.RoleData
        else:
            assert found["pydantic_major"] == 2


def test_the_guide_m1_diff_uses_the_pydantic_2_method(
    httpserver: HTTPServer, config: PermitConfig
) -> None:
    httpserver.expect_request(f"{FACTS}/users/user-1", method="GET").respond_with_json(
        user_json("user-1")
    )
    before, after = diff_sides("M1")

    assert run_snippet(after, {"permit": Permit(config)})["data"]["key"] == "user-1"
    with pytest.warns(PydanticDeprecatedSince20, match="`dict` method is deprecated"):
        assert run_snippet(before, {"permit": Permit(config)})["data"]["key"] == "user-1"


def test_the_guide_m1_json_text() -> None:
    user = models.UserRead.model_validate(
        {**user_json("alice"), "created_at": "2024-01-01T00:00:00+00:00"}
    )
    text = user.model_dump_json(include={"key", "created_at"})

    assert text == '{"key":"alice","created_at":"2024-01-01T00:00:00Z"}'
    assert f"`{text}`" in flat(doc_section(MIGRATION, "M1"))


def test_the_m1_field_attributes_that_raise_and_their_pydantic_2_names() -> None:
    m1 = flat(doc_section(MIGRATION, "M1"))
    assert "| `Model.__fields__` | `Model.model_fields` |" in m1
    assert "| `field.required` | `field.is_required()` |" in m1
    assert "| `field.outer_type_`, `field.type_` | `field.annotation` |" in m1
    assert "reading one raises `AttributeError`" in m1

    # Type checkers flag `__fields__` as deprecated, as M1 says, and type it as a method.
    with pytest.warns(PydanticDeprecatedSince20, match="`__fields__` attribute is deprecated"):
        fields: Any = UserCreate.__fields__  # type: ignore[deprecated]  # ty: ignore[deprecated]
    field = fields["key"]
    for name in ("required", "outer_type_", "type_"):
        with pytest.raises(AttributeError, match=name):
            getattr(field, name)
    assert field.is_required()
    assert field.annotation is str


def test_the_guide_m2_diff_makes_a_frozen_subclass_whose_validator_runs() -> None:
    before, after = diff_sides("M2")
    # A module name, which pydantic.v1's validator reads from the class it decorates.
    names = {"__name__": "guide_example", "ResourceRead": models.ResourceRead}

    document_class = run_snippet(after, dict(names))["Document"]
    document = document_class.model_construct(key="doc")
    with pytest.raises(pydantic.ValidationError, match="frozen_instance"):
        document.key = "other"
    with pytest.raises(pydantic.ValidationError, match="admin is reserved"):
        document_class.model_validate({"key": "admin"})
    # pydantic warns about the Config class while it builds the class, before the SDK
    # refuses the class's pydantic.v1 validator with a TypeError that names it.
    with (
        pytest.warns(PydanticDeprecatedSince20, match="class-based `config` is deprecated"),
        pytest.raises(
            TypeError, match=r"(?s)Document cannot subclass a permit model.*Document\.no_admin"
        ),
    ):
        run_snippet(before, dict(names))


def test_the_m2_check_misses_a_v1_field_in_an_annotation_resolved_only_later(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def run_as_module(code: str) -> dict[str, Any]:
        # pydantic resolves a model's annotations in the module that defines it.
        module = ModuleType("guide_example")
        monkeypatch.setitem(sys.modules, module.__name__, module)
        exec(code, module.__dict__)  # noqa: S102 - the test's own code
        return module.__dict__

    m2 = flat(doc_section(MIGRATION, "M2"))
    assert (
        "It does not find a `Field` in an annotation that pydantic can resolve only later, when"
        " the model is rebuilt, such as one that names a class defined further down." in m2
    )
    code = textwrap.dedent("""
        from __future__ import annotations

        from typing import Annotated

        from pydantic.v1 import Field

        from permit.api.models import UserCreate


        class Later(UserCreate):
            nick: Annotated[LaterType, Field(alias="nickname")] | None = None


        complete_when_defined = Later.__pydantic_complete__
        LaterType = int
        Later.model_rebuild()
        user = Later(key="user-1", nickname=3)
    """)
    names = run_as_module(code)
    assert names["complete_when_defined"] is False
    assert names["user"].nick is None
    assert names["user"].model_extra == {"nickname": 3}

    resolvable = code.replace("Annotated[LaterType,", "Annotated[int,")
    with pytest.raises(TypeError, match=r"has a pydantic\.v1 Field in its annotation"):
        run_as_module(resolvable)


def day_month_year(value: dt.datetime) -> str:
    return value.strftime("%d/%m/%Y")


class SerializedFields(UserCreate):
    by_field: dt.datetime
    by_plain: typing.Annotated[dt.datetime, pydantic.PlainSerializer(day_month_year)]
    by_wrap: typing.Annotated[
        dt.datetime, pydantic.WrapSerializer(lambda value, _handler: day_month_year(value))
    ]
    json_only: dt.datetime

    @pydantic.field_serializer("by_field")
    def _by_field(self, value: dt.datetime) -> str:
        return day_month_year(value)

    @pydantic.field_serializer("json_only", when_used="json")
    def _json_only(self, value: dt.datetime) -> str:
        return day_month_year(value)


class SerializedModel(UserCreate):
    joined: dt.datetime

    @pydantic.model_serializer(mode="wrap")
    def _whole(self, handler: pydantic.SerializerFunctionWrapHandler) -> dict[str, Any]:
        data: dict[str, Any] = handler(self)
        data["joined"] = day_month_year(self.joined)
        return data


def test_the_m2_serializers_the_sdk_applies_to_what_it_sends(
    httpserver: HTTPServer, config: PermitConfig
) -> None:
    m2 = flat(doc_section(MIGRATION, "M2"))
    assert (
        "The SDK applies a subclass's serializers to the requests it sends, but not one with"
        ' `when_used="json"`: it dumps the model in pydantic\'s Python mode.' in m2
    )
    bodies: list[Any] = []

    def record(request: Request) -> Response:
        bodies.append(json.loads(request.get_data()))
        return Response(json.dumps(user_json("user-1")), content_type="application/json")

    httpserver.expect_request(f"{FACTS}/users", method="POST").respond_with_handler(record)
    day = dt.datetime(2024, 1, 2)  # noqa: DTZ001 - naive, so the ISO form is fixed
    blocking = SyncPermit(config)
    blocking.api.users.create(
        SerializedFields(key="user-1", by_field=day, by_plain=day, by_wrap=day, json_only=day)
    )
    blocking.api.users.create(SerializedModel(key="user-1", joined=day))

    assert bodies == [
        {
            "key": "user-1",
            "by_field": "02/01/2024",
            "by_plain": "02/01/2024",
            "by_wrap": "02/01/2024",
            "json_only": "2024-01-02T00:00:00",
        },
        {"key": "user-1", "joined": "02/01/2024"},
    ]


def test_the_guide_equality_and_isinstance_examples() -> None:
    section = re.search(
        r"^## Other changes in 4\.0\n(.*?)(?=^## )", read(MIGRATION), re.MULTILINE | re.DOTALL
    )
    assert section
    blocks = re.findall(r"```diff\n(.*?)```", section.group(1), re.DOTALL)
    (equal_before, equal_after), (encoder_before, encoder_after) = map(split_diff, blocks)
    names = {
        "RoleAssignmentCreate": models.RoleAssignmentCreate,
        "RoleAssignmentRemove": models.RoleAssignmentRemove,
    }

    with pytest.raises(AssertionError):
        run_snippet(equal_before, dict(names))
    run_snippet(equal_after, dict(names))

    assignment = models.RoleAssignmentCreate(role="editor", tenant="default", user="alice")
    old_default = run_snippet(encoder_before, {"pydantic": pydantic})["default"]
    with pytest.raises(TypeError, match="Object of type RoleAssignmentCreate is not JSON"):
        json.dumps(assignment, default=old_default)
    new_default = run_snippet(encoder_after, {"pydantic": pydantic})["default"]
    assert json.loads(json.dumps(assignment, default=new_default)) == {
        "role": "editor",
        "tenant": "default",
        "resource_instance": None,
        "user": "alice",
    }


def test_the_guide_m3_diff_catches_the_sdk_error(config: PermitConfig) -> None:
    before, after = diff_sides("M3")

    problems = run_snippet(after, {"permit": Permit(config)})["problems"]

    assert [problem["loc"][-1] for problem in problems] == ["email"]
    assert all("input" not in problem for problem in problems)
    with pytest.raises(pydantic.ValidationError):
        run_snippet(before, {"permit": Permit(config)})


def test_the_guide_m6_diff_sends_only_the_writable_fields(
    httpserver: HTTPServer, config: PermitConfig
) -> None:
    bodies: list[Any] = []

    def record(request: Request) -> Response:
        bodies.append(json.loads(request.get_data()))
        return Response(json.dumps(user_json("user-1")), content_type="application/json")

    httpserver.expect_request(f"{FACTS}/users", method="POST").respond_with_handler(record)
    existing_user = models.UserRead.model_validate(
        {**user_json("user-1"), "email": "user-1@example.com", "roles": []}
    )
    before, after = diff_sides("M6")

    run_snippet(after, {"permit": Permit(config), "existing_user": existing_user})
    with pytest.raises(pydantic.ValidationError, match="model_type"):
        run_snippet(before, {"permit": Permit(config), "existing_user": existing_user})

    # The fields UserCreate has, and none of UserRead's read-only ones (id, roles, ...).
    assert bodies == [
        {
            "key": "user-1",
            "email": "user-1@example.com",
            "first_name": None,
            "last_name": None,
            "attributes": {},
        }
    ]


def test_the_guide_m7_diff_compares_the_string() -> None:
    details = models.ErrorDetails.model_validate(
        {
            "id": "error-1",
            "title": "Not found",
            "error_code": next(iter(models.ErrorCode)),
            "support_link": "https://docs.permit.io",
        }
    )
    before, after = diff_sides("M7")

    run_snippet(after, {"details": details})
    with pytest.raises(AssertionError):
        run_snippet(before, {"details": details})


def test_the_guide_m8_diff_reads_the_root() -> None:
    configuration = models.EmailConfigurationRead.model_validate(
        {
            **dict.fromkeys(("id", "organization_id", "project_id", "environment_id"), UUID_TEXT),
            "email_provider_type": "smtp",
            "host": "smtp.example.com",
            "port": 587,
            "username": "mailer",
            "password": "example-password",
            "from_address": "noreply@example.com",
        }
    )
    before, after = diff_sides("M8")

    assert run_snippet(after, {"configuration": configuration})["provider"] == "smtp"
    with pytest.raises(AttributeError, match="__root__"):
        run_snippet(before, {"configuration": configuration})
