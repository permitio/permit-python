#!/usr/bin/env python3
"""Render scanner JSON as a markdown PR comment (and GitHub annotations).

Reads Trivy JSON reports and, optionally, pip-audit JSON reports (one of each
per dependency tree), and writes a single markdown body to stdout for the audit
workflow to post as a sticky PR comment.

Contract (the workflow depends on every line of this):

* stdout is the markdown body and nothing else; diagnostics go to stderr.
* The marker is the literal first line of *every* output state -- clean,
  vulnerable, and parse-failure alike. The workflow finds its previous comment
  by that prefix, so an output state that omitted it would post a second
  comment beside the stale one instead of replacing it.
* Exit code is 0 for every input except a missing CLI argument (2), in every
  mode but --gate. Garbage, truncated JSON and empty files all still produce a
  complete marker-prefixed body. The workflow only posts when this script exits
  0, so failing on bad input would silently strip the PR of its only signal.
* --gate exits 1 on a fixable HIGH/CRITICAL advisory, on a scanner report it
  cannot read, and on an expired or stale entry of the exception list, and 2
  when the exception list cannot be used.
* A pip-audit report that is missing, unreadable or incomplete never gates, but
  it is always named in the markdown and the Slack message, so a pip-audit that
  did not run can never read as a pip-audit that found nothing.
* An advisory the exception list accepts (audit_exceptions.json, next to this
  script) does not gate, and every output lists it with its reason, ticket and
  expiry date, so an accepted advisory never reads as a clean tree. An expired
  entry accepts nothing, so every output shows its advisory as it would without
  the entry.

Stdlib only: this runs on a bare actions/setup-python with nothing installed. To word the
fix for an advisory in the lowest versions the ranges allow, it reads the repository's
pyproject.toml, which tells a direct dependency from a transitive one.
"""

from __future__ import annotations

import argparse
import functools
import json
import re
import sys
import tomllib
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

MARKER = "<!-- permit-python:audit:deps -->"

# Advisories the gate accepts, each for one package version on one Python, until a date
# (CONTRIBUTING.md, "Dependencies").
EXCEPTIONS_FILE = Path(__file__).with_name("audit_exceptions.json")
REPO_ROOT = Path(__file__).resolve().parents[2]
# How the gate names that file to a maintainer.
EXCEPTIONS_PATH = EXCEPTIONS_FILE.resolve().relative_to(REPO_ROOT).as_posix()
# The [project].dependencies the trees are resolved from.
PYPROJECT = REPO_ROOT / "pyproject.toml"

# The Python each tree audit-deps.sh writes is resolved on. An exception names one Python and
# matches a finding only in a tree listed here at that Python; a report under any other label
# matches no exception.
TREE_PYTHONS = {
    "runtime-ceiling": "3.11",
    "runtime-floor": "3.11",
    "runtime-floor-pydantic-v2": "3.11",
    "runtime-lowest": "3.11",
    "runtime-lowest-pydantic-v2": "3.11",
    "dev-ceiling": "3.11",
    "runtime-ceiling-newest-python": "3.14",
    "runtime-lowest-newest-python": "3.14",
    "runtime-lowest-pydantic-v2-newest-python": "3.14",
    "docs-locked": "3.14",
}

# The trees audit-deps.sh resolves at the lowest versions the runtime ranges in pyproject.toml
# allow (`--resolution lowest-direct` and `lowest`). Dependabot's uv updates move uv.lock but
# never raise a `>=` floor (PER-20598), so an advisory found in one of these trees stays
# reachable for users until someone raises or adds a floor by hand, and every output says which.
FLOOR_TREES = frozenset(
    {
        "runtime-floor",
        "runtime-floor-pydantic-v2",
        "runtime-lowest",
        "runtime-lowest-pydantic-v2",
        "runtime-lowest-newest-python",
        "runtime-lowest-pydantic-v2-newest-python",
    }
)
# The trees audit-deps.sh resolves at the newest versions the runtime ranges allow. When one
# of them has an advisory, its fix does not install within the ranges on that Python, so no
# floor raised to the fix could be resolved there.
RUNTIME_CEILINGS = frozenset({"runtime-ceiling", "runtime-ceiling-newest-python"})

EXCEPTION_FIELDS = ("id", "package", "installed", "python", "reason", "ticket", "expires")
_TICKET = re.compile(r"[A-Z][A-Z0-9]*-[0-9]+")

SEVERITY_ORDER = ["CRITICAL", "HIGH", "MEDIUM", "LOW", "UNKNOWN"]
BLOCKING_SEVERITIES = {"CRITICAL", "HIGH"}

# Sentinel used wherever a scanner reports no fixed version.
NO_FIX = "none available"

_RELEASE = re.compile(r"\d+(?:\.\d+)*")
# The name that starts a PEP 508 requirement.
_REQUIREMENT_NAME = re.compile(r"\s*([A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?)")

SEVERITY_EMOJI = {
    "CRITICAL": ":bangbang:",
    "HIGH": ":red_circle:",
    "MEDIUM": ":large_orange_diamond:",
    "LOW": ":white_circle:",
    "UNKNOWN": ":grey_question:",
}

# Six tildes rather than triple backticks. Advisory text is third-party content
# and a literal ``` inside it would close a backtick fence and let the rest of
# the string render as markdown/HTML in the comment and the job summary.
FENCE = "~~~~~~"

# GitHub truncates annotation text; cut it ourselves so the ellipsis is visible.
_ANNOTATION_MAX_CHARS = 200
# The Slack message is two header lines, then one line per package.
_SLACK_HEADER_LINES = 2
_SLACK_MAX_PACKAGES = 10


