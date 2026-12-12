"""Fail a test run that skipped a test without a ticket.

Reads the JUnit XML report that pytest writes with ``--junitxml``. A skipped test (an
xfail counts as one) passes when its reason names a Linear ticket, such as PER-123, or
when an entry of the allowlist names the test and a ticket. With ``--no-skips``, every
skipped test fails, allowlisted or not.

A module pytest skips as it collects it (``pytest.skip(..., allow_module_level=True)``,
``pytest.importorskip``) is one test case in the report, with the module as its name and
no ``classname``. Its message is "collection skipped" and its reason is in the element's
text, so the check looks for the ticket in both. Only an allowlist entry for that module
covers it.

An allowlist entry names a module (``tests.test_cloud_pdp_e2e``) or one test function in
it, with any parameters (``tests.test_fix_logging::test_the_pure_python_parser_is_in_use``),
in the dotted form of the report's ``classname``. Each entry needs a reason and a ticket:
the ticket that explains the skip, or that the test waits for. Its module must exist. An
entry that matches no skip in a run is not an error: the jobs skip different tests (the
cloud PDP module runs in one leg only), and a run without the e2e tests skips none of
theirs.

Exit codes:

* 0: every skipped test has a ticket (with ``--no-skips``: no test was skipped).
* 1: a test was skipped without a ticket, any test was skipped under ``--no-skips``, or
  the report holds no test.
* 2: the report or the allowlist cannot be read or used.

Usage::

    python .github/scripts/check_skipped_tests.py junit.xml
        --allowlist .github/scripts/skipped_tests_allowlist.json [--summary PATH] [--no-skips]
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path

TICKET = re.compile(r"\b(?:PER|RDA)-[0-9]+\b")
ENTRY_KEYS = {"test", "ticket", "reason"}


class UnusableInputError(Exception):
    """The report or the allowlist cannot be read or used. Maps to exit code 2."""


@dataclass(frozen=True)
class Skipped:
    """A skipped test from the report: its ``<skipped>`` element's message and text."""

    classname: str
    name: str
    message: str
    text: str

    @property
    def module_skip(self) -> bool:
        """Whether pytest skipped a whole module as it collected it; ``name`` is the module."""
        return not self.classname

    @property
    def test(self) -> str:
        """The test's id: ``classname::name``, or the module of a module skip."""
        return self.name if self.module_skip else f"{self.classname}::{self.name}"

    @property
    def reason(self) -> str:
        """Why it was skipped: the message, or the text that holds a module skip's reason."""
        if self.module_skip:
            return self.text or self.message
        return self.message or self.text


@dataclass(frozen=True)
class Entry:
    """An allowlist entry: a module or a test function, why it skips, and a ticket.

    The ticket explains the skip, or is the one the test waits for.
    """

    test: str
    ticket: str
    reason: str

    def matches(self, skipped: Skipped) -> bool:
        """Whether the entry covers the skipped test."""
        module, separator, function = self.test.partition("::")
        if skipped.module_skip:
            return not separator and skipped.name == module
        if not separator:
            return skipped.classname == module or skipped.classname.startswith(f"{module}.")
        return skipped.classname == module and skipped.name.split("[", 1)[0] == function


@dataclass(frozen=True)
class Verdict:
    """A skipped test and the ticket that covers it, if any."""

    skipped: Skipped
    ticket: str | None
    source: str


def load_report(path: Path) -> tuple[int, list[Skipped]]:
    """Return the number of tests in a JUnit XML report and those it skipped.

    Raises:
        UnusableInputError: The report cannot be read or is not a JUnit XML report.
    """
    try:
        root = ET.parse(path).getroot()  # noqa: S314 - this job's own pytest wrote it
    except (OSError, ET.ParseError) as error:
        message = f"cannot read the test report {path}: {error}"
        raise UnusableInputError(message) from error
    if root.tag not in {"testsuites", "testsuite"}:
        message = f"{path} is not a JUnit XML report: its root element is <{root.tag}>"
        raise UnusableInputError(message)
    cases = root.iter("testcase")
    total = 0
    skipped: list[Skipped] = []
    for case in cases:
        total += 1
        marker = case.find("skipped")
        if marker is not None:
            message = marker.get("message", "")
            text = (marker.text or "").strip()
            skipped.append(Skipped(case.get("classname", ""), case.get("name", ""), message, text))
    return total, skipped


def load_allowlist(path: Path, root: Path) -> list[Entry]:
    """Read and check the allowlist.

    Raises:
        UnusableInputError: The file cannot be read, or an entry is malformed, has no
            ticket, names a module that does not exist, or repeats another entry.
    """
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        message = f"cannot read the allowlist {path}: {error}"
        raise UnusableInputError(message) from error
    if not isinstance(document, dict) or set(document) != {"skips"}:
        message = f'{path} must be an object with one key, "skips"'
        raise UnusableInputError(message)
    raw_entries = document["skips"]
    if not isinstance(raw_entries, list):
        message = f'"skips" in {path} must be a list'
        raise UnusableInputError(message)
    entries: list[Entry] = []
    for index, raw in enumerate(raw_entries):
        where = f"{path}: skips[{index}]"
        if not isinstance(raw, dict) or set(raw) != ENTRY_KEYS:
            message = f"{where} must have exactly the keys {sorted(ENTRY_KEYS)}"
            raise UnusableInputError(message)
        if not all(isinstance(raw[key], str) and raw[key].strip() for key in ENTRY_KEYS):
            message = f"{where}: every value must be a non-empty string"
            raise UnusableInputError(message)
        entry = Entry(raw["test"], raw["ticket"], raw["reason"])
        if not TICKET.fullmatch(entry.ticket):
            message = f"{where}: {entry.ticket!r} is not a ticket id such as PER-123"
            raise UnusableInputError(message)
        if not module_exists(entry.test.partition("::")[0], root):
            message = f"{where}: {entry.test!r} names no test module under {root}"
            raise UnusableInputError(message)
        if entry.test in {e.test for e in entries}:
            message = f"{where}: {entry.test!r} is listed twice"
            raise UnusableInputError(message)
        entries.append(entry)
    return entries


