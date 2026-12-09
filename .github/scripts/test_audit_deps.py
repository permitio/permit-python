"""Tests that no trivy.yaml, .trivyignore or TRIVY_* variable changes audit-deps.sh's scan.

Trivy reads trivy.yaml and .trivyignore from the directory it runs in, which in CI is the
checkout, and a TRIVY_<FLAG> variable for each of its flags. Any of them can drop an
advisory from the report before the gate sees it. The main test plants one such setting
at a time, chosen so that a Trivy which read it would hide a fixable HIGH advisory, runs
audit-deps.sh from the planted directory, and runs the gate on its reports: the gate must
still fail on the HIGH. It first runs Trivy without audit-deps.sh's settings against the
same plant and checks that the advisory is hidden there, so it cannot pass because Trivy
stopped reading the setting it plants. The other tests check the settings each scan is
given, the check that Trivy read every pinned package, the docs tree, and the workflows'
Trivy steps.

Only the resolver is replaced: a stand-in `uv` writes a fixed tree for every `uv pip
compile`, or the one a test planted for the tree it compiles, and another one, as uv.lock's
docs group, for `uv export`. A compile with --no-deps writes the list of pins it was given, as
uv does. It fails `uv tool run`, which audit-deps.sh reports as a pip-audit that did not run.
Trivy and its vulnerability database are real, so these tests need trivy and jq on PATH, and
network access whenever Trivy's database is missing or out of date. The workflow tests read
the workflows with yq (mikefarah v4).

Run with:
uv run --only-dev pytest -c .github/scripts/pytest.ini .github/scripts/test_audit_deps.py
"""

from __future__ import annotations

import itertools
import json
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

SCRIPTS = Path(__file__).parent
AUDIT_DEPS = SCRIPTS / "audit-deps.sh"
FORMAT_AUDIT = SCRIPTS / "format_audit.py"
REPO_ROOT = Path(__file__).resolve().parents[2]

sys.path.insert(0, str(SCRIPTS))

import format_audit  # noqa: E402 - importable only once sys.path has SCRIPTS

TREE_PYTHONS = format_audit.TREE_PYTHONS
TREES = list(TREE_PYTHONS)
# The trees the release gate in python-sdk-publish.yml reads (test_format_audit.py).
RUNTIME_TREES = [tree for tree in TREES if tree.startswith("runtime-")]

# jinja2 2.10 has one HIGH advisory, fixed in 2.10.1, and some MEDIUM ones, which never gate.
# The other pins have no HIGH or CRITICAL advisory. pytest and zensical are there because
# audit-deps.sh refuses a dev tree without pytest and a docs tree without zensical.
CLEAN_PINS = [
    "iniconfig==2.1.0",
    "packaging==25.0",
    "pluggy==1.6.0",
    "pytest==9.0.3",
    "six==1.17.0",
    "zensical==0.1.4",
]
HIGH_ID = "CVE-2019-10906"
HIGH_PINS = [*CLEAN_PINS, "jinja2==2.10"]
BLOCKER = f"HIGH {HIGH_ID} jinja2 2.10 -> 2.10.1"

ALL_SEVERITIES = "UNKNOWN,LOW,MEDIUM,HIGH,CRITICAL"
IGNORE_POLICY = "package trivy\n\ndefault ignore := true\n"