class Finding:
    """One vulnerability, normalized across scanners."""

    def __init__(  # noqa: PLR0917 - one field per scanner column; built positionally
        self,
        vuln_id: str,
        package: str,
        installed: str,
        severity: str,
        fixed: str,
        title: str,
        url: str,
        source: str,
        *,
        aliases: tuple[str, ...] = (),
    ) -> None:
        self.id = vuln_id
        self.package = package
        self.installed = installed
        self.severity = severity if severity in SEVERITY_ORDER else "UNKNOWN"
        self.fixed = fixed
        self.title = title
        self.url = url
        self.sources = {source}
        # Every ID the advisory is known by, which an exception's id is compared against.
        self.ids = frozenset({vuln_id, *aliases})

    @property
    def key(self) -> tuple[str, str]:
        """Identity used to merge the same advisory reported by several scanners."""
        return (self.package, self.id)

    @property
    def blocking(self) -> bool:
        """HIGH/CRITICAL *with a fix available*.

        An advisory nobody has patched yet cannot be fixed by bumping a bound,
        so blocking on it would wedge every release until upstream moves --
        the equivalent of Trivy's --ignore-unfixed. It still appears in the
        report; it just does not gate.
        """
        return self.severity in BLOCKING_SEVERITIES and self.fixed != NO_FIX

    @property
    def target(self) -> str | None:
        """The release to move to: the lowest fixed version above the installed one.

        A scanner lists one fixed version per release line, such as "2.4.0, 1.10.13" for
        pydantic 1.10.12, so the highest is not always the one to take. None when no fix is
        available.
        """
        if self.fixed == NO_FIX:
            return None
        listed = [version.strip() for version in self.fixed.split(",") if version.strip()]
        versions = sorted(listed or [self.fixed], key=_version_key)
        installed = _version_key(self.installed)
        return next((v for v in versions if _version_key(v) > installed), versions[-1])

    @property
    def direct(self) -> bool:
        """Whether pyproject.toml's [project].dependencies names this package."""
        return _normalize_name(self.package) in _requirement_lines()

    @property
    def ceiling_pythons(self) -> list[str]:
        """The Pythons whose runtime ceiling tree reported this advisory, oldest first."""
        trees = RUNTIME_CEILINGS & {tree_of(source) for source in self.sources}
        return sorted({TREE_PYTHONS[tree] for tree in trees}, key=_version_key)

    @property
    def floor_fix(self) -> str | None:
        """The floor to raise or add in pyproject.toml, when that would fix this advisory.

        None unless a tree of the lowest versions the ranges allow reported it. None too when a
        runtime ceiling tree reported it: the fix then does not install within the ranges on
        that Python, so a floor raised to it could not be resolved there.
        """
        floors = FLOOR_TREES & {tree_of(source) for source in self.sources}
        if not floors or self.ceiling_pythons or self.target is None:
            return None
        if not self.direct:
            return (
                f"{self.package} is not a direct dependency: add {self.package}>={self.target} "
                "to [project].dependencies in pyproject.toml."
            )
        where = "in pyproject.toml"
        if _requirement_lines()[_normalize_name(self.package)] > 1:
            pythons = sorted({TREE_PYTHONS[tree] for tree in floors}, key=_version_key)
            where += f", on its line for Python {' and '.join(pythons)},"
        return f"Raise {self.package}'s floor {where} to {self.target} or later."


def _version_key(version: str) -> tuple[tuple[int, ...], bool]:
    """Order versions by their numbers, so 3.10.11 sorts above 3.9.4 and 2.0 equals 2.0.0.

    Only the leading release counts, and a version with anything after it (2.0rc1) sorts
    below the bare release.
    """
    text = version.strip()
    match = _RELEASE.match(text)
    if match is None:
        return ((), False)
    release = [int(part) for part in match.group().split(".")]
    while release and release[-1] == 0:
        release.pop()
    return (tuple(release), match.end() == len(text))


@functools.cache
def _requirement_lines() -> dict[str, int]:
    """Count pyproject.toml's [project].dependencies lines per package, by normalized name.

    A package with no line is not a direct dependency; pydantic has one line per Python range.
    """
    with PYPROJECT.open("rb") as file:
        dependencies = tomllib.load(file)["project"]["dependencies"]
    counts: dict[str, int] = {}
    for requirement in dependencies:
        match = _REQUIREMENT_NAME.match(requirement)
        if match is None:
            msg = f"{PYPROJECT}: {requirement!r} in [project].dependencies names no package"
            raise ValueError(msg)
        name = _normalize_name(match.group(1))
        counts[name] = counts.get(name, 0) + 1
    return counts


def _truncate(text: str, limit: int) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _md_cell(text: str) -> str:
    """Make a string safe to drop into a markdown table cell."""
    return _truncate(text, 140).replace("|", "\\|").replace("`", "'")


def _load(path: str | None, label: str) -> tuple[Any | None, str | None]:
    """Return (parsed, error). Never raises -- a bad report must not kill the run."""
    if not path:
        return None, None
    try:
        raw = Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return None, f"{label}: could not read {path}: {exc}"
    if not raw.strip():
        return None, f"{label}: {path} is empty"
    try:
        return json.loads(raw), None
    except json.JSONDecodeError as exc:
        return None, f"{label}: {path} is not valid JSON: {exc}"


def _split_spec(spec: str, scanner: str) -> tuple[str, str]:
    """Split a LABEL=PATH argument into (scanner:LABEL, PATH).

    The label names the dependency tree a report came from, and it follows the
    report's findings into the output. A bare PATH is labelled with the scanner
    name alone.
    """
    label, sep, path = spec.partition("=")
    if not sep:
        return scanner, spec
    return f"{scanner}:{label}", path


def trivy_scanned_nothing(doc: object) -> bool:
    """True when Trivy produced no package Result at all.

    Trivy writes {"Results": null} and exits 0 when it recognises no package
    file -- which is exactly what happens if the compiled tree is missing,
    empty, or written under a name its pip analyzer does not match. That is
    indistinguishable from a clean scan by findings alone, so it is detected
    explicitly and treated as a failure rather than a pass.
    """
    if not isinstance(doc, dict):
        return True
    results = doc.get("Results")
    if not isinstance(results, list) or not results:
        return True
    return not any(isinstance(r, dict) and r.get("Target") for r in results)


