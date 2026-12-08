"""Tests that no trivy.yaml, .trivyignore or TRIVY_* variable changes audit-deps.sh's scan.

Trivy reads trivy.yaml and .trivyignore from the directory it runs in, which in CI is the
checkout, and a TRIVY_<FLAG> variable for each of its flags. Any of them can drop an
advisory from the report before the gate sees it. The main test plants one such setting
at a time, chosen so that a Trivy which read it would hide a fixable HIGH advisory, runs
audit-deps.sh from the planted directory, and runs the gate on its reports: the gate must
still fail on the HIGH. It first runs Trivy without audit-deps.sh's settings against the
same plant and checks that the advisory is hidden there, so it cannot pass because Trivy
stopped reading the setting it plants. The other tests check the settings each scan is
given, the check that Trivy read every pinned package, and the workflows' Trivy steps.

Only the resolver is replaced: a stand-in `uv` writes a fixed tree for every `uv pip
compile`, and fails `uv tool run`, which audit-deps.sh reports as a pip-audit that did not
run. Trivy and its vulnerability database are real, so these tests need trivy and jq on
PATH, and network access whenever Trivy's database is missing or out of date. The workflow
test reads the workflows with yq (mikefarah v4).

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

from format_audit import TREE_PYTHONS  # noqa: E402 - importable only once sys.path has SCRIPTS

TREES = list(TREE_PYTHONS)

# jinja2 2.10 has one HIGH advisory, fixed in 2.10.1, and some MEDIUM ones, which never gate.
# The other pins have no HIGH or CRITICAL advisory. pytest is there because audit-deps.sh
# refuses a dev tree without it.
CLEAN_PINS = [
    "iniconfig==2.1.0",
    "packaging==25.0",
    "pluggy==1.6.0",
    "pytest==9.0.3",
    "six==1.17.0",
]
HIGH_ID = "CVE-2019-10906"
HIGH_PINS = [*CLEAN_PINS, "jinja2==2.10"]
BLOCKER = f"HIGH {HIGH_ID} jinja2 2.10 -> 2.10.1"

ALL_SEVERITIES = "UNKNOWN,LOW,MEDIUM,HIGH,CRITICAL"
IGNORE_POLICY = "package trivy\n\ndefault ignore := true\n"

STAND_IN_UV = """#!/usr/bin/env bash
# Stands in for uv: `uv pip compile` writes the tree in AUDIT_TEST_TREE to its -o file, and
# `uv tool run` (pip-audit) fails.
set -euo pipefail
case "$1 $2" in
  "tool run") exit 1 ;;
  "pip compile") ;;
  *) echo "unexpected uv call: $*" >&2; exit 2 ;;
esac
output=""
while [ "$#" -gt 0 ]; do
  if [ "$1" = "-o" ]; then output="$2"; fi
  shift
done
cat "${AUDIT_TEST_TREE}" > "${output}"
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
    tmp_path: Path, pins: list[str], plant: Plant, bin_dir: Path | None = None
) -> tuple[subprocess.CompletedProcess[str], Path]:
    """Run audit-deps.sh from a directory holding `plant`, every tree resolving to `pins`."""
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
    out = tmp_path / "audit"
    path = os.pathsep.join(
        str(directory) for directory in (bin_dir, stand_in) if directory is not None
    )
    env = environment(
        {
            **plant.env,
            "AUDIT_TEST_TREE": str(tree),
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


def run_gate(tmp_path: Path, out: Path) -> subprocess.CompletedProcess[str]:
    """Run format_audit.py --gate on every tree's Trivy report, with no accepted advisory."""
    exceptions = tmp_path / "no-exceptions.json"
    exceptions.write_text("[]", encoding="utf-8")
    reports = [f"{tree}={out / f'trivy-{tree}.json'}" for tree in TREES]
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
        "::error title=Trivy scan incomplete::Trivy listed 6 packages in tree "
        "'runtime-ceiling', which pins 7."
    ) in completed.stdout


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
