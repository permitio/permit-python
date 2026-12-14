"""Contract tests for format_audit.py.

These lock the parts the workflow silently depends on: the marker is always the
first line, bad input still exits 0, untrusted advisory text cannot break out
of a fence or a workflow command, a pip-audit that did not check a tree is
always named rather than passing for a clean result, and the exception list
accepts exactly the findings it names and fails the gate when it is expired,
stale or unusable.

Run with:
uv run --only-dev pytest -c .github/scripts/pytest.ini .github/scripts/test_format_audit.py
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import tempfile
from datetime import date
from pathlib import Path
from typing import Any

import pytest

SCRIPT = Path(__file__).parent / "format_audit.py"
AUDIT_DEPS = Path(__file__).parent / "audit-deps.sh"
REPO_ROOT = Path(__file__).resolve().parents[2]

sys.path.insert(0, str(Path(__file__).parent))

import format_audit  # noqa: E402 - importable only once sys.path has its directory
from format_audit import (  # noqa: E402 - importable only once sys.path has its directory
    EXCEPTIONS_FILE,
    MARKER,
    TREE_PYTHONS,
    AuditException,
    Finding,
    apply_exceptions,
    exception_problems,
    load_exceptions,
    merge,
    parse_pip_audit,
    parse_trivy,
    render,
    render_annotations,
    render_json,
    trivy_scanned_nothing,
)


def run(*args: str, exceptions: str | None = "[]") -> subprocess.CompletedProcess[str]:
    """Run the script with the exception list given as JSON text; None reads the committed one.

    Every other test gets an empty list, so none depends on the committed entries or on
    today's date.
    """
    with tempfile.TemporaryDirectory() as tmp:
        options: list[str] = []
        if exceptions is not None:
            path = Path(tmp) / "audit_exceptions.json"
            path.write_text(exceptions)
            options = ["--exceptions", str(path)]
        return subprocess.run(  # noqa: S603 - runs the script under test with this interpreter
            [sys.executable, str(SCRIPT), *args, *options],
            capture_output=True,
            text=True,
            check=False,
        )


def summary(
    findings: list[Finding],
    errors: list[str] | None = None,
    *,
    pip_audit_gaps: list[tuple[str, str]] | None = None,
) -> dict[str, Any]:
    """The JSON summary of these findings, read back."""
    rendered = render_json(
        findings,
        errors or [],
        pip_audit_gaps=pip_audit_gaps or [],
        accepted=[],
        exception_problems=[],
    )
    parsed: dict[str, Any] = json.loads(rendered)
    return parsed


def trivy_report(*vulns: dict[str, Any]) -> dict[str, Any]:
    return {
        "SchemaVersion": 2,
        "Results": [{"Target": "requirements.txt", "Type": "pip", "Vulnerabilities": list(vulns)}],
    }


def clean_report() -> dict[str, Any]:
    """What Trivy really writes for a scanned file with no advisories.

    Verified against actual output: a clean scan still carries a Target and a
    populated Packages list. `Results: null` means Trivy recognised nothing to
    scan, which is a different thing entirely -- see test_gate_fails_closed_
    when_trivy_scanned_nothing.
    """
    return {
        "SchemaVersion": 2,
        "Results": [
            {
                "Target": "requirements.txt",
                "Class": "lang-pkgs",
                "Type": "pip",
                "Packages": [{"Name": "aiohttp", "Version": "3.14.3"}],
            }
        ],
    }


def vuln(**kwargs: Any) -> dict[str, Any]:
    base = {
        "VulnerabilityID": "CVE-2026-69244",
        "PkgName": "aiohttp",
        "InstalledVersion": "3.12.14",
        "FixedVersion": "3.14.3",
        "Severity": "HIGH",
        "Title": "Out-of-bounds read in the HTTP response parser",
        "PrimaryURL": "https://avd.aquasec.com/nvd/cve-2026-69244",
    }
    base.update(kwargs)
    return base


# --- CLI contract -----------------------------------------------------------


def test_missing_argument_exits_2() -> None:
    result = run()
    assert result.returncode == 2


def test_garbage_input_still_exits_0_with_marker(tmp_path: Path) -> None:
    bad = tmp_path / "trivy.json"
    bad.write_bytes(b"\x00\x01not json at all{{{")
    result = run(str(bad))
    assert result.returncode == 0, "a non-zero exit would drop the PR comment entirely"
    assert result.stdout.split("\n")[0] == MARKER
    assert "could not be parsed" in result.stdout or "not valid JSON" in result.stdout
    assert "No known vulnerabilities found" not in result.stdout


def test_empty_file_exits_0_and_does_not_claim_clean(tmp_path: Path) -> None:
    empty = tmp_path / "trivy.json"
    empty.write_text("")
    result = run(str(empty))
    assert result.returncode == 0
    assert result.stdout.split("\n")[0] == MARKER
    assert "No known vulnerabilities found" not in result.stdout


def test_missing_file_exits_0(tmp_path: Path) -> None:
    result = run(str(tmp_path / "nope.json"))
    assert result.returncode == 0
    assert result.stdout.split("\n")[0] == MARKER


def test_clean_report_reports_clean(tmp_path: Path) -> None:
    report = tmp_path / "trivy.json"
    report.write_text(json.dumps(clean_report()))
    result = run(str(report))
    assert result.returncode == 0
    assert result.stdout.split("\n")[0] == MARKER
    assert "No known vulnerabilities found" in result.stdout


def test_vulnerable_report_lists_the_finding(tmp_path: Path) -> None:
    report = tmp_path / "trivy.json"
    report.write_text(json.dumps(trivy_report(vuln())))
    result = run(str(report))
    assert result.returncode == 0
    assert result.stdout.split("\n")[0] == MARKER
    assert "CVE-2026-69244" in result.stdout
    assert "aiohttp" in result.stdout
    assert "3.14.3" in result.stdout
    assert "No known vulnerabilities found" not in result.stdout


# --- marker is present in every state ---------------------------------------


@pytest.mark.parametrize(
    ("findings", "errors"),
    [
        ([], []),
        ([], ["trivy: boom"]),
        ([Finding("CVE-1", "pkg", "1.0", "HIGH", "2.0", "t", "", "trivy")], []),
        ([Finding("CVE-1", "pkg", "1.0", "LOW", "2.0", "t", "", "trivy")], ["trivy: boom"]),
    ],
)
def test_marker_is_first_line_in_every_state(findings: list[Finding], errors: list[str]) -> None:
    out = render(findings, errors, "", blocking=True)
    assert out.split("\n")[0] == MARKER


# --- parsing ----------------------------------------------------------------


def test_labelled_trivy_reports_are_tagged_with_their_tree(tmp_path: Path) -> None:
    ceiling = tmp_path / "ceiling.json"
    floor = tmp_path / "floor.json"
    ceiling.write_text(json.dumps(clean_report()))
    floor.write_text(json.dumps(trivy_report(vuln())))
    result = run(f"ceiling={ceiling}", f"floor={floor}")
    assert result.returncode == 0
    assert result.stdout.split("\n")[0] == MARKER
    assert "trivy:floor" in result.stdout
    assert "CVE-2026-69244" in result.stdout


def test_one_bad_tree_does_not_lose_the_other(tmp_path: Path) -> None:
    good = tmp_path / "good.json"
    bad = tmp_path / "bad.json"
    good.write_text(json.dumps(trivy_report(vuln())))
    bad.write_text("{{{ truncated")
    result = run(f"ceiling={good}", f"floor={bad}")
    assert result.returncode == 0
    assert "CVE-2026-69244" in result.stdout, "a broken second report must not hide real findings"
    assert "could not be parsed" in result.stdout or "not valid JSON" in result.stdout


def test_parse_trivy_tolerates_missing_and_malformed_nodes() -> None:
    assert parse_trivy(None) == []
    assert parse_trivy({"Results": None}) == []
    assert parse_trivy({"Results": [{"Vulnerabilities": None}]}) == []
    assert parse_trivy({"Results": ["not a dict"]}) == []
    assert parse_trivy({"Results": [{"Vulnerabilities": ["not a dict"]}]}) == []


def test_parse_trivy_defaults_missing_fix_version() -> None:
    findings = parse_trivy(trivy_report(vuln(FixedVersion="")))
    assert findings[0].fixed == "none available"


def test_pip_audit_is_passed_by_flag_not_position(tmp_path: Path) -> None:
    trivy = tmp_path / "trivy.json"
    pa = tmp_path / "pa.json"
    trivy.write_text(json.dumps(clean_report()))
    pa.write_text(
        json.dumps({"dependencies": [{"name": "x", "version": "1", "vulns": [{"id": "PYSEC-1"}]}]})
    )
    result = run(str(trivy), "--pip-audit", str(pa))
    assert result.returncode == 0
    assert "PYSEC-1" in result.stdout


def test_parse_pip_audit_marks_severity_unknown() -> None:
    doc = {
        "dependencies": [
            {
                "name": "aiohttp",
                "version": "3.12.14",
                "vulns": [
                    {
                        "id": "PYSEC-2026-1",
                        "fix_versions": ["3.14.3"],
                        "aliases": ["CVE-2026-69244"],
                    }
                ],
            }
        ]
    }
    findings = parse_pip_audit(doc)
    assert len(findings) == 1
    assert findings[0].severity == "UNKNOWN"
    assert "CVE-2026-69244" in findings[0].id
    assert findings[0].blocking is False, "pip-audit has no severity, so it must never gate"


def test_same_pip_audit_advisory_from_two_trees_merges_whatever_the_alias_order() -> None:
    # pip-audit keeps aliases in a set, so each run lists them in its own
    # order. The finding id must not depend on that order, or the same
    # advisory shows up once per tree.
    def report(aliases: list[str]) -> dict[str, Any]:
        vuln = {"id": "PYSEC-1", "aliases": aliases}
        return pip_audit_report({"name": "aiohttp", "version": "3.12.14", "vulns": [vuln]})

    ceiling = parse_pip_audit(report(["GHSA-x", "CVE-1"]), source="pip-audit:runtime-ceiling")
    floor = parse_pip_audit(report(["CVE-1", "GHSA-x"]), source="pip-audit:runtime-floor")
    merged = merge([ceiling, floor])
    assert len(merged) == 1
    assert merged[0].id == "PYSEC-1 (CVE-1, GHSA-x)"
    assert merged[0].sources == {"pip-audit:runtime-ceiling", "pip-audit:runtime-floor"}


def test_parse_pip_audit_tolerates_garbage() -> None:
    assert parse_pip_audit({}) == []
    assert parse_pip_audit({"dependencies": "nope"}) == []
    assert parse_pip_audit({"dependencies": [{"vulns": None}]}) == []


# --- merging ----------------------------------------------------------------


def test_merge_dedupes_across_scanners_and_keeps_worst_severity() -> None:
    a = Finding("CVE-1", "aiohttp", "3.12.14", "UNKNOWN", "none available", "t", "", "pip-audit")
    b = Finding("CVE-1", "aiohttp", "3.12.14", "HIGH", "3.14.3", "t", "", "trivy")
    merged = merge([[a], [b]])
    assert len(merged) == 1
    assert merged[0].severity == "HIGH"
    assert merged[0].fixed == "3.14.3"
    assert merged[0].sources == {"pip-audit", "trivy"}


def test_merge_sorts_critical_first() -> None:
    findings = merge(
        [
            [
                Finding("CVE-LOW", "p", "1", "LOW", "2", "t", "", "trivy"),
                Finding("CVE-CRIT", "p", "1", "CRITICAL", "2", "t", "", "trivy"),
                Finding("CVE-HIGH", "p", "1", "HIGH", "2", "t", "", "trivy"),
            ]
        ]
    )
    assert [f.severity for f in findings] == ["CRITICAL", "HIGH", "LOW"]


# --- injection defences -----------------------------------------------------


def test_pipe_in_package_name_cannot_break_the_table() -> None:
    findings = [Finding("CVE-1", "evil|pkg", "1.0", "HIGH", "2.0", "title", "", "trivy")]
    out = render(findings, [], "", blocking=True)
    assert "evil\\|pkg" in out


def test_backticks_in_advisory_text_cannot_escape_the_fence() -> None:
    nasty = "benign ``` <script>alert(1)</script> text"
    findings = [Finding("CVE-1", "pkg", "1.0", "HIGH", "2.0", nasty, "", "trivy")]
    out = render(findings, [], "", blocking=True)
    assert "~~~~~~" in out
    # The tilde fence survives a literal ``` inside the advisory body.
    body = out.split("~~~~~~")[1]
    assert "```" in body


def test_non_http_url_is_not_rendered_as_a_link() -> None:
    findings = [Finding("CVE-1", "pkg", "1.0", "HIGH", "2.0", "t", "javascript:alert(1)", "trivy")]
    out = render(findings, [], "", blocking=True)
    assert "javascript:" not in out


def test_annotations_escape_newlines_so_they_cannot_forge_commands() -> None:
    # GitHub only interprets a ::command:: at the START of a line, so the
    # property that matters is that one finding renders as exactly one line
    # with no raw terminators -- not that the literal text "::error" is absent
    # from the escaped body, which it legitimately can be.
    nasty = "line one\n::error::forged command\rmore"
    findings = [Finding("CVE-1", "pkg", "1.0", "CRITICAL", "2.0", nasty, "", "trivy")]
    out = render_annotations(findings)
    assert "\n" not in out, "a raw terminator would let advisory text forge a command"
    assert "\r" not in out, "a raw terminator would let advisory text forge a command"
    assert len([line for line in out.split("\n") if line.startswith("::error")]) == 1
    assert "%0A" in out
    assert "%0D" in out


def test_annotation_percent_escaped_before_newline_markers() -> None:
    # If % were escaped after \n, the %0A introduced here would itself become
    # %250A and stop suppressing the newline.
    findings = [Finding("CVE-1", "pkg", "1.0", "CRITICAL", "2.0", "100%\nnext", "", "trivy")]
    out = render_annotations(findings)
    assert "100%25%0Anext" in out


def test_annotations_only_cover_blocking_severities() -> None:
    findings = [
        Finding("CVE-LOW", "p", "1", "LOW", "2", "t", "", "trivy"),
        Finding("CVE-MED", "p", "1", "MEDIUM", "2", "t", "", "trivy"),
        Finding("CVE-HIGH", "p", "1", "HIGH", "2", "t", "", "trivy"),
    ]
    out = render_annotations(findings)
    assert "CVE-HIGH" in out
    assert "CVE-LOW" not in out
    assert "CVE-MED" not in out


def test_non_blocking_findings_do_not_claim_to_block() -> None:
    findings = [Finding("CVE-1", "p", "1", "MEDIUM", "2", "t", "", "trivy")]
    out = render(findings, [], "", blocking=True)
    assert "does not block" in out


# --- gate semantics ---------------------------------------------------------


def test_unfixable_high_is_reported_but_does_not_block() -> None:
    finding = Finding("CVE-1", "pkg", "1.0", "CRITICAL", "none available", "t", "", "trivy")
    assert finding.blocking is False, "an unpatched upstream CVE must not wedge every release"
    out = render([finding], [], "", blocking=True)
    assert "CVE-1" in out, "but it must still be visible in the report"


def test_fixable_high_blocks() -> None:
    assert Finding("CVE-1", "pkg", "1.0", "HIGH", "2.0", "t", "", "trivy").blocking is True


def test_fix_instructions_cover_a_fix_uv_lock_still_filters_out() -> None:
    # The gate resolves with --exclude-newer false, so it blocks on the day a fix
    # is released, while `uv lock` keeps that release out for 7 days. The report
    # must say how to lock it anyway, or the block cannot be cleared.
    out = render(
        [Finding("CVE-1", "pkg", "1.0", "HIGH", "2.0", "t", "", "trivy")], [], "", blocking=True
    )
    assert "exclude-newer-package = { <package> = false }" in out


# --- advisories in the lowest versions the ranges allow (PER-20598) -----------


def floor_finding(
    source: str = "trivy:runtime-lowest",
    *,
    package: str = "multidict",
    installed: str = "6.7.0",
    fixed: str = "7.2.1",
) -> Finding:
    return Finding("CVE-1", package, installed, "HIGH", fixed, "t", "", source)


FLOOR_FIX = "Raise multidict's floor in pyproject.toml to 7.2.1 or later."


def unescape(text: str, *, prop: bool = False) -> str:
    """Undo a workflow command's escaping as the Actions runner does (ActionCommand.cs)."""
    text = text.replace("%0D", "\r").replace("%0A", "\n")
    if prop:
        text = text.replace("%3A", ":").replace("%2C", ",")
    return text.replace("%25", "%")