STAND_IN_UV = """#!/usr/bin/env bash
# Stands in for uv, logging the arguments of each call to AUDIT_TEST_UV_LOG. `uv export` writes
# the tree in AUDIT_TEST_DOCS_TREE to its -o file, as uv.lock's docs group, or fails when
# AUDIT_TEST_EXPORT_FAILS is set. `uv pip compile` writes to its -o file, <tree>/requirements.txt,
# the list of pins it compiles with --no-deps, or else AUDIT_TEST_TREES/<tree>.txt when a test
# planted one, or else the tree in AUDIT_TEST_TREE. `uv tool run` (pip-audit) fails.
set -euo pipefail
case "$1" in
  tool) exit 1 ;;
  export | pip) ;;
  *) echo "unexpected uv call: $*" >&2; exit 2 ;;
esac
printf '%s\\n' "--- call" "$@" >> "${AUDIT_TEST_UV_LOG}"
arguments=("$@")
output=""
for index in "${!arguments[@]}"; do
  if [ "${arguments[index]}" = -o ]; then
    output="${arguments[index + 1]}"
  fi
done
planted="${AUDIT_TEST_TREES}/$(basename "$(dirname "${output}")").txt"
tree="${AUDIT_TEST_TREE}"
if [ "$1" = export ]; then
  if [ -n "${AUDIT_TEST_EXPORT_FAILS:-}" ]; then
    echo "error: The lockfile at uv.lock needs to be updated" >&2
    exit 2
  fi
  tree="${AUDIT_TEST_DOCS_TREE}"
elif [[ " $* " == *" --no-deps "* ]]; then
  tree="$3"
elif [ -f "${planted}" ]; then
  tree="${planted}"
fi
cat "${tree}" > "${output}"
"""

# Records each call's arguments, one per line, and the TRIVY_* variables it was given, then
# runs the real Trivy.
RECORDING_TRIVY = """#!/usr/bin/env bash
set -euo pipefail
{{
  echo "--- call"
  printf '%s\\n' "$@"
  echo "--- environment"
  env | sed -n 's/^\\(TRIVY_[A-Za-z0-9_]*\\)=.*/\\1/p'
}} >> "{log}"
exec "{trivy}" "$@"
"""


def tool(name: str) -> str:
    path = shutil.which(name)
    if path is None:
        pytest.fail(f"{name} is not on PATH; these tests run audit-deps.sh, which needs it")
    return path


@dataclass(frozen=True)
class Plant:
    """Files written to the directory audit-deps.sh runs in, and variables set for it."""

    files: dict[str, str] = field(default_factory=dict)
    env: dict[str, str] = field(default_factory=dict)


PLANTS = [
    pytest.param(
        Plant(files={"trivy.yaml": "severity:\n  - CRITICAL\n"}), id="trivy.yaml severity"
    ),
    pytest.param(
        Plant(files={"trivy.yaml": "vulnerability:\n  ignore-status:\n    - fixed\n"}),
        id="trivy.yaml ignore-status",
    ),
    pytest.param(
        Plant(files={"trivy.yaml": 'scan:\n  skip-files:\n    - "**/requirements.txt"\n'}),
        id="trivy.yaml skip-files",
    ),
    pytest.param(
        Plant(files={"trivy.yaml": "ignorefile: planted-ignore\n", "planted-ignore": HIGH_ID}),
        id="trivy.yaml ignorefile",
    ),
    pytest.param(
        Plant(files={"trivy.yaml": "ignore-policy: planted.rego\n", "planted.rego": IGNORE_POLICY}),
        id="trivy.yaml ignore-policy",
    ),
    pytest.param(Plant(files={".trivyignore": f"{HIGH_ID}\n"}), id=".trivyignore"),
    pytest.param(Plant(env={"TRIVY_SEVERITY": "CRITICAL"}), id="TRIVY_SEVERITY"),
    pytest.param(Plant(env={"TRIVY_IGNORE_STATUS": "fixed"}), id="TRIVY_IGNORE_STATUS"),
    pytest.param(
        Plant(
            files={"planted-ignore.yaml": f"vulnerabilities:\n  - id: {HIGH_ID}\n"},
            env={"TRIVY_IGNOREFILE": "planted-ignore.yaml"},
        ),
        id="TRIVY_IGNOREFILE",
    ),
    pytest.param(
        Plant(
            files={"elsewhere/trivy.yaml": "severity:\n  - CRITICAL\n"},
            env={"TRIVY_CONFIG": "elsewhere/trivy.yaml"},
        ),
        id="TRIVY_CONFIG",
    ),
    pytest.param(Plant(env={"TRIVY_SKIP_FILES": "**/requirements.txt"}), id="TRIVY_SKIP_FILES"),
    pytest.param(
        Plant(files={"planted.rego": IGNORE_POLICY}, env={"TRIVY_IGNORE_POLICY": "planted.rego"}),
        id="TRIVY_IGNORE_POLICY",
    ),
]