def parse_trivy(doc: object, source: str = "trivy") -> list[Finding]:
    """Extract the findings of a Trivy JSON report; malformed entries are skipped."""
    findings: list[Finding] = []
    if not isinstance(doc, dict):
        return findings
    for result in doc.get("Results") or []:
        if not isinstance(result, dict):
            continue
        for vuln in result.get("Vulnerabilities") or []:
            if not isinstance(vuln, dict):
                continue
            fixed = vuln.get("FixedVersion") or ""
            findings.append(
                Finding(
                    vuln_id=str(vuln.get("VulnerabilityID") or "UNKNOWN"),
                    package=str(vuln.get("PkgName") or "unknown"),
                    installed=str(vuln.get("InstalledVersion") or "?"),
                    severity=str(vuln.get("Severity") or "UNKNOWN").upper(),
                    fixed=str(fixed) or NO_FIX,
                    title=str(vuln.get("Title") or vuln.get("Description") or ""),
                    url=str(vuln.get("PrimaryURL") or ""),
                    source=source,
                )
            )
    return findings


def _pip_audit_dependencies(doc: object) -> list[Any]:
    deps = doc.get("dependencies") if isinstance(doc, dict) else doc
    return deps if isinstance(deps, list) else []


def parse_pip_audit(doc: object, source: str = "pip-audit") -> list[Finding]:
    """pip-audit carries no severity at all, so everything lands in UNKNOWN.

    That is why pip-audit is advisory-only here and never gates the build: it
    cannot distinguish a critical from a nuisance. It earns its place by
    reading PYSEC, which occasionally publishes a Python-specific advisory
    before it reaches the GHSA feed Trivy uses.
    """
    findings: list[Finding] = []
    for dep in _pip_audit_dependencies(doc):
        if not isinstance(dep, dict):
            continue
        name = str(dep.get("name") or "unknown")
        version = str(dep.get("version") or "?")
        for vuln in dep.get("vulns") or []:
            if not isinstance(vuln, dict):
                continue
            fixes = vuln.get("fix_versions") or []
            fixed = (
                ", ".join(str(f) for f in fixes) if isinstance(fixes, list) and fixes else NO_FIX
            )
            # Sorted because pip-audit keeps aliases in a set and lists them in
            # a different order on each run. The id is half of the merge key,
            # so an unsorted one would list the same advisory once per tree.
            aliases = vuln.get("aliases") or []
            aliases = sorted(str(a) for a in aliases) if isinstance(aliases, list) else []
            alias_str = f" ({', '.join(aliases[:3])})" if aliases else ""
            vuln_id = str(vuln.get("id") or "UNKNOWN")
            findings.append(
                Finding(
                    vuln_id=vuln_id + alias_str,
                    package=name,
                    installed=version,
                    severity="UNKNOWN",
                    fixed=fixed,
                    title=str(vuln.get("description") or ""),
                    url="",
                    source=source,
                    aliases=(vuln_id, *aliases),
                )
            )
    return findings


def load_pip_audit(spec: str) -> tuple[list[Finding], list[tuple[str, str]]]:
    """Read one LABEL=PATH pip-audit report into findings and coverage gaps.

    A gap is a (label, message) pair for something pip-audit did not check: a
    whole tree, when the report is missing, unreadable or lists no packages,
    or a single package it skipped. audit-deps.sh never leaves a report behind
    from a pip-audit run that did not finish, so a missing report means exactly
    that.
    """
    label, path = _split_spec(spec, "pip-audit")
    if not Path(path).is_file():
        return [], [
            (label, f"{label}: no report at {path}; pip-audit did not run or did not finish")
        ]
    doc, err = _load(path, label)
    if err:
        return [], [(label, err)]
    deps = _pip_audit_dependencies(doc)
    if not deps:
        return [], [(label, f"{label}: {path} lists no audited packages")]
    gaps = [
        (label, f"{label}: skipped {dep.get('name') or 'unknown'}: {dep['skip_reason']}")
        for dep in deps
        if isinstance(dep, dict) and dep.get("skip_reason")
    ]
    return parse_pip_audit(doc, source=label), gaps


def merge(groups: list[list[Finding]]) -> list[Finding]:
    """Dedupe across scanners, keeping the most severe view of each finding."""
    merged: dict[tuple[str, str], Finding] = {}
    for group in groups:
        for finding in group:
            existing = merged.get(finding.key)
            if existing is None:
                merged[finding.key] = finding
                continue
            existing.sources |= finding.sources
            if SEVERITY_ORDER.index(finding.severity) < SEVERITY_ORDER.index(existing.severity):
                existing.severity = finding.severity
            if existing.fixed == NO_FIX and finding.fixed != NO_FIX:
                existing.fixed = finding.fixed
    return sorted(
        merged.values(),
        key=lambda f: (SEVERITY_ORDER.index(f.severity), f.package, f.id),
    )


def _normalize_name(name: str) -> str:
    """Normalize a package name as PEP 503 does, so `DNSPython` and `dnspython` are equal."""
    return re.sub(r"[-_.]+", "-", name).lower()


def tree_of(label: str) -> str | None:
    """Return the tree a report label names (`trivy:runtime-floor` names `runtime-floor`)."""
    _, sep, tree = label.partition(":")
    return tree if sep else None