def read_command(line: str) -> tuple[str, dict[str, str], str]:
    """Read a workflow command line as the Actions runner does: (name, properties, message).

    The command ends at the first `::` after its name, its properties are split on `,`, and a
    property without `=` and a value is dropped.
    """
    head, _, message = line.removeprefix("::").partition("::")
    name, _, listed = head.partition(" ")
    properties = {}
    for pair in filter(None, listed.split(",")):
        key, _, value = pair.partition("=")
        if key and value:
            properties[key] = unescape(value, prop=True)
    return name, properties, unescape(message)


def test_a_direct_dependency_in_a_floor_tree_gets_its_floor_raised() -> None:
    assert floor_finding().floor_fix == FLOOR_FIX


@pytest.mark.parametrize("source", ["trivy:runtime-ceiling", "trivy"])
def test_a_finding_outside_the_floor_trees_names_no_floor(source: str) -> None:
    assert floor_finding(source).floor_fix is None


def test_a_floor_finding_the_ceiling_on_another_python_has_names_no_floor() -> None:
    # A floor applies on every Python, and on this one the fix does not install.
    ceiling = floor_finding("trivy:runtime-ceiling-newest-python", installed="7.0.0")

    (merged,) = merge([[ceiling], [floor_finding("trivy:runtime-floor")]])

    assert merged.floor_fix is None