def write_tree(path: Path, pins: list[str]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(f"{pin}\n" for pin in pins), encoding="utf-8")
    return path


def environment(extra: dict[str, str]) -> dict[str, str]:
    """This process's environment without its own TRIVY_* variables, plus `extra`."""
    env = {key: value for key, value in os.environ.items() if not key.startswith("TRIVY_")}
    env.update(extra)
    return env


def plant_in(checkout: Path, plant: Plant) -> None:
    for name, text in plant.files.items():
        (checkout / name).parent.mkdir(parents=True, exist_ok=True)
        (checkout / name).write_text(text, encoding="utf-8")


def run_audit_deps(
    tmp_path: Path,
    pins: list[str],
    plant: Plant,
    *,
    bin_dir: Path | None = None,
    docs_pins: list[str] | None = None,
    tree_pins: dict[str, list[str]] | None = None,
) -> tuple[subprocess.CompletedProcess[str], Path]:
    """Run audit-deps.sh from a directory holding `plant`, every tree resolving to `pins`.

    uv.lock's docs group holds `docs_pins` instead, when given, and each tree `tree_pins`
    names resolves to the pins it gives. The stand-in uv logs the arguments of each call to
    <tmp_path>/uv-calls.log.
    """
    tool("trivy")
    tool("jq")
    checkout = tmp_path / "checkout"
    checkout.mkdir(exist_ok=True)
    plant_in(checkout, plant)
    stand_in = tmp_path / "stand-in"
    stand_in.mkdir(exist_ok=True)
    (stand_in / "uv").write_text(STAND_IN_UV, encoding="utf-8")
    (stand_in / "uv").chmod(0o755)
    tree = write_tree(tmp_path / "planted-tree.txt", pins)
    docs_tree = write_tree(
        tmp_path / "planted-docs-tree.txt", pins if docs_pins is None else docs_pins
    )
    planted = tmp_path / "planted-trees"
    planted.mkdir(exist_ok=True)
    for name, planted_pins in (tree_pins or {}).items():
        assert name in TREES, f"audit-deps.sh writes no tree named {name}"
        write_tree(planted / f"{name}.txt", planted_pins)
    out = tmp_path / "audit"
    path = os.pathsep.join(
        str(directory) for directory in (bin_dir, stand_in) if directory is not None
    )
    env = environment(
        {
            **plant.env,
            "AUDIT_TEST_TREE": str(tree),
            "AUDIT_TEST_DOCS_TREE": str(docs_tree),
            "AUDIT_TEST_TREES": str(planted),
            "AUDIT_TEST_UV_LOG": str(tmp_path / "uv-calls.log"),
            "PATH": f"{path}{os.pathsep}{os.environ['PATH']}",
        }
    )
    completed = subprocess.run(  # noqa: S603 - bash runs the audit script under test
        [tool("bash"), str(AUDIT_DEPS), str(out)],
        env=env,
        cwd=checkout,
        capture_output=True,
        text=True,
        check=False,
    )
    return completed, out


def run_gate(
    tmp_path: Path, out: Path, trees: list[str] = TREES
) -> subprocess.CompletedProcess[str]:
    """Run format_audit.py --gate on the Trivy reports of `trees`, with no accepted advisory."""
    exceptions = tmp_path / "no-exceptions.json"
    exceptions.write_text("[]", encoding="utf-8")
    reports = [f"{tree}={out / f'trivy-{tree}.json'}" for tree in trees]
    return subprocess.run(  # noqa: S603 - the interpreter runs the gate under test
        [sys.executable, str(FORMAT_AUDIT), *reports, "--exceptions", str(exceptions), "--gate"],
        capture_output=True,
        text=True,
        check=False,
    )