class AuditException:
    """One entry of the exception list: an advisory accepted for one version on one Python."""

    def __init__(self, entry: dict[str, str]) -> None:
        self.id = entry["id"]
        self.package = entry["package"]
        self.installed = entry["installed"]
        self.python = entry["python"]
        self.reason = entry["reason"]
        self.ticket = entry["ticket"]
        # The last day the entry applies.
        self.expires = date.fromisoformat(entry["expires"])
        # The findings the entry accepted.
        self.findings: list[Finding] = []
        # Every report, as scanner:tree, that held a finding the entry matches, accepted or not.
        self.matched_in: set[str] = set()

    def expired(self, today: date) -> bool:
        """Whether `today` is past the last day the entry applies."""
        return today > self.expires

    def matches(self, finding: Finding, tree: str | None) -> bool:
        """Whether the finding is this advisory, in this package version, on this Python."""
        return (
            tree is not None
            and TREE_PYTHONS.get(tree) == self.python
            and self.id in finding.ids
            and _normalize_name(finding.package) == _normalize_name(self.package)
            and finding.installed == self.installed
        )

    @property
    def severity(self) -> str:
        """The worst severity among the findings this entry accepted."""
        return min((f.severity for f in self.findings), key=SEVERITY_ORDER.index)

    @property
    def sources(self) -> list[str]:
        """The reports, as scanner:tree, that held a finding this entry accepted."""
        return sorted({source for finding in self.findings for source in finding.sources})

    @property
    def url(self) -> str:
        """A link to the advisory, from the first finding that carries one."""
        return next((f.url for f in self.findings if f.url.startswith("http")), "")

    def describe(self) -> str:
        """Name the entry the way every message about it does."""
        return f"{self.id} in {self.package} {self.installed} on Python {self.python}"


def _parse_date(text: str) -> date | None:
    """Parse a YYYY-MM-DD date and nothing else (date.fromisoformat also takes 20270331)."""
    try:
        parsed = date.fromisoformat(text)
    except ValueError:
        return None
    return parsed if parsed.isoformat() == text else None


def _entry_problem(raw: object) -> str | None:
    """Return what is wrong with one entry of the exception list, or None."""
    if not isinstance(raw, dict):
        return "is not a JSON object"
    missing = [field for field in EXCEPTION_FIELDS if field not in raw]
    unknown = sorted(str(field) for field in set(raw) - set(EXCEPTION_FIELDS))
    if missing or unknown:
        return f"has missing fields {missing} and unknown fields {unknown}"
    empty = [f for f in EXCEPTION_FIELDS if not isinstance(raw[f], str) or not raw[f].strip()]
    if empty:
        return f"needs non-empty strings for {', '.join(empty)}"
    # A padded value can never equal what a scanner prints, so the entry would match nothing.
    padded = [f for f in EXCEPTION_FIELDS if raw[f] != raw[f].strip()]
    if padded:
        return f"has leading or trailing whitespace in {', '.join(padded)}"
    pythons = sorted(set(TREE_PYTHONS.values()))
    valid = {
        "python": raw["python"] in pythons,
        "ticket": _TICKET.fullmatch(raw["ticket"]) is not None,
        "expires": _parse_date(raw["expires"]) is not None,
    }
    invalid = [f"{field} {raw[field]!r}" for field, ok in valid.items() if not ok]
    if invalid:
        return (
            f"has an invalid {', '.join(invalid)}: python must be one a tree is resolved on "
            f"({', '.join(pythons)}), ticket an ID such as PER-123, expires a YYYY-MM-DD date"
        )
    return None


def _no_repeated_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """Build a JSON object, refusing a key given twice (json.loads would keep the last)."""
    obj: dict[str, Any] = {}
    for key, value in pairs:
        if key in obj:
            msg = f"the key {key!r} appears twice in one object"
            raise ValueError(msg)
        obj[key] = value
    return obj


def load_exceptions(path: Path) -> tuple[list[AuditException], str | None]:
    """Read the exception list; return (entries, None), or ([], why it cannot be used).

    Strict, so a typo cannot accept an advisory nobody decided on: no object repeats a key
    (a reader would see the first value, json.loads keeps the last), each entry has exactly
    the fields in EXCEPTION_FIELDS, all non-empty strings with no surrounding whitespace, a
    Python some tree is resolved on, a ticket ID and a YYYY-MM-DD date, and no two entries
    name the same finding.
    """
    try:
        doc = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_no_repeated_keys)
    # ValueError covers bad UTF-8, bad JSON and a repeated key.
    except (OSError, ValueError) as exc:
        return [], f"{path} could not be read: {exc}"
    if not isinstance(doc, list):
        return [], f"{path} must hold a JSON list of entries"
    entries: list[AuditException] = []
    seen: set[tuple[str, str, str, str]] = set()
    for index, raw in enumerate(doc):
        problem = _entry_problem(raw)
        if problem is None:
            key = (raw["id"], _normalize_name(raw["package"]), raw["installed"], raw["python"])
            problem = "repeats an earlier entry" if key in seen else None
            seen.add(key)
        if problem is not None:
            return [], f"{path.name}, entry {index}, {problem}"
        entries.append(AuditException(raw))
    return entries, None


def apply_exceptions(
    reports: list[tuple[str, list[Finding]]], exceptions: list[AuditException], today: date
) -> list[list[Finding]]:
    """Move each finding an unexpired exception accepts onto it; return the rest per report.

    Matching happens per report, before merge() combines the trees, because the tree a
    finding came from decides which Python it was resolved on. An expired entry accepts
    nothing, so its findings block again, but it still records the reports it matched, so
    exception_problems() calls it expired and not also stale.
    """
    remaining: list[list[Finding]] = []
    for label, findings in reports:
        tree = tree_of(label)
        kept: list[Finding] = []
        for finding in findings:
            matching = [e for e in exceptions if e.matches(finding, tree)]
            for entry in matching:
                entry.matched_in.add(label)
            accepting = next((e for e in matching if not e.expired(today)), None)
            if accepting is None:
                kept.append(finding)
            else:
                accepting.findings.append(finding)
        remaining.append(kept)
    return remaining