def test_pydantic_gets_the_floor_of_its_line_for_each_python_with_the_advisory() -> None:
    v2 = {"package": "pydantic", "installed": "2.4.2", "fixed": "2.13.1"}
    oldest = floor_finding("trivy:runtime-lowest", **v2)
    newest = floor_finding("trivy:runtime-lowest-newest-python", **v2)

    assert oldest.floor_fix == (
        "Raise pydantic's floor in pyproject.toml, on its line for Python 3.11, to 2.13.1 or later."
    )
    (merged,) = merge([[newest], [oldest]])
    assert merged.floor_fix == (
        "Raise pydantic's floor in pyproject.toml, on its line for Python 3.11 and 3.14, to "
        "2.13.1 or later."
    )


def test_the_floor_is_the_lowest_fixed_version_above_the_installed_one() -> None:
    # Trivy lists one fixed version per release line, in no particular order.
    finding = floor_finding(package="pydantic", installed="1.10.12", fixed="2.4.0, 1.10.13")

    assert finding.target == "1.10.13"
    assert finding.floor_fix is not None
    assert finding.floor_fix.endswith(" to 1.10.13 or later.")


def test_a_requirement_that_names_no_package_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pyproject = tmp_path / "pyproject.toml"
    pyproject.write_text('[project]\ndependencies = [">=1"]\n')
    monkeypatch.setattr(format_audit, "PYPROJECT", pyproject)
    format_audit._requirement_lines.cache_clear()  # noqa: SLF001 - drop the real pyproject.toml

    try:
        with pytest.raises(ValueError, match=r"'>=1' in \[project\]\.dependencies names no"):
            assert floor_finding().direct
    finally:
        format_audit._requirement_lines.cache_clear()  # noqa: SLF001 - read the real one again


def test_the_annotation_title_reaches_github_whole() -> None:
    (line,) = render_annotations([floor_finding()]).splitlines()

    name, properties, _ = read_command(line)

    assert name == "error"
    assert properties == {"title": "HIGH: CVE-1 in multidict, at a version pyproject.toml allows"}


def test_the_annotation_puts_the_versions_and_the_floor_before_the_advisory_text() -> None:
    package = "a-transitive-package-with-a-forty-four-chars"
    finding = floor_finding(package=package)
    finding.title = "x" * 300

    (line,) = render_annotations([finding]).splitlines()

    _, _, message = read_command(line)
    assert message.startswith(
        f"{package} 6.7.0 -- fixed in 7.2.1. {package} is not a direct dependency: add "
    )
    assert len(message) == 200
    assert message.endswith("…")


def test_the_report_and_the_summary_list_the_floors_to_raise() -> None:
    findings = [
        floor_finding(),
        floor_finding(package="attrs", installed="17.3.0", fixed="22.2.0"),
        Finding("CVE-2", "jinja2", "2.10", "HIGH", "2.10.1", "t", "", "trivy:dev-ceiling"),
    ]

    report = render(findings, [], "", blocking=True)
    packages = summary(findings)["packages"]

    assert "**Floors to raise.**" in report
    floors = [line for line in report.splitlines() if line.startswith("- `")]
    attrs = (
        "- `attrs` (CVE-1): attrs is not a direct dependency: add attrs>=22.2.0 to "
        "[project].dependencies in pyproject.toml."
    )
    assert floors == [f"- `multidict` (CVE-1): {FLOOR_FIX}", attrs]
    assert "the `# via` lines of the tree in the audit artifact name it" in report
    one_high = {"advisories": 1, "severe": 1, "worst": "HIGH", "unfixed": 0}
    assert packages == [
        {
            "package": "attrs",
            "installed": ["17.3.0"],
            **one_high,
            "fix": {"action": "add-requirement", "version": "22.2.0"},
        },
        {
            "package": "jinja2",
            "installed": ["2.10"],
            **one_high,
            "fix": {"action": "upgrade", "version": "2.10.1"},
        },
        {
            "package": "multidict",
            "installed": ["6.7.0"],
            **one_high,
            "fix": {"action": "raise-floor", "version": "7.2.1"},
        },
    ]