def unpinned_scan(tmp_path: Path, plant: Plant) -> dict[str, Any]:
    """Scan the HIGH tree with Trivy's defaults, from the planted directory and environment."""
    tree = write_tree(tmp_path / "unpinned" / "requirements.txt", HIGH_PINS)
    checkout = tmp_path / "checkout"
    checkout.mkdir(exist_ok=True)
    plant_in(checkout, plant)
    report = tmp_path / "unpinned.json"
    subprocess.run(  # noqa: S603 - trivy scans the planted tree
        [
            tool("trivy"),
            "fs",
            "--scanners",
            "vuln",
            "--format",
            "json",
            "--output",
            str(report),
            "--quiet",
            str(tree.parent),
        ],
        env=environment(plant.env),
        cwd=checkout,
        capture_output=True,
        text=True,
        check=True,
    )
    doc: dict[str, Any] = json.loads(report.read_text(encoding="utf-8"))
    return doc


def advisory_ids(report: dict[str, Any]) -> set[str]:
    return {
        vulnerability["VulnerabilityID"]
        for result in report.get("Results") or []
        for vulnerability in result.get("Vulnerabilities") or []
    }


def test_the_gate_passes_a_tree_with_no_high(tmp_path: Path) -> None:
    completed, out = run_audit_deps(tmp_path, CLEAN_PINS, Plant())
    assert completed.returncode == 0, completed.stdout + completed.stderr

    gate = run_gate(tmp_path, out)
    assert gate.returncode == 0, gate.stderr


@pytest.mark.parametrize("plant", PLANTS)
def test_a_planted_trivy_setting_does_not_hide_a_high(tmp_path: Path, plant: Plant) -> None:
    assert HIGH_ID not in advisory_ids(unpinned_scan(tmp_path, plant)), (
        "the plant no longer hides the advisory from Trivy, so this test proves nothing"
    )

    completed, out = run_audit_deps(tmp_path, HIGH_PINS, plant)
    assert completed.returncode == 0, completed.stdout + completed.stderr

    gate = run_gate(tmp_path, out)
    assert gate.returncode == 1, gate.stderr
    assert BLOCKER in gate.stderr.splitlines()

    warnings = [
        line
        for line in completed.stdout.splitlines()
        if line.startswith("::warning title=Trivy settings ignored::")
    ]
    if plant.env:
        assert len(warnings) == 1, completed.stdout
        assert all(name in warnings[0] for name in plant.env), warnings[0]
    else:
        assert warnings == []


def recorded_calls(log: Path) -> list[tuple[list[str], list[str]]]:
    """(arguments, TRIVY_* variable names) for each call the recording Trivy logged."""
    calls = []
    for chunk in log.read_text(encoding="utf-8").split("--- call\n")[1:]:
        arguments, _, variables = chunk.partition("--- environment\n")
        calls.append((arguments.splitlines(), variables.splitlines()))
    return calls


def test_every_trivy_scan_sets_what_the_gate_depends_on(tmp_path: Path) -> None:
    bin_dir = tmp_path / "recording"
    bin_dir.mkdir()
    log = tmp_path / "trivy-calls.log"
    trivy = RECORDING_TRIVY.format(log=log, trivy=tool("trivy"))
    (bin_dir / "trivy").write_text(trivy, encoding="utf-8")
    (bin_dir / "trivy").chmod(0o755)
    plant = Plant(env={"TRIVY_SEVERITY": "CRITICAL", "TRIVY_EXIT_CODE": "3"})

    completed, out = run_audit_deps(tmp_path, HIGH_PINS, plant, bin_dir=bin_dir)
    assert completed.returncode == 0, completed.stdout + completed.stderr

    calls = recorded_calls(log)
    assert [arguments[-1] for arguments, _ in calls] == [str(out / tree) for tree in TREES]
    for arguments, variables in calls:
        assert arguments[0] == "fs"
        pairs = set(itertools.pairwise(arguments))
        assert {
            ("--config", "/dev/null"),
            ("--ignorefile", "/dev/null"),
            ("--scanners", "vuln"),
            ("--pkg-types", "library"),
            ("--severity", ALL_SEVERITIES),
            ("--exit-code", "0"),
            ("--format", "json"),
        } <= pairs
        assert "--list-all-pkgs" in arguments
        assert variables == []