def exception_problems(
    exceptions: list[AuditException], trivy_trees: set[str], today: date
) -> list[str]:
    """Return what fails the gate about the exception list itself: expired and stale entries.

    An entry is stale when no Trivy finding matched it although Trivy scanned every tree
    resolved on its Python. Where one of those trees is not scanned, as in the release
    gate, which scans the runtime trees only, an entry for a dev-only package would look
    stale, so the check is left to the runs that scan them all.
    """
    problems: list[str] = []
    for entry in exceptions:
        if entry.expired(today):
            problems.append(
                f"The exception for {entry.describe()} ({entry.ticket}) expired on "
                f"{entry.expires.isoformat()}. Renew it with a new date and reason, or remove it."
            )
        trees = {tree for tree, python in TREE_PYTHONS.items() if python == entry.python}
        matched = any(source.startswith("trivy:") for source in entry.matched_in)
        if not matched and trees <= trivy_trees:
            problems.append(
                f"The exception for {entry.describe()} ({entry.ticket}) matched no finding. "
                "Remove it: the advisory is fixed or no longer reported for that version."
            )
    return problems


def _annotation_escape(text: str) -> str:
    """Escape a value for a ::error:: workflow command.

    A raw newline would end the command early and let the remainder of an
    advisory string be interpreted as its own workflow command. This escapes
    the line terminators itself rather than leaning on _truncate happening to
    collapse whitespace -- the safety of the output must not depend on an
    unrelated helper's incidental behaviour.

    Order matters: % is escaped first, or it would corrupt the %0D/%0A the
    later replacements introduce.
    """
    text = str(text)
    text = text if len(text) <= _ANNOTATION_MAX_CHARS else text[: _ANNOTATION_MAX_CHARS - 1] + "…"
    return text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def _annotation_property(text: str) -> str:
    """Escape a property value, such as `title=`, of a workflow command.

    The runner splits the properties on `,` and ends them at the first `::`, so a raw comma
    would cut the value short. It reads %2C and %3A back as `,` and `:`.
    """
    return _annotation_escape(text).replace(":", "%3A").replace(",", "%2C")


def render_annotations(findings: list[Finding]) -> str:
    """Render one GitHub `::error` workflow command per blocking finding."""
    lines = []
    for finding in findings:
        if not finding.blocking:
            continue
        title = f"{finding.severity}: {finding.id} in {finding.package}"
        if finding.floor_fix:
            title += ", at a version pyproject.toml allows"
        # The versions and what to do come first, so the length limit cuts the advisory's text.
        parts = (
            f"{finding.package} {finding.installed} -- fixed in {finding.fixed}.",
            finding.floor_fix,
            finding.title,
        )
        body = " ".join(part for part in parts if part)
        lines.append(f"::error title={_annotation_property(title)}::{_annotation_escape(body)}")
    return "\n".join(lines)


def render_exception_annotations(accepted: list[AuditException], problems: list[str]) -> str:
    """Render a `::warning` per accepted advisory and an `::error` per exception problem."""
    lines = []
    for entry in accepted:
        title = _annotation_property(f"Accepted {entry.severity}: {entry.id} in {entry.package}")
        body = _annotation_escape(
            f"{entry.package} {entry.installed} on Python {entry.python}, accepted until "
            f"{entry.expires.isoformat()} ({entry.ticket}): {entry.reason}"
        )
        lines.append(f"::warning title={title}::{body}")
    lines.extend(
        f"::error title=Audit exception list::{_annotation_escape(problem)}" for problem in problems
    )
    return "\n".join(lines)


def _slack_escape(text: str) -> str:
    """Slack requires these three to be entity-escaped inside message text."""
    return str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def render_slack(
    findings: list[Finding],
    errors: list[str],
    run_url: str,
    repo: str,
    *,
    pip_audit_gaps: list[tuple[str, str]] | None = None,
    accepted: list[AuditException] | None = None,
    exception_problems: list[str] | None = None,
) -> str:
    """One line of Slack `text`, carrying the findings rather than a verdict.

    A scheduled run has no PR to comment on, so this is the only channel that
    reaches a person. Saying only "the audit failed" would make them open the
    run to learn anything at all, so the packages, counts and upgrade targets
    go in the message itself -- and so do the advisories the exception list
    accepts, any problem with that list, and any tree pip-audit did not check.
    """
    lines = _slack_body(
        findings, errors, repo, accepted=bool(accepted), problems=bool(exception_problems)
    )
    lines.extend(f">:x: {_slack_escape(problem)}" for problem in exception_problems or [])
    lines.extend(
        f">• Accepted until {entry.expires.isoformat()} ({_slack_escape(entry.ticket)}): "
        f"`{_slack_escape(entry.package)}` {_slack_escape(entry.installed)} "
        f"{_slack_escape(entry.id)} ({entry.severity}) on Python {_slack_escape(entry.python)}"
        for entry in accepted or []
    )
    if pip_audit_gaps:
        # A gap label is "pip-audit:<tree>", and the line already names pip-audit.
        trees = ", ".join(sorted({label.split(":", 1)[-1] for label, _ in pip_audit_gaps}))
        lines.append(
            f">:warning: pip-audit did not fully check {_slack_escape(trees)}, so an advisory "
            "only pip-audit reports could be missing."
        )
    link = f"<{run_url}|View the full report>" if run_url else "See the workflow run."
    lines.append(f">{link}")
    return "\n".join(lines)