def test_a_report_without_floor_findings_lists_no_floors() -> None:
    finding = Finding("CVE-2", "jinja2", "2.10", "HIGH", "2.10.1", "t", "", "trivy:runtime-ceiling")
    unfixable = floor_finding()
    unfixable.fixed = "none available"

    assert "Floors to raise" not in render([finding, unfixable], [], "", blocking=True)


def test_the_summary_names_the_highest_fixed_version_by_number() -> None:
    findings = [
        Finding("CVE-1", "aiohttp", "3.9.0", "HIGH", "3.9.4", "t", "", "trivy"),
        Finding("CVE-2", "aiohttp", "3.9.0", "HIGH", "3.10.11", "t", "", "trivy"),
    ]

    (package,) = summary(findings)["packages"]
    assert package["fix"] == {"action": "upgrade", "version": "3.10.11"}


def test_the_summary_lists_each_installed_version_and_counts_the_advisories_with_no_fix() -> None:
    findings = [
        Finding("CVE-1", "aiohttp", "3.10.0", "MEDIUM", "3.10.2", "t", "", "trivy:runtime-ceiling"),
        Finding(
            "CVE-2", "aiohttp", "3.9.0", "LOW", "none available", "t", "", "trivy:runtime-floor"
        ),
        Finding(
            "CVE-3", "aiohttp", "3.9.0", "UNKNOWN", "3.9.4", "t", "", "pip-audit:runtime-floor"
        ),
    ]

    (package,) = summary(findings)["packages"]
    assert package == {
        "package": "aiohttp",
        "installed": ["3.9.0", "3.10.0"],
        "advisories": 3,
        "severe": 0,
        "worst": "MEDIUM",
        "unfixed": 1,
        "fix": {"action": "upgrade", "version": "3.10.2"},
    }
    assert summary(findings)["findings"][1] == {
        "id": "CVE-2",
        "package": "aiohttp",
        "installed": "3.9.0",
        "severity": "LOW",
        "fixed": None,
        "blocking": False,
    }


def test_gate_exits_1_on_fixable_high(tmp_path: Path) -> None:
    report = tmp_path / "trivy.json"
    report.write_text(json.dumps(trivy_report(vuln())))
    result = run(str(report), "--gate")
    assert result.returncode == 1
    assert result.stdout == "", "--gate must print nothing to stdout"
    assert "CVE-2026-69244" in result.stderr


def test_gate_exits_0_on_clean(tmp_path: Path) -> None:
    report = tmp_path / "trivy.json"
    report.write_text(json.dumps(clean_report()))
    result = run(str(report), "--gate")
    assert result.returncode == 0


def test_gate_exits_0_on_unfixable_only(tmp_path: Path) -> None:
    report = tmp_path / "trivy.json"
    report.write_text(json.dumps(trivy_report(vuln(FixedVersion=""))))
    result = run(str(report), "--gate")
    assert result.returncode == 0


def test_gate_fails_closed_on_unparsable_report(tmp_path: Path) -> None:
    bad = tmp_path / "trivy.json"
    bad.write_text("{{{ not json")
    result = run(str(bad), "--gate")
    assert result.returncode == 1, "a scan that did not run must never be reported as a pass"


def test_missing_pip_audit_does_not_fail_the_gate(tmp_path: Path) -> None:
    # A pip-audit run that did not finish leaves no report, so "absent" is an
    # expected state. pip-audit is advisory-only and must never gate --
    # otherwise a pip-audit outage blocks every PR and release.
    clean = tmp_path / "trivy.json"
    clean.write_text(json.dumps(clean_report()))
    result = run(str(clean), "--pip-audit", str(tmp_path / "absent.json"), "--gate")
    assert result.returncode == 0


def test_missing_pip_audit_is_named_in_the_report_not_a_parse_failure(tmp_path: Path) -> None:
    clean = tmp_path / "trivy.json"
    clean.write_text(json.dumps(clean_report()))
    result = run(str(clean), "--pip-audit", f"runtime-floor={tmp_path / 'absent.json'}")
    assert result.returncode == 0
    assert "pip-audit did not check everything" in result.stdout
    assert "pip-audit:runtime-floor: no report at" in result.stdout
    assert "does not affect the gate" in result.stdout
    assert "could not be parsed" not in result.stdout
    assert "No known vulnerabilities found" in result.stdout, (
        "a missing advisory scanner must not suppress the clean verdict from the gating one"
    )


# --- pip-audit, one report per tree -----------------------------------------


def pip_audit_report(*deps: dict[str, Any]) -> dict[str, Any]:
    return {"dependencies": list(deps), "fixes": []}


def test_pip_audit_is_repeatable_and_tags_findings_with_their_tree(tmp_path: Path) -> None:
    trivy = tmp_path / "trivy.json"
    ceiling = tmp_path / "pa-ceiling.json"
    floor = tmp_path / "pa-floor.json"
    trivy.write_text(json.dumps(clean_report()))
    ceiling.write_text(
        json.dumps(
            pip_audit_report(
                {"name": "werkzeug", "version": "3.1.6", "vulns": [{"id": "PYSEC-2026-2"}]}
            )
        )
    )
    floor.write_text(
        json.dumps(
            pip_audit_report(
                {"name": "aiohttp", "version": "3.12.14", "vulns": [{"id": "PYSEC-2026-1"}]}
            )
        )
    )
    result = run(
        str(trivy),
        "--pip-audit",
        f"runtime-ceiling={ceiling}",
        "--pip-audit",
        f"runtime-floor={floor}",
    )
    assert result.returncode == 0
    assert (
        "**UNKNOWN -- PYSEC-2026-2** (`werkzeug` 3.1.6)\n\nFound by: pip-audit:runtime-ceiling"
        in result.stdout
    )
    assert (
        "**UNKNOWN -- PYSEC-2026-1** (`aiohttp` 3.12.14)\n\nFound by: pip-audit:runtime-floor"
        in result.stdout
    )
    assert "pip-audit did not check everything" not in result.stdout


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        ("", "is empty"),
        ("{{{ truncated", "not valid JSON"),
        (json.dumps({}), "lists no audited packages"),
        (json.dumps(pip_audit_report()), "lists no audited packages"),
    ],
)
def test_incomplete_pip_audit_report_is_named(tmp_path: Path, content: str, expected: str) -> None:
    trivy = tmp_path / "trivy.json"
    report = tmp_path / "pa.json"
    trivy.write_text(json.dumps(clean_report()))
    report.write_text(content)
    result = run(str(trivy), "--pip-audit", f"dev-ceiling={report}")
    assert result.returncode == 0
    assert result.stdout.split("\n")[0] == MARKER
    assert "pip-audit did not check everything" in result.stdout
    assert "pip-audit:dev-ceiling" in result.stdout
    assert expected in result.stdout