def test_audit_deps_fails_when_trivy_lists_fewer_packages_than_the_tree_pins(
    tmp_path: Path,
) -> None:
    # Trivy's pip analyzer reads `==` pins only, so it skips this one.
    completed, _ = run_audit_deps(tmp_path, [*HIGH_PINS, "wheel===0.45.1"], Plant())

    assert completed.returncode == 1
    assert (
        "::error title=Trivy scan incomplete::Trivy listed 7 packages in tree "
        "'runtime-ceiling', which pins 8."
    ) in completed.stdout


def uv_calls(log: Path, command: str) -> list[list[str]]:
    """The arguments of each `uv <command>` the stand-in uv logged."""
    calls = [chunk.splitlines() for chunk in log.read_text(encoding="utf-8").split("--- call\n")]
    return [arguments for arguments in calls[1:] if arguments[0] == command]


def uv_compiles(log: Path) -> dict[str, list[str]]:
    """The arguments of each `uv pip compile` the stand-in uv logged, by the tree it wrote."""
    compiles = {}
    for arguments in uv_calls(log, "pip"):
        output = Path(arguments[arguments.index("-o") + 1])
        compiles[output.parent.name] = arguments
    return compiles


def test_the_docs_tree_is_the_docs_group_as_uv_lock_pins_it(tmp_path: Path) -> None:
    # Versions a fresh resolution would not pick: only uv.lock holds them.
    locked = [*CLEAN_PINS, "markdown==3.11"]
    completed, out = run_audit_deps(tmp_path, CLEAN_PINS, Plant(), docs_pins=locked)
    assert completed.returncode == 0, completed.stdout + completed.stderr

    (export,) = uv_calls(tmp_path / "uv-calls.log", "export")
    assert ("--project", str(REPO_ROOT)) in set(itertools.pairwise(export))
    assert {"--locked", "--no-default-groups", "--no-emit-project", "--no-hashes"} <= set(export)
    assert ("--group", "docs") in set(itertools.pairwise(export))
    lock = export[export.index("-o") + 1]

    compiles = uv_compiles(tmp_path / "uv-calls.log")
    assert list(compiles) == TREES
    docs = compiles["docs-locked"]
    assert docs[:3] == ["pip", "compile", lock]
    assert "--no-deps" in docs
    assert ("--python-version", TREE_PYTHONS["docs-locked"]) in set(itertools.pairwise(docs))
    assert "--group" not in docs
    tree = (out / "docs-locked" / "requirements.txt").read_text(encoding="utf-8")
    assert tree.splitlines() == locked
    assert f"docs-locked (Python {TREE_PYTHONS['docs-locked']}): 7 packages" in completed.stdout


def test_audit_deps_stops_when_uv_lock_cannot_give_the_docs_tree(tmp_path: Path) -> None:
    plant = Plant(env={"AUDIT_TEST_EXPORT_FAILS": "1"})
    completed, out = run_audit_deps(tmp_path, CLEAN_PINS, plant)

    assert completed.returncode == 1
    assert (
        "::error title=Dependency resolution failed::uv export --locked could not read the docs "
        "group's versions from uv.lock. Run uv lock and commit uv.lock."
    ) in completed.stdout
    assert not (out / "docs-locked").exists()
    assert not list(out.glob("trivy-*.json")), "it scanned a tree"


def test_a_high_only_the_docs_tree_has_blocks_the_gate_but_not_the_release_gate(
    tmp_path: Path,
) -> None:
    completed, out = run_audit_deps(tmp_path, CLEAN_PINS, Plant(), docs_pins=HIGH_PINS)
    assert completed.returncode == 0, completed.stdout + completed.stderr

    gate = run_gate(tmp_path, out)
    assert gate.returncode == 1, gate.stderr
    assert BLOCKER in gate.stderr.splitlines()

    release_gate = run_gate(tmp_path, out, RUNTIME_TREES)
    assert release_gate.returncode == 0, release_gate.stderr


FLOOR_LINE = "  The lowest versions pyproject.toml allows include it. "


def resolution(arguments: list[str]) -> str | None:
    """The --resolution a `uv pip compile` was given, or None for the default, the highest."""
    return dict(itertools.pairwise(arguments)).get("--resolution")