def _slack_body(
    findings: list[Finding], errors: list[str], repo: str, *, accepted: bool, problems: bool
) -> list[str]:
    if errors:
        return [
            f":warning: *{_slack_escape(repo)} — weekly dependency audit could not complete*",
            (
                ">A scanner report could not be parsed, so the tree was not fully scanned. "
                "A clean history is not evidence of a clean tree."
            ),
        ]

    blockers = [f for f in findings if f.blocking]
    severe = [f for f in findings if f.severity in BLOCKING_SEVERITIES]
    if not findings and problems:
        return [
            f":x: *{_slack_escape(repo)} — weekly dependency audit: fix the exception list*",
            ">No advisory blocks, but the audit fails until the entries below are fixed.",
        ]
    if not findings and accepted:
        return [
            f":white_check_mark: *{_slack_escape(repo)} — weekly dependency audit: nothing blocks*",
            ">Every advisory found is accepted by the exception list, as listed below.",
        ]
    if not findings:
        return [
            f":white_check_mark: *{_slack_escape(repo)} — weekly dependency audit clean*",
            (
                ">No known advisories in either the resolved tree or the lowest versions "
                "the published specs permit."
            ),
        ]

    # Collapse to one line per package: a package with 30 advisories should not
    # produce 30 Slack lines.
    by_package: dict[str, list[Finding]] = {}
    for finding in blockers or severe or findings:
        by_package.setdefault(finding.package, []).append(finding)

    icon = ":rotating_light:" if severe else ":large_orange_diamond:"
    if blockers:
        headline = f"*{len(blockers)} fixable HIGH/CRITICAL* advisories"
    elif severe:
        headline = f"*{len(severe)} HIGH/CRITICAL* with no fix available yet"
    else:
        headline = f"{len(findings)} advisories, none HIGH/CRITICAL"
    lines = [f"{icon} *{_slack_escape(repo)} — weekly dependency audit*", f">{headline}."]

    for package in sorted(by_package):
        group = by_package[package]
        worst = min(group, key=lambda f: SEVERITY_ORDER.index(f.severity))
        installed = _slack_escape(worst.installed)
        lines.append(
            f">• `{_slack_escape(package)}` {installed} — "
            f"{len(group)} {'advisory' if len(group) == 1 else 'advisories'} "
            f"({worst.severity} worst) — {_slack_fix(package, group)}"
        )

    # Slack truncates long messages; keep it to something a human will read.
    limit = _SLACK_HEADER_LINES + _SLACK_MAX_PACKAGES
    if len(lines) > limit:
        lines = [*lines[:limit], f">…and {len(by_package) - _SLACK_MAX_PACKAGES} more packages."]
    return lines


def _slack_fix(package: str, group: list[Finding]) -> str:
    """Say what fixes every advisory of one package: the floor to raise or add, or the upgrade."""
    targets = [target for finding in group if (target := finding.target) is not None]
    if not targets:
        return "no fix available"
    # The highest target: anything lower would leave part of the group unresolved.
    target = max(targets, key=_version_key)
    if not any(finding.blocking and finding.floor_fix for finding in group):
        return f"upgrade to `{_slack_escape(target)}`"
    if group[0].direct:
        return f"raise its floor in pyproject.toml to `{_slack_escape(target)}`"
    return f"add `{_slack_escape(f'{package}>={target}')}` to [project].dependencies"


def _advisory_link(finding: Finding) -> str:
    if finding.url.startswith("http"):
        return f"[{_md_cell(finding.id)}]({finding.url})"
    return _md_cell(finding.id)


def _fenced(headline: str, lines: list[str]) -> list[str]:
    return [headline, "", FENCE, *lines, FENCE, ""]


def _render_notices(
    errors: list[str],
    pip_audit_gaps: list[tuple[str, str]],
    exception_problems: list[str],
    *,
    blocking: bool,
) -> list[str]:
    """Render what kept the audit from being complete or the exception list from applying."""
    out: list[str] = []
    if errors:
        out.extend(
            _fenced(
                ":x: **One or more scanner reports could not be parsed.**\n\n"
                "The audit did not complete cleanly, so this report may be incomplete.",
                errors,
            )
        )
    if pip_audit_gaps:
        out.extend(
            _fenced(
                ":warning: **pip-audit did not check everything.** For the trees or packages "
                "below, an advisory that only pip-audit reports could be missing from this "
                "report. pip-audit is advisory-only, so this does not affect the gate.",
                [message for _, message in pip_audit_gaps],
            )
        )
    if exception_problems:
        verb = "blocking this build" if blocking else "reported (gate is advisory)"
        out.extend(
            _fenced(f":x: **The exception list needs attention** -- {verb}.", exception_problems)
        )
    return out


def _render_accepted(accepted: list[AuditException]) -> list[str]:
    """Render the section that lists each accepted advisory with its reason and expiry."""
    if not accepted:
        return []
    out = [
        "### Accepted advisories",
        "",
        (
            "Each matches an entry of `.github/scripts/audit_exceptions.json` for its advisory, "
            "package, installed version and Python, so it does not block. From the day after an "
            "entry expires, it accepts nothing: its advisory blocks again and the audit fails "
            "until the entry is renewed or removed."
        ),
        "",
    ]
    for entry in accepted:
        advisory = f"[{_md_cell(entry.id)}]({entry.url})" if entry.url else _md_cell(entry.id)
        trees = ", ".join(_md_cell(source) for source in entry.sources)
        out.append(
            f"- {SEVERITY_EMOJI[entry.severity]} {entry.severity} {advisory} in "
            f"`{_md_cell(entry.package)}` `{_md_cell(entry.installed)}` on Python "
            f"{_md_cell(entry.python)}, accepted until {entry.expires.isoformat()} "
            f"({_md_cell(entry.ticket)}). Found by: {trees}."
        )
        out.append(f"  Reason: {_truncate(entry.reason, 600).replace('`', chr(39))}")
    out.append("")
    return out


def _render_floors(blockers: list[Finding]) -> list[str]:
    """List the floors to raise for the blocking advisories in the lowest-version trees."""
    floors = [finding for finding in blockers if finding.floor_fix]
    if not floors:
        return []
    headline = (
        "**Floors to raise.** The lowest versions `pyproject.toml` allows include these. "
        "Dependabot's uv updates move `uv.lock` but never raise a `>=` floor, so only a "
        "floor raised or added by hand keeps them from users:"
    )
    out = [headline, ""]
    out.extend(
        f"- `{_md_cell(finding.package)}` ({_md_cell(finding.id)}): "
        f"{_truncate(str(finding.floor_fix), 600).replace('`', chr(39))}"
        for finding in floors
    )
    out.append("")
    if not all(finding.direct for finding in floors):
        out.append(
            "Raising the floor of the dependency that pulls in a transitive package (the "
            "`# via` lines of the tree in the audit artifact name it) helps only when a newer "
            "release of that dependency requires the fix; a floor of the package's own does."
        )
        out.append("")
    return out