def module_exists(dotted: str, root: Path) -> bool:
    """Whether a dotted classname, or a prefix of it, names a Python file under root."""
    parts = dotted.split(".")
    if not all(parts):
        return False
    return any(
        root.joinpath(*parts[:end]).with_suffix(".py").is_file() for end in range(1, len(parts) + 1)
    )


def judge(skipped: list[Skipped], entries: list[Entry]) -> list[Verdict]:
    """Find the ticket that covers each skipped test: its skip's first, else an entry's."""
    verdicts: list[Verdict] = []
    for skip in skipped:
        named = TICKET.search(skip.message) or TICKET.search(skip.text)
        if named:
            verdicts.append(Verdict(skip, named[0], "reason"))
            continue
        entry = next((e for e in entries if e.matches(skip)), None)
        if entry:
            verdicts.append(Verdict(skip, entry.ticket, "allowlist"))
        else:
            verdicts.append(Verdict(skip, None, ""))
    return verdicts


def escape_command(text: str) -> str:
    """Escape text for the message of a GitHub workflow command."""
    return text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def cell(text: str) -> str:
    """Text for one cell of a Markdown table."""
    return " ".join(text.split()).replace("|", "\\|")


def render(total: int, verdicts: list[Verdict], *, no_skips: bool) -> str:
    """The job summary: what was skipped and the ticket for each."""
    lines = [f"### Skipped tests: {len(verdicts)} of {total}", ""]
    if no_skips:
        lines.append("This run must run every test.")
        lines.append("")
    if verdicts:
        lines.extend(["| Test | Ticket | Reason |", "| --- | --- | --- |"])
        lines.extend(
            f"| `{cell(v.skipped.test)}` | {v.ticket or '**none**'} | {cell(v.skipped.reason)} |"
            for v in verdicts
        )
        lines.append("")
    return "\n".join(lines)


def check(args: argparse.Namespace) -> int:
    """Run the check and return its exit code.

    Raises:
        UnusableInputError: The report or the allowlist cannot be read or used.
    """
    total, skipped = load_report(args.report)
    entries = load_allowlist(args.allowlist, args.root) if args.allowlist else []
    verdicts = judge(skipped, entries)
    if args.summary:
        with args.summary.open("a", encoding="utf-8") as summary:
            summary.write(render(total, verdicts, no_skips=args.no_skips) + "\n")
    for verdict in verdicts:
        found = f"{verdict.ticket} (from the {verdict.source})" if verdict.ticket else "no ticket"
        # On one line, so a reason cannot start a line that runs as a workflow command.
        line = " ".join(f"{verdict.skipped.test}: {found}: {verdict.skipped.reason}".split())
        print(f"skipped: {line}")
    if total == 0:
        print("::error title=No tests ran::The test report holds no test.")
        return 1
    if args.no_skips:
        if skipped:
            print(
                f"::error title=Skipped tests::{len(skipped)} of {total} tests were skipped;"
                " this run must run them all."
            )
            return 1
        print(f"All {total} tests ran.")
        return 0
    missing = [v for v in verdicts if v.ticket is None]
    for verdict in missing:
        message = escape_command(f"{verdict.skipped.test}: {verdict.skipped.reason}")
        print(f"::error title=Skipped test without a ticket::{message}")
    if missing:
        print(
            f"{len(missing)} skipped test(s) name no ticket. Put the ticket in the skip"
            " reason, or add an entry with one to the allowlist."
        )
        return 1
    print(f"{total} tests, {len(skipped)} skipped, each with a ticket.")
    return 0


def parse_args(argv: list[str]) -> argparse.Namespace:
    """Parse the command line."""
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n", 1)[0])
    parser.add_argument("report", type=Path, help="the JUnit XML report pytest wrote")
    parser.add_argument("--allowlist", type=Path, help="the allowlist of skips with tickets")
    parser.add_argument(
        "--root", type=Path, default=Path(), help="where the allowlist's modules are"
    )
    parser.add_argument("--summary", type=Path, help="append the Markdown summary here")
    parser.add_argument("--no-skips", action="store_true", help="fail on any skipped test")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """Entry point."""
    args = parse_args(sys.argv[1:] if argv is None else argv)
    try:
        return check(args)
    except UnusableInputError as error:
        print(f"::error title=Skipped-test check did not run::{escape_command(str(error))}")
        return 2


if __name__ == "__main__":
    sys.exit(main())