def test_every_runtime_tree_resolves_the_runtime_ranges_alone(tmp_path: Path) -> None:
    completed, _ = run_audit_deps(tmp_path, CLEAN_PINS, Plant())
    assert completed.returncode == 0, completed.stdout + completed.stderr

    compiles = uv_compiles(tmp_path / "uv-calls.log")
    for tree in RUNTIME_TREES:
        # [project].dependencies alone: a dependency group could lift a version.
        assert compiles[tree][2] == str(REPO_ROOT / "pyproject.toml"), tree
        assert "--group" not in compiles[tree], tree
        constraints = dict(itertools.pairwise(compiles[tree])).get("--constraints")
        if constraints is None:
            assert "pydantic-v2" not in tree, tree
        else:
            assert Path(constraints).read_text(encoding="utf-8") == "pydantic>=2\n", tree

    lowest = {tree for tree, arguments in compiles.items() if resolution(arguments)}
    assert lowest == format_audit.FLOOR_TREES
    newest = {tree for tree in RUNTIME_TREES if resolution(compiles[tree]) is None}
    assert newest == format_audit.RUNTIME_CEILINGS
    assert {resolution(compiles[tree]) for tree in lowest} == {"lowest", "lowest-direct"}
    # Every package at its lowest release, under each pydantic major, on the oldest and the
    # newest Python: their pydantic floors differ, and with them what pydantic requires.
    covered = {
        (TREE_PYTHONS[tree], "--constraints" in compiles[tree])
        for tree in lowest
        if resolution(compiles[tree]) == "lowest"
    }
    pythons = {TREE_PYTHONS[tree] for tree in format_audit.RUNTIME_CEILINGS}
    assert covered == {(python, v2) for python in pythons for v2 in (False, True)}


def test_a_high_only_the_lowest_tree_has_fails_every_gate_and_names_the_floor(
    tmp_path: Path,
) -> None:
    # Every other tree resolves the transitive dependencies at their newest releases, which
    # are clean, while the ranges still allow an old, vulnerable one (PER-20598).
    lowest = {"runtime-lowest": HIGH_PINS}
    completed, out = run_audit_deps(tmp_path, CLEAN_PINS, Plant(), tree_pins=lowest)
    assert completed.returncode == 0, completed.stdout + completed.stderr

    gate = run_gate(tmp_path, out)
    assert gate.returncode == 1, gate.stderr
    lines = gate.stderr.splitlines()
    assert lines[lines.index(BLOCKER) + 1] == (
        f"{FLOOR_LINE}jinja2 is not a direct dependency: add jinja2>=2.10.1 to "
        "[project].dependencies in pyproject.toml."
    )

    assert run_gate(tmp_path, out, RUNTIME_TREES).returncode == 1


def test_a_direct_dependency_in_a_floor_tree_gets_its_floor_raised(tmp_path: Path) -> None:
    # aiohttp 3.14.3 has eleven HIGH advisories, all fixed in 3.14.4.
    floor = {"runtime-floor": [*CLEAN_PINS, "aiohttp==3.14.3"]}
    completed, out = run_audit_deps(tmp_path, CLEAN_PINS, Plant(), tree_pins=floor)
    assert completed.returncode == 0, completed.stdout + completed.stderr

    gate = run_gate(tmp_path, out)
    assert gate.returncode == 1, gate.stderr
    lines = gate.stderr.splitlines()
    blocker = lines.index("HIGH CVE-2026-111064 aiohttp 3.14.3 -> 3.14.4")
    assert lines[blocker + 1] == (
        f"{FLOOR_LINE}Raise aiohttp's floor in pyproject.toml to 3.14.4 or later."
    )


def test_a_high_the_ceiling_also_has_points_to_the_exception_list(tmp_path: Path) -> None:
    # The ceiling resolves the newest releases the ranges allow, so it still has the advisory
    # only when the fix does not install within them: no floor raised to it could resolve.
    trees = {"runtime-floor": HIGH_PINS, "runtime-ceiling-newest-python": HIGH_PINS}
    completed, out = run_audit_deps(tmp_path, CLEAN_PINS, Plant(), tree_pins=trees)
    assert completed.returncode == 0, completed.stdout + completed.stderr

    gate = run_gate(tmp_path, out)
    assert gate.returncode == 1, gate.stderr
    lines = gate.stderr.splitlines()
    assert lines[lines.index(BLOCKER) + 1] == (
        "  The newest versions the ranges allow on Python 3.14 include it too, so its fix does "
        "not install within them there. Lift the cap that holds it back or, if no fixed version "
        "installs on that Python, accept it in .github/scripts/audit_exceptions.json "
        '(CONTRIBUTING.md, "Dependencies").'
    )
    assert "floor" not in gate.stderr