def test_package_pip_audit_skipped_is_named(tmp_path: Path) -> None:
    trivy = tmp_path / "trivy.json"
    report = tmp_path / "pa.json"
    trivy.write_text(json.dumps(clean_report()))
    report.write_text(
        json.dumps(
            pip_audit_report(
                {"name": "aiohttp", "version": "3.14.3", "vulns": []},
                {
                    "name": "private-pkg",
                    "skip_reason": "Dependency not found on PyPI and could not be audited",
                },
            )
        )
    )
    result = run(str(trivy), "--pip-audit", f"runtime-ceiling={report}")
    assert result.returncode == 0
    assert "pip-audit did not check everything" in result.stdout
    assert (
        "pip-audit:runtime-ceiling: skipped private-pkg: Dependency not found on PyPI"
        in result.stdout
    )


@pytest.mark.parametrize("content", ["", "{{{ truncated", json.dumps({})])
def test_incomplete_pip_audit_never_fails_the_gate(tmp_path: Path, content: str) -> None:
    trivy = tmp_path / "trivy.json"
    report = tmp_path / "pa.json"
    trivy.write_text(json.dumps(clean_report()))
    report.write_text(content)
    result = run(str(trivy), "--pip-audit", f"runtime-ceiling={report}", "--gate")
    assert result.returncode == 0
    assert "pip-audit:runtime-ceiling" in result.stderr


@pytest.mark.parametrize(
    ("findings", "errors"),
    [
        ([], []),
        ([Finding("CVE-1", "aiohttp", "1.0", "HIGH", "2.0", "t", "", "trivy")], []),
        ([], ["trivy: boom"]),
    ],
)
def test_the_summary_names_the_trees_pip_audit_did_not_check(
    findings: list[Finding], errors: list[str]
) -> None:
    gaps = [
        ("pip-audit:runtime-floor", "pip-audit:runtime-floor: no report at /tmp/x.json"),
        ("pip-audit:dev-ceiling", "pip-audit:dev-ceiling: skipped a: b"),
        ("pip-audit:dev-ceiling", "pip-audit:dev-ceiling: skipped c: d"),
    ]
    out = summary(findings, errors, pip_audit_gaps=gaps)
    assert out["pip_audit_incomplete"] == ["dev-ceiling", "runtime-floor"]
    assert out["errors"] == errors


def test_the_summary_names_no_tree_when_pip_audit_checked_everything() -> None:
    assert summary([])["pip_audit_incomplete"] == []


def test_the_json_summary_from_cli_names_a_missing_pip_audit_report(tmp_path: Path) -> None:
    trivy = tmp_path / "trivy.json"
    trivy.write_text(json.dumps(clean_report()))
    result = run(str(trivy), "--pip-audit", f"runtime-floor={tmp_path / 'absent.json'}", "--json")
    assert result.returncode == 0
    assert json.loads(result.stdout) == {
        "findings": [],
        "packages": [],
        "errors": [],
        "pip_audit_incomplete": ["runtime-floor"],
        "accepted": [],
        "exception_problems": [],
    }


def test_the_json_summary_of_an_unreadable_report_names_it_and_exits_0(tmp_path: Path) -> None:
    bad = tmp_path / "trivy.json"
    bad.write_text("{not json")
    result = run(f"runtime-floor={bad}", "--json")
    assert result.returncode == 0
    (error,) = json.loads(result.stdout)["errors"]
    assert error.startswith(f"trivy:runtime-floor: {bad} is not valid JSON")


# --- an empty scan is not a clean scan --------------------------------------


@pytest.mark.parametrize(
    "doc",
    [
        None,
        {},
        [],
        {"Results": None},
        {"Results": []},
        {"SchemaVersion": 2, "Results": [{"Class": "lang-pkgs"}]},  # Target-less
    ],
)
def test_reports_with_no_scanned_target_are_detected(doc: object) -> None:
    assert trivy_scanned_nothing(doc) is True


def test_real_report_is_not_flagged_as_empty() -> None:
    assert trivy_scanned_nothing(trivy_report(vuln())) is False
    assert (
        trivy_scanned_nothing({"Results": [{"Target": "requirements.txt", "Vulnerabilities": []}]})
        is False
    )


def test_gate_fails_closed_when_trivy_scanned_nothing(tmp_path: Path) -> None:
    # Trivy writes exactly this, with exit code 0, when it recognises no
    # package file -- e.g. the compiled tree was empty or misnamed. Treating
    # it as clean is the single most dangerous silent failure for this gate.
    report = tmp_path / "trivy.json"
    report.write_text(json.dumps({"SchemaVersion": 2, "Results": None}))
    result = run(str(report), "--gate")
    assert result.returncode == 1
    assert "empty scan" in result.stderr or "no scanned package file" in result.stderr


def test_empty_scan_does_not_render_as_clean(tmp_path: Path) -> None:
    report = tmp_path / "trivy.json"
    report.write_text(json.dumps({"SchemaVersion": 2, "Results": None}))
    result = run(str(report))
    assert result.returncode == 0
    assert "No known vulnerabilities found" not in result.stdout
    assert result.stdout.split("\n")[0] == MARKER


# --- unfixable HIGH/CRITICAL must not be described as absent ----------------


def test_unfixable_critical_is_not_reported_as_none_at_high_or_critical() -> None:
    findings = [
        Finding(
            "CVE-1", "aiohttp", "1.0", "CRITICAL", "none available", "unpatched RCE", "", "trivy"
        )
    ]
    out = render(findings, [], "", blocking=True)
    assert "none at HIGH or CRITICAL" not in out, (
        "the severity table directly below says CRITICAL 1; the headline must not contradict it"
    )
    assert "no fix available" in out
    assert "CRITICAL" in out


def test_an_unfixable_critical_is_severe_in_the_summary_with_no_fix() -> None:
    findings = [
        Finding(
            "CVE-1", "aiohttp", "1.0", "CRITICAL", "none available", "unpatched RCE", "", "trivy"
        )
    ]
    out = summary(findings)
    assert out["findings"][0]["blocking"] is False
    (package,) = out["packages"]
    assert package["severe"] == 1
    assert package["worst"] == "CRITICAL"
    assert package["fix"] == {"action": "none", "version": None}


def test_mixed_fixable_and_unfixable_reports_both_counts() -> None:
    findings = [
        Finding("CVE-FIX", "a", "1.0", "HIGH", "2.0", "t", "", "trivy"),
        Finding("CVE-NOFIX", "b", "1.0", "CRITICAL", "none available", "t", "", "trivy"),
    ]
    out = render(findings, [], "", blocking=True)
    assert "1 fixable HIGH/CRITICAL" in out
    assert "no fix available yet" in out


# --- the exception list -------------------------------------------------------

# The Python of the floor trees, which the sample entry below applies to.
FLOOR_PYTHON = TREE_PYTHONS["runtime-floor"]

DNS_ENTRY = {
    "id": "CVE-2026-114605",
    "package": "dnspython",
    "installed": "2.8.0",
    "python": FLOOR_PYTHON,
    "reason": "The fixed release does not install on this Python.",
    "ticket": "PER-18024",
    "expires": "2999-12-31",
}


def dns_vuln(**kwargs: Any) -> dict[str, Any]:
    fields = {
        "VulnerabilityID": "CVE-2026-114605",
        "PkgName": "dnspython",
        "InstalledVersion": "2.8.0",
        "FixedVersion": "2.9.0",
        "Title": "Denial of Service via excessive DNS compression pointer traversal",
        "PrimaryURL": "https://avd.aquasec.com/nvd/cve-2026-114605",
    }
    return vuln(**(fields | kwargs))