def render(  # noqa: C901, PLR0915 - one linear pass appending each report section
    findings: list[Finding],
    errors: list[str],
    context: str,
    *,
    blocking: bool,
    pip_audit_gaps: list[tuple[str, str]] | None = None,
    accepted: list[AuditException] | None = None,
    exception_problems: list[str] | None = None,
) -> str:
    """Render the markdown PR comment body."""
    accepted = accepted or []
    out: list[str] = [MARKER, "", "## Dependency Security Audit", ""]

    if context:
        out.append(f"_Scanned: {context}_")
        out.append("")

    out.extend(
        _render_notices(errors, pip_audit_gaps or [], exception_problems or [], blocking=blocking)
    )

    if not findings:
        if not errors and accepted:
            out.append(":white_check_mark: **No advisory blocks this build.**")
            out.append("")
            out.append("Every advisory found is accepted by the exception list, as listed below.")
            out.append("")
        elif not errors:
            out.append(":white_check_mark: **No known vulnerabilities found.**")
            out.append("")
            out.append(
                "Both the resolved dependency set and the lowest versions the published "
                "specs permit are clean at HIGH and CRITICAL."
            )
        out.extend(_render_accepted(accepted))
        return "\n".join(out) + "\n"

    counts: dict[str, int] = {}
    for finding in findings:
        counts[finding.severity] = counts.get(finding.severity, 0) + 1

    blockers = [f for f in findings if f.blocking]
    severe = [f for f in findings if f.severity in BLOCKING_SEVERITIES]
    unfixable = len(severe) - len(blockers)
    if blockers:
        verb = "blocking this build" if blocking else "reported (gate is advisory)"
        noun = "advisory" if len(blockers) == 1 else "advisories"
        out.append(f":x: **{len(blockers)} fixable HIGH/CRITICAL {noun}** -- {verb}.")
        if unfixable:
            out.append("")
            out.append(
                f":warning: A further **{unfixable}** HIGH/CRITICAL have no fix available yet "
                "and do not block."
            )
    elif severe:
        # Do not say "none at HIGH or CRITICAL" here: there are some, they
        # just cannot be fixed by bumping a bound. Saying otherwise would
        # contradict the severity table printed directly below.
        out.append(
            f":warning: **{len(severe)} HIGH/CRITICAL** with no fix available yet. "
            "These do not block the build, because no version bump can resolve them -- "
            "but they are real exposure and need a decision."
        )
    else:
        out.append(
            ":warning: Advisories found, but none at HIGH or CRITICAL, so no advisory "
            "blocks this build."
        )
    out.append("")

    out.append("| Severity | Count |")
    out.append("| --- | --- |")
    out.extend(
        f"| {SEVERITY_EMOJI[severity]} {severity} | {counts[severity]} |"
        for severity in SEVERITY_ORDER
        if counts.get(severity)
    )
    out.append("")

    out.append("| Severity | Package | Installed | Fixed in | Advisory |")
    out.append("| --- | --- | --- | --- | --- |")
    out.extend(
        f"| {SEVERITY_EMOJI[finding.severity]} {finding.severity} "
        f"| `{_md_cell(finding.package)}` "
        f"| `{_md_cell(finding.installed)}` "
        f"| `{_md_cell(finding.fixed)}` "
        f"| {_advisory_link(finding)} |"
        for finding in findings
    )
    out.append("")

    out.append("<details><summary>Advisory details</summary>")
    out.append("")
    for finding in findings:
        out.append(
            f"**{finding.severity} -- {finding.id}** (`{finding.package}` {finding.installed})"
        )
        out.append("")
        out.append(f"Found by: {', '.join(sorted(finding.sources))}")
        out.append("")
        if finding.title:
            out.append(FENCE)
            out.append(_truncate(finding.title, 1200))
            out.append(FENCE)
        out.append("")
    out.append("</details>")
    out.append("")

    out.extend(_render_accepted(accepted))

    out.append("### How to fix")
    out.append("")
    out.append(
        "Raise the affected lower bound in `pyproject.toml` (`[project].dependencies`, or the "
        "pin in the `dev` or `docs` dependency group) to at least the *Fixed in* version "
        "above, then run `uv lock`. Because this package publishes open "
        "`>=` ranges, the floor is what consumers can actually install -- bumping only the "
        "resolved version does not close the hole."
    )
    out.append("")
    out.extend(_render_floors(blockers))
    out.append(
        "This audit resolves without the 7-day publish-age cooldown (`exclude-newer`) in "
        "`[tool.uv]`, but `uv lock` applies it. If `uv lock` says the fixed version was "
        "filtered by `exclude-newer`, add `exclude-newer-package = { <package> = false }` "
        "under `[tool.uv]` in `pyproject.toml`, run `uv lock` and commit both files. Once "
        "the release is 7 days old, remove the entry and run `uv lock` again."
    )
    out.append("")
    out.append(
        "An advisory with no fix available does not block the build -- it is reported "
        "here so it can be tracked, but no version bump can resolve it. Trivy's "
        "configuration and suppression files are deliberately not read: the scan runs "
        "with `--config /dev/null --ignorefile /dev/null` and no `TRIVY_*` variable, so "
        "nothing can disappear from this report silently."
    )
    out.append("")
    out.append(
        "When no fixed version installs on a supported Python, an entry in "
        "`.github/scripts/audit_exceptions.json` can accept the advisory for that package "
        "version on that Python, with a reason, a ticket and an expiry date "
        '(CONTRIBUTING.md, "Dependencies"). Accepted advisories are listed in every report.'
    )

    return "\n".join(out) + "\n"