def test_a_high_only_the_resolved_trees_have_names_no_floor(tmp_path: Path) -> None:
    clean_floors = dict.fromkeys(format_audit.FLOOR_TREES, CLEAN_PINS)
    completed, out = run_audit_deps(tmp_path, HIGH_PINS, Plant(), tree_pins=clean_floors)
    assert completed.returncode == 0, completed.stdout + completed.stderr

    gate = run_gate(tmp_path, out)
    assert gate.returncode == 1, gate.stderr
    assert BLOCKER in gate.stderr.splitlines()
    assert "floor" not in gate.stderr


@pytest.mark.parametrize(
    ("pins", "docs_pins", "error"),
    [
        (
            [pin for pin in CLEAN_PINS if not pin.startswith("pytest==")],
            CLEAN_PINS,
            "Tree 'dev-ceiling' does not contain pytest, so the 'dev' dependency group",
        ),
        (
            CLEAN_PINS,
            [pin for pin in CLEAN_PINS if not pin.startswith("zensical==")],
            "Tree 'docs-locked' does not contain zensical, so the 'docs' dependency group",
        ),
    ],
    ids=["dev", "docs"],
)
def test_audit_deps_refuses_a_group_tree_without_the_group(
    tmp_path: Path, pins: list[str], docs_pins: list[str], error: str
) -> None:
    completed, out = run_audit_deps(tmp_path, pins, Plant(), docs_pins=docs_pins)

    assert completed.returncode == 1
    assert f"::error title=Dependency resolution failed::{error}" in completed.stdout
    assert not list(out.glob("trivy-*.json")), "it scanned a tree"


@pytest.mark.parametrize(("workflow", "job"), [("test.yml", "docs"), ("docs-deploy.yml", "build")])
def test_the_docs_tree_is_resolved_on_the_python_the_site_is_built_on(
    workflow: str, job: str
) -> None:
    steps = read_yaml(REPO_ROOT / ".github" / "workflows" / workflow)["jobs"][job]["steps"]
    (install_uv,) = [step for step in steps if step.get("name") == "Install uv"]
    python = str(install_uv["with"]["python-version"])
    assert python.startswith(f"{TREE_PYTHONS['docs-locked']}."), python


def read_yaml(path: Path) -> dict[str, Any]:
    completed = subprocess.run(  # noqa: S603 - yq reads a workflow file
        [tool("yq"), "-o=json", ".", str(path)],
        capture_output=True,
        text=True,
        check=True,
    )
    doc: dict[str, Any] = json.loads(completed.stdout)
    return doc


def test_every_trivy_action_step_reads_no_trivy_yaml() -> None:
    """The action's own scan, run only to install Trivy, reads ./trivy.yaml unless told not to."""
    steps: list[tuple[str, dict[str, Any]]] = []
    for path in sorted((REPO_ROOT / ".github" / "workflows").glob("*.yml")):
        for job in read_yaml(path)["jobs"].values():
            steps.extend((path.name, step) for step in job.get("steps", []))
    for path in sorted((REPO_ROOT / ".github" / "actions").glob("*/action.yml")):
        steps.extend((path.parent.name, step) for step in read_yaml(path)["runs"]["steps"])
    trivy_steps = [
        (name, step)
        for name, step in steps
        if str(step.get("uses", "")).startswith("aquasecurity/trivy-action@")
    ]

    assert {name for name, _ in trivy_steps} >= {"dependency-audit", "python-sdk-publish.yml"}
    for name, step in trivy_steps:
        assert step["with"]["trivy-config"] == "/dev/null", f"{name}: {step['name']}"