def tree_reports(tmp_path: Path, trees: dict[str, dict[str, Any]]) -> list[str]:
    """Write one Trivy report per tree; return the LABEL=PATH arguments."""
    specs = []
    for tree, doc in trees.items():
        path = tmp_path / f"trivy-{tree}.json"
        path.write_text(json.dumps(doc))
        specs.append(f"{tree}={path}")
    return specs


def every_tree(**overrides: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """A report for every tree audit-deps.sh writes: dnspython 2.8.0 on the floor Python."""
    trees = {
        tree: trivy_report(dns_vuln()) if python == FLOOR_PYTHON else clean_report()
        for tree, python in TREE_PYTHONS.items()
    }
    trees.update(overrides)
    return trees


def entries(*overrides: dict[str, str]) -> str:
    return json.dumps([{**DNS_ENTRY, **override} for override in overrides or ({},)])


def test_an_accepted_finding_does_not_block_and_is_listed(tmp_path: Path) -> None:
    specs = tree_reports(tmp_path, every_tree())

    gate = run(*specs, "--gate", exceptions=entries())
    assert gate.returncode == 0, gate.stderr
    assert f"accepted: HIGH CVE-2026-114605 in dnspython 2.8.0 on Python {FLOOR_PYTHON}" in (
        gate.stderr
    )

    report = run(*specs, "--blocking", exceptions=entries())
    assert report.returncode == 0
    assert report.stdout.split("\n")[0] == MARKER
    assert "No advisory blocks this build" in report.stdout
    assert "No known vulnerabilities found" not in report.stdout
    accepted = report.stdout.split("### Accepted advisories", 1)[1]
    assert "CVE-2026-114605" in accepted
    assert "accepted until 2999-12-31 (PER-18024)" in accepted
    assert "Reason: The fixed release does not install on this Python." in accepted
    assert "trivy:runtime-floor" in accepted
    assert "| :red_circle: HIGH | `dnspython`" not in report.stdout

    out = json.loads(run(*specs, "--json", exceptions=entries()).stdout)
    assert out["findings"] == []
    assert out["accepted"] == [
        {
            "id": "CVE-2026-114605",
            "package": "dnspython",
            "installed": "2.8.0",
            "python": FLOOR_PYTHON,
            "severity": "HIGH",
            "ticket": "PER-18024",
            "expires": "2999-12-31",
            "reason": "The fixed release does not install on this Python.",
        }
    ]

    annotations = run(*specs, "--annotations", exceptions=entries())
    name, properties, _ = read_command(annotations.stdout.splitlines()[0])
    assert name == "warning"
    assert properties["title"] == "Accepted HIGH: CVE-2026-114605 in dnspython"
    assert "::error" not in annotations.stdout


def test_an_accepted_finding_is_listed_beside_blocking_ones(tmp_path: Path) -> None:
    floor = trivy_report(dns_vuln(), vuln())
    specs = tree_reports(tmp_path, every_tree(**{"runtime-floor": floor}))

    gate = run(*specs, "--gate", exceptions=entries())
    assert gate.returncode == 1
    assert "CVE-2026-69244 aiohttp" in gate.stderr
    assert "accepted: HIGH CVE-2026-114605" in gate.stderr

    report = run(*specs, "--blocking", exceptions=entries())
    assert "1 fixable HIGH/CRITICAL advisory** -- blocking this build" in report.stdout
    assert "### Accepted advisories" in report.stdout


def test_the_same_advisory_at_another_version_blocks_and_the_entry_is_stale(
    tmp_path: Path,
) -> None:
    other = trivy_report(dns_vuln(InstalledVersion="2.7.0"))
    trees = {tree: other for tree, python in TREE_PYTHONS.items() if python == FLOOR_PYTHON}
    specs = tree_reports(tmp_path, every_tree(**trees))

    gate = run(*specs, "--gate", exceptions=entries())
    assert gate.returncode == 1
    assert "HIGH CVE-2026-114605 dnspython 2.7.0 -> 2.9.0" in gate.stderr
    assert "matched no finding" in gate.stderr

    report = run(*specs, "--blocking", exceptions=entries())
    assert "The exception list needs attention** -- blocking this build" in report.stdout
    assert "### Accepted advisories" not in report.stdout


def test_an_entry_does_not_accept_the_advisory_on_another_python(tmp_path: Path) -> None:
    newest = trivy_report(dns_vuln())
    specs = tree_reports(tmp_path, every_tree(**{"runtime-ceiling-newest-python": newest}))

    gate = run(*specs, "--gate", exceptions=entries())

    assert gate.returncode == 1
    assert "HIGH CVE-2026-114605 dnspython 2.8.0 -> 2.9.0" in gate.stderr


def on_every_floor_python_tree(*vulns: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Every tree audit-deps.sh writes, each floor-Python tree reporting `vulns` and no other."""
    report = trivy_report(*vulns)
    trees = TREE_PYTHONS.items()
    return every_tree(**{tree: report for tree, python in trees if python == FLOOR_PYTHON})


def test_an_entry_does_not_accept_another_advisory_in_the_same_version(tmp_path: Path) -> None:
    other = dns_vuln(VulnerabilityID="CVE-2026-128089", FixedVersion="2.9.2")
    specs = tree_reports(tmp_path, on_every_floor_python_tree(dns_vuln(), other))

    gate = run(*specs, "--gate", exceptions=entries())

    assert gate.returncode == 1
    assert "HIGH CVE-2026-128089 dnspython 2.8.0 -> 2.9.2" in gate.stderr
    assert "accepted: HIGH CVE-2026-114605 in dnspython 2.8.0" in gate.stderr


def test_an_entry_does_not_accept_the_advisory_in_another_package(tmp_path: Path) -> None:
    fork = dns_vuln(PkgName="dnspython-fork")
    specs = tree_reports(tmp_path, on_every_floor_python_tree(dns_vuln(), fork))

    gate = run(*specs, "--gate", exceptions=entries())

    assert gate.returncode == 1
    assert "HIGH CVE-2026-114605 dnspython-fork 2.8.0 -> 2.9.0" in gate.stderr
    assert "accepted: HIGH CVE-2026-114605 in dnspython 2.8.0" in gate.stderr


def test_a_report_without_a_known_tree_matches_no_entry(tmp_path: Path) -> None:
    unlabelled = tmp_path / "trivy.json"
    unlabelled.write_text(json.dumps(trivy_report(dns_vuln())))
    other = tmp_path / "other.json"
    other.write_text(json.dumps(trivy_report(dns_vuln())))

    for spec in (str(unlabelled), f"some-tree={other}"):
        assert run(spec, "--gate", exceptions=entries()).returncode == 1, spec


def test_an_expired_entry_accepts_nothing_and_fails_the_gate(tmp_path: Path) -> None:
    specs = tree_reports(tmp_path, every_tree())
    expired = entries({"expires": "2000-01-01"})

    gate = run(*specs, "--gate", exceptions=expired)
    assert gate.returncode == 1
    assert "expired on 2000-01-01" in gate.stderr
    assert "HIGH CVE-2026-114605 dnspython 2.8.0 -> 2.9.0" in gate.stderr
    assert "accepted:" not in gate.stderr
    assert "matched no finding" not in gate.stderr, "it matched; it is expired, not stale"

    report = run(*specs, "--blocking", exceptions=expired)
    assert report.returncode == 0
    assert "The exception list needs attention** -- blocking this build" in report.stdout
    assert "expired on 2000-01-01" in report.stdout
    assert "1 fixable HIGH/CRITICAL advisory** -- blocking this build" in report.stdout
    assert "| :red_circle: HIGH | `dnspython`" in report.stdout
    assert "No advisory blocks this build" not in report.stdout
    assert "### Accepted advisories" not in report.stdout

    annotations = run(*specs, "--annotations", exceptions=expired)
    # Every tree on the entry's Python has it, the ceiling included, so no floor can fix it.
    assert "::error title=HIGH%3A CVE-2026-114605 in dnspython::" in annotations.stdout
    assert "::error title=Audit exception list::" in annotations.stdout
    assert "::warning" not in annotations.stdout

    out = json.loads(run(*specs, "--json", exceptions=expired).stdout)
    assert [(f["package"], f["installed"], f["blocking"]) for f in out["findings"]] == [
        ("dnspython", "2.8.0", True)
    ]
    (problem,) = out["exception_problems"]
    assert problem.startswith("The exception for CVE-2026-114605")
    assert out["accepted"] == []


def test_an_expired_entry_beside_a_medium_advisory_does_not_read_as_harmless(
    tmp_path: Path,
) -> None:
    medium = vuln(
        VulnerabilityID="CVE-2026-2", PkgName="idna", Severity="MEDIUM", FixedVersion="3.12"
    )
    specs = tree_reports(tmp_path, on_every_floor_python_tree(dns_vuln(), medium))
    expired = entries({"expires": "2000-01-01"})

    report = run(*specs, "--blocking", exceptions=expired)
    assert "none at HIGH or CRITICAL" not in report.stdout
    assert "1 fixable HIGH/CRITICAL advisory** -- blocking this build" in report.stdout

    out = json.loads(run(*specs, "--json", exceptions=expired).stdout)
    assert [(f["severity"], f["blocking"]) for f in out["findings"]] == [
        ("HIGH", True),
        ("MEDIUM", False),
    ]


def test_a_stale_entry_beside_a_medium_advisory_does_not_read_as_harmless(
    tmp_path: Path,
) -> None:
    medium = vuln(
        VulnerabilityID="CVE-2026-2", PkgName="idna", Severity="MEDIUM", FixedVersion="3.12"
    )
    specs = tree_reports(tmp_path, on_every_floor_python_tree(medium))

    assert run(*specs, "--gate", exceptions=entries()).returncode == 1
    report = run(*specs, "--blocking", exceptions=entries())
    assert "The exception list needs attention** -- blocking this build" in report.stdout
    assert "none at HIGH or CRITICAL, so no advisory blocks this build" in report.stdout
    assert "This does not block the build" not in report.stdout


def test_an_entry_applies_through_its_expiry_date() -> None:
    entry = AuditException(DNS_ENTRY | {"expires": "2027-03-31"})
    entry.findings.append(
        Finding("CVE-2026-114605", "dnspython", "2.8.0", "HIGH", "2.9.0", "", "", "trivy:x")
    )
    assert exception_problems([entry], set(), date(2027, 3, 31)) == []
    assert exception_problems([entry], set(), date(2027, 4, 1))


def test_the_stale_check_waits_for_every_tree_on_the_entry_python(tmp_path: Path) -> None:
    # The release gate scans the runtime trees only, so an entry for a package only the
    # dev tree holds matches nothing there and must not fail the release.
    runtime = {
        tree: clean_report()
        for tree in TREE_PYTHONS
        if tree.startswith("runtime-") and tree != "runtime-ceiling-newest-python"
    }
    dev_only = entries({"id": "CVE-2026-1", "package": "pytest", "installed": "9.0.0"})

    assert run(*tree_reports(tmp_path, runtime), "--gate", exceptions=dev_only).returncode == 0
    everything = tree_reports(tmp_path, every_tree())
    assert run(*everything, "--gate", exceptions=dev_only).returncode == 1


def test_pip_audit_findings_are_accepted_by_their_id_or_alias(tmp_path: Path) -> None:
    specs = tree_reports(tmp_path, every_tree())
    pip_report = tmp_path / "pip-audit-runtime-floor.json"
    pip_report.write_text(
        json.dumps(
            pip_audit_report(
                {
                    "name": "dnspython",
                    "version": "2.8.0",
                    "vulns": [
                        {"id": "PYSEC-2026-1", "aliases": ["CVE-2026-114605"], "fix_versions": []}
                    ],
                }
            )
        )
    )

    report = run(*specs, "--pip-audit", f"runtime-floor={pip_report}", exceptions=entries())

    assert "PYSEC-2026-1" not in report.stdout.split("### Accepted advisories", 1)[0]
    assert "pip-audit:runtime-floor" in report.stdout.split("### Accepted advisories", 1)[1]


def test_an_entry_only_pip_audit_matches_is_stale(tmp_path: Path) -> None:
    # pip-audit never gates, so an entry no Trivy finding needs no longer unblocks anything.
    clean = {tree: clean_report() for tree in TREE_PYTHONS}
    specs = tree_reports(tmp_path, clean)
    pip_report = tmp_path / "pip-audit-runtime-floor.json"
    pip_report.write_text(
        json.dumps(
            pip_audit_report(
                {
                    "name": "dnspython",
                    "version": "2.8.0",
                    "vulns": [{"id": "CVE-2026-114605", "aliases": [], "fix_versions": ["2.9.0"]}],
                }
            )
        )
    )

    gate = run(*specs, "--pip-audit", f"runtime-floor={pip_report}", "--gate", exceptions=entries())

    assert gate.returncode == 1
    assert "matched no finding" in gate.stderr


def test_package_names_match_as_installers_compare_them() -> None:
    entry = AuditException(DNS_ENTRY | {"package": "DNSPython"})
    finding = Finding("CVE-2026-114605", "dnspython", "2.8.0", "HIGH", "2.9.0", "", "", "x")

    remaining = apply_exceptions([("trivy:runtime-floor", [finding])], [entry], date(2027, 1, 1))

    assert remaining == [[]]
    assert entry.findings == [finding]


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        ("not json", "could not be read"),
        ("{}", "must hold a JSON list"),
        ('["entry"]', "entry 0, is not a JSON object"),
        (entries({"expires": "2027-03-31", "extra": "x"}), "unknown fields ['extra']"),
        (json.dumps([{k: v for k, v in DNS_ENTRY.items() if k != "ticket"}]), "['ticket']"),
        (entries({"reason": "  "}), "non-empty strings for reason"),
        (entries({"python": "3.12"}), "invalid python '3.12'"),
        (entries({"ticket": "soon"}), "invalid ticket 'soon'"),
        (entries({"expires": "20270331"}), "invalid expires '20270331'"),
        (entries({"expires": "2027-02-30"}), "invalid expires '2027-02-30'"),
        (entries({}, {"package": "DNSPython"}), "entry 1, repeats an earlier entry"),
        (
            json.dumps([DNS_ENTRY]).replace("}]", ', "id": "CVE-2026-128089"}]'),
            "could not be read: the key 'id' appears twice in one object",
        ),
        (entries({"installed": "2.8.0 "}), "leading or trailing whitespace in installed"),
        (entries({"id": "\tCVE-2026-114605"}), "leading or trailing whitespace in id"),
    ],
)
def test_an_unusable_exception_list_exits_2_and_accepts_nothing(
    tmp_path: Path, content: str, expected: str
) -> None:
    specs = tree_reports(tmp_path, every_tree())

    gate = run(*specs, "--gate", exceptions=content)
    assert gate.returncode == 2
    assert expected in gate.stderr

    report = run(*specs, "--blocking", exceptions=content)
    assert report.returncode == 0, "the report must still be posted"
    assert "The exception list accepts nothing" in report.stdout
    assert expected in report.stdout
    assert "| :red_circle: HIGH | `dnspython`" in report.stdout


def test_a_missing_exception_list_exits_2(tmp_path: Path) -> None:
    specs = tree_reports(tmp_path, every_tree())
    result = subprocess.run(  # noqa: S603 - runs the script under test with this interpreter
        [sys.executable, str(SCRIPT), *specs, "--gate", "--exceptions", str(tmp_path / "nope")],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 2
    assert "could not be read" in result.stderr


def test_the_committed_exception_list_is_usable_and_read_by_default(tmp_path: Path) -> None:
    _, error = load_exceptions(EXCEPTIONS_FILE)
    assert error is None

    report = tmp_path / "trivy.json"
    report.write_text(json.dumps(clean_report()))
    result = run(str(report), exceptions=None)
    assert result.returncode == 0
    assert "accepts nothing" not in result.stdout


def test_the_tree_pythons_are_the_ones_audit_deps_resolves_on() -> None:
    script = AUDIT_DEPS.read_text()
    pythons = dict(
        re.findall(r'^(OLDEST_PYTHON|NEWEST_PYTHON|DOCS_PYTHON)="([\d.]+)"$', script, re.MULTILINE)
    )
    compiled = re.findall(r'^compile_tree (\S+) "\$\{(\w+)\}"', script, re.MULTILINE)
    trees = re.search(r"^TREES=\(\n(.*?)\n\)$", script, re.MULTILINE | re.DOTALL)

    assert compiled, "found no compile_tree call"
    assert {name: pythons[variable] for name, variable in compiled} == TREE_PYTHONS
    assert trees is not None
    assert trees.group(1).split() == list(TREE_PYTHONS)

    # The oldest and newest Pythons pyproject.toml supports.
    pyproject = (REPO_ROOT / "pyproject.toml").read_text()
    floor = re.search(r'^requires-python = ">=(3\.\d+)"$', pyproject, re.MULTILINE)
    classifiers = re.findall(r'"Programming Language :: Python :: (3\.\d+)"', pyproject)
    assert floor is not None
    assert floor.group(1) == pythons["OLDEST_PYTHON"]
    assert max(classifiers, key=lambda v: int(v.split(".")[1])) == pythons["NEWEST_PYTHON"]


def format_audit_calls() -> list[tuple[str, list[str]]]:
    """Return every format_audit.py command in the workflows and local actions, with its args."""
    files = sorted(
        [
            *(REPO_ROOT / ".github" / "workflows").glob("*.yml"),
            *(REPO_ROOT / ".github" / "actions").glob("*/action.yml"),
        ]
    )
    calls = []
    for path in files:
        lines = path.read_text().splitlines()
        for number, line in enumerate(lines):
            if "python .github/scripts/format_audit.py" not in line:
                continue
            args = []
            end = number
            while lines[end].rstrip().endswith("\\"):
                end += 1
                args.append(lines[end].strip().removesuffix("\\").strip())
            calls.append((f"{path.name}:{number + 1}", args))
    return calls


def test_every_audit_command_reads_every_tree() -> None:
    calls = format_audit_calls()
    assert {where.split(":")[0] for where, _ in calls} == {
        "action.yml",
        "security.yml",
        "python-sdk-publish.yml",
    }
    runtime = {tree for tree in TREE_PYTHONS if tree.startswith("runtime-")}
    for where, args in calls:
        text = "\n".join(args)
        trivy = re.findall(r'^"([\w.-]+)=/tmp/audit/trivy-\1\.json"$', text, re.MULTILINE)
        pip_audit = re.findall(
            r'^--pip-audit "([\w.-]+)=/tmp/audit/pip-audit-\1\.json"$', text, re.MULTILINE
        )
        # The release gate scans the runtime trees only; see python-sdk-publish.yml.
        release_gate = where.startswith("python-sdk-publish.yml") and "--gate" in args
        expected = runtime if release_gate else set(TREE_PYTHONS)
        assert set(trivy) == expected, where
        assert len(trivy) == len(expected), where
        if pip_audit:
            assert set(pip_audit) == expected, where


# --- the summary the weekly Slack message reads ------------------------------

# security-slack.test.ts builds its alert and notice from these files, so each must be what
# --json writes for its case here. When --json changes, write the new output to the file.
SECURITY_SLACK_TESTDATA = Path(__file__).parent / "testdata" / "security-slack"
JINJA2_MEDIUM = vuln(
    VulnerabilityID="CVE-2026-71003",
    PkgName="jinja2",
    InstalledVersion="3.1.4",
    FixedVersion="3.1.6",
    Severity="MEDIUM",
)
SECURITY_SLACK_CASES: dict[str, tuple[dict[str, list[dict[str, Any]]], list[Any], list[str]]] = {
    # A fixable HIGH in the lowest versions the ranges allow, a CRITICAL with no fix, a
    # MEDIUM in the dev tree, and a tree pip-audit did not check.
    "alert": (
        {
            "runtime-floor": [
                vuln(
                    VulnerabilityID="CVE-2026-71001",
                    PkgName="multidict",
                    InstalledVersion="6.7.0",
                    FixedVersion="7.2.1",
                ),
                vuln(
                    VulnerabilityID="CVE-2026-71002",
                    PkgName="aiohttp",
                    InstalledVersion="3.14.5",
                    FixedVersion="",
                    Severity="CRITICAL",
                ),
            ],
            "dev-ceiling": [JINJA2_MEDIUM],
        },
        [],
        ["runtime-floor"],
    ),
    # Nothing at HIGH or CRITICAL but the one the exception list accepts.
    "notice": (
        {
            "runtime-floor": [dns_vuln()],
            "dev-ceiling": [
                JINJA2_MEDIUM,
                vuln(
                    VulnerabilityID="CVE-2026-71004",
                    PkgName="pygments",
                    InstalledVersion="2.18.0",
                    FixedVersion="2.19.1",
                    Severity="LOW",
                ),
            ],
        },
        [DNS_ENTRY],
        [],
    ),
}


@pytest.mark.parametrize("case", sorted(SECURITY_SLACK_CASES))
def test_the_security_slack_testdata_is_what_json_writes(tmp_path: Path, case: str) -> None:
    trees, exceptions, no_pip_audit = SECURITY_SLACK_CASES[case]
    reports = {
        tree: trivy_report(*trees[tree]) if tree in trees else clean_report()
        for tree in TREE_PYTHONS
    }
    pip_audit = [f"--pip-audit={tree}={tmp_path / 'absent.json'}" for tree in no_pip_audit]

    result = run(
        *tree_reports(tmp_path, reports), *pip_audit, "--json", exceptions=json.dumps(exceptions)
    )

    assert result.returncode == 0, result.stderr
    written = SECURITY_SLACK_TESTDATA / case / "audit-summary.json"
    assert json.loads(result.stdout) == json.loads(written.read_text(encoding="utf-8"))