def load_trivy(specs: list[str]) -> tuple[list[tuple[str, list[Finding]]], list[str]]:
    """Read LABEL=PATH Trivy reports into (label, findings) pairs and the read errors."""
    reports: list[tuple[str, list[Finding]]] = []
    errors: list[str] = []
    for spec in specs:
        label, path = _split_spec(spec, "trivy")
        doc, err = _load(path, label)
        if err:
            errors.append(err)
        elif trivy_scanned_nothing(doc):
            errors.append(
                f"{label}: the report contains no scanned package file. Trivy exits 0 when it "
                "recognises nothing to scan, so this is an empty scan, not a clean one."
            )
        reports.append((label, parse_trivy(doc, source=label)))
    return reports, errors


def gate(
    findings: list[Finding],
    accepted: list[AuditException],
    errors: list[str],
    problems: list[str],
    *,
    exceptions_usable: bool,
) -> int:
    """Print what decides the gate to stderr and return its exit status."""
    blockers = [f for f in findings if f.blocking]
    for finding in blockers:
        print(
            f"{finding.severity} {finding.id} {finding.package} "
            f"{finding.installed} -> {finding.fixed}",
            file=sys.stderr,
        )
        if finding.floor_fix:
            print(
                f"  The lowest versions pyproject.toml allows include it. {finding.floor_fix}",
                file=sys.stderr,
            )
        elif finding.ceiling_pythons:
            print(
                f"  The newest versions the ranges allow on Python "
                f"{' and '.join(finding.ceiling_pythons)} include it too, so its fix does not "
                "install within them there. Lift the cap that holds it back or, if no fixed "
                f"version installs on that Python, accept it in {EXCEPTIONS_PATH} "
                '(CONTRIBUTING.md, "Dependencies").',
                file=sys.stderr,
            )
    for entry in accepted:
        print(
            f"accepted: {entry.severity} {entry.describe()} until "
            f"{entry.expires.isoformat()} ({entry.ticket})",
            file=sys.stderr,
        )
    if not exceptions_usable:
        return 2
    if errors:
        print("refusing to pass: a scanner report could not be parsed", file=sys.stderr)
        return 1
    return 1 if blockers or problems else 0


def main() -> int:
    """Parse the scanner reports and print the requested output; return the exit status."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "trivy_json",
        nargs="+",
        help=(
            "Trivy JSON report(s). Accepts LABEL=PATH to tag findings with the "
            "dependency tree they came from (e.g. floor=/tmp/floor.json), which is "
            "how one comment can cover both the resolved set and the lowest "
            "versions the published specs permit."
        ),
    )
    parser.add_argument(
        "--pip-audit",
        dest="pip_audit_json",
        action="append",
        default=[],
        help=(
            "pip-audit JSON report, as LABEL=PATH like the Trivy reports. "
            "Repeat it once per dependency tree."
        ),
    )
    parser.add_argument("--context", default="", help="human label for what was scanned")
    parser.add_argument(
        "--annotations",
        action="store_true",
        help="emit ::error:: workflow commands for HIGH/CRITICAL instead of markdown",
    )
    parser.add_argument(
        "--blocking",
        action="store_true",
        help="word the report as gating the build rather than advisory",
    )
    parser.add_argument(
        "--slack",
        action="store_true",
        help="emit a single-line Slack message body carrying the findings",
    )
    parser.add_argument(
        "--run-url", default="", help="workflow run URL to link from the Slack message"
    )
    parser.add_argument(
        "--repo", default="permit-python", help="repository name for the Slack message"
    )
    parser.add_argument(
        "--exceptions",
        default=str(EXCEPTIONS_FILE),
        help="the exception list to apply (default: audit_exceptions.json next to this script)",
    )
    parser.add_argument(
        "--gate",
        action="store_true",
        help=(
            "exit 1 if any fixable HIGH/CRITICAL advisory is present, a scanner report "
            "cannot be read, or an exception has expired or matches nothing, and 2 if the "
            "exception list cannot be used; the reasons go to stderr. Keeps the pass/fail "
            "decision in the same unit-tested place as the report, so the comment and the "
            "check can never disagree."
        ),
    )
    args = parser.parse_args()

    reports, errors = load_trivy(args.trivy_json)
    trivy_trees = {tree for label, _ in reports if (tree := tree_of(label)) is not None}

    # pip-audit gaps are never errors. pip-audit is advisory-only and never
    # gates, so letting it fail the gate closed would mean an unrelated
    # pip-audit outage blocks every PR and release. They are rendered instead,
    # in the markdown and the Slack message alike.
    pip_audit_gaps: list[tuple[str, str]] = []
    for spec in args.pip_audit_json:
        pip_findings, gaps = load_pip_audit(spec)
        reports.append((_split_spec(spec, "pip-audit")[0], pip_findings))
        pip_audit_gaps.extend(gaps)

    # An exception list that cannot be used accepts nothing, so every finding counts.
    exceptions, exceptions_error = load_exceptions(Path(args.exceptions))
    today = datetime.now(tz=UTC).date()
    findings = merge(apply_exceptions(reports, exceptions, today))
    accepted = [entry for entry in exceptions if entry.findings]
    problems = exception_problems(exceptions, trivy_trees, today)
    if exceptions_error:
        problems.insert(0, f"The exception list accepts nothing: {exceptions_error}")

    for err in errors:
        print(err, file=sys.stderr)
    for _, message in pip_audit_gaps:
        print(message, file=sys.stderr)
    for problem in problems:
        print(problem, file=sys.stderr)

    if args.slack:
        print(
            render_slack(
                findings,
                errors,
                args.run_url,
                args.repo,
                pip_audit_gaps=pip_audit_gaps,
                accepted=accepted,
                exception_problems=problems,
            )
        )
        return 0

    if args.gate:
        return gate(findings, accepted, errors, problems, exceptions_usable=not exceptions_error)

    if args.annotations:
        rendered = "\n".join(
            part
            for part in (
                render_annotations(findings),
                render_exception_annotations(accepted, problems),
            )
            if part
        )
        if rendered:
            print(rendered)
        return 0

    sys.stdout.write(
        render(
            findings,
            errors,
            args.context,
            blocking=args.blocking,
            pip_audit_gaps=pip_audit_gaps,
            accepted=accepted,
            exception_problems=problems,
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
