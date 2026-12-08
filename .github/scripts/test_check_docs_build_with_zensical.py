"""The docs build gate, check_docs_build.py, on real Zensical builds.

test_check_docs_build.py runs the gate on fake builds, so it cannot tell whether the installed
Zensical still lets the gate see what it fails on: Griffe's and mkdocstrings' records reaching
the logging handler the gate runs Zensical under, Zensical's diagnostics in the format the gate
reads, and pages with the relative links the gate checks. Zensical is alpha, and a release that
changed any of these would leave the gate passing every build, the broken ones included. These
tests build a one-page site with the installed Zensical and mkdocs.yml's theme, Markdown
extensions, plugins and link validation, and check that the gate passes it as it is and fails
it on each planted problem.

They need the docs group, which installs on Python 3.11 and later, and yq (mikefarah v4),
which reads mkdocs.yml. Without zensical they fail rather than skip. test.yml's docs job runs
them after it builds the site:

uv run --locked --group docs pytest -c .github/scripts/pytest.ini \
    .github/scripts/test_check_docs_build_with_zensical.py
"""

from __future__ import annotations

import importlib.util
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

SCRIPT = Path(__file__).parent / "check_docs_build.py"
REPO_ROOT = Path(__file__).resolve().parents[2]
RUN_WITH_ZENSICAL = (
    "uv run --locked --group docs pytest -c .github/scripts/pytest.ini "
    ".github/scripts/test_check_docs_build_with_zensical.py"
)

MODULE = '''"""The module the page documents."""


def greet(name: str) -> str:
    """Greet someone.

    Args:
        name: Who to greet.{argument}

    Returns:
        The greeting.{link}
    """
    return "Hello, " + name
'''
PAGE = "# Canary\n\n{link}\n\n::: canary\n"


def site_config() -> dict[str, Any]:
    """mkdocs.yml's theme, Markdown extensions, plugins and validation, for one page."""
    yq = shutil.which("yq")
    if yq is None:
        pytest.fail("yq is not on PATH; these tests read mkdocs.yml with it")
    completed = subprocess.run(  # noqa: S603 - yq reads this repository's mkdocs.yml
        [yq, "-o=json", ".", str(REPO_ROOT / "mkdocs.yml")],
        capture_output=True,
        text=True,
        check=True,
    )
    repo: dict[str, Any] = json.loads(completed.stdout)
    plugins: list[Any] = []
    for plugin in repo["plugins"]:
        if isinstance(plugin, dict) and "llmstxt" in plugin:
            sections = {"Pages": ["index.md"]}
            plugins.append({"llmstxt": {**plugin["llmstxt"], "sections": sections}})
        elif isinstance(plugin, dict) and "mkdocstrings" in plugin:
            python = plugin["mkdocstrings"]["handlers"]["python"]
            options = python["options"]
            # Relative to the repository, where the site's build runs.
            extensions = [str(REPO_ROOT / path) for path in options.get("extensions", [])]
            options = {**options, "extensions": extensions}
            plugins.append(
                {"mkdocstrings": {"handlers": {"python": {**python, "options": options}}}}
            )
        else:
            plugins.append(plugin)
    return {
        "site_name": "Docs build gate canary",
        "site_url": "https://example.com/",
        "site_dir": "site",
        "nav": [{"Home": "index.md"}],
        "theme": repo["theme"],
        "markdown_extensions": repo["markdown_extensions"],
        "plugins": plugins,
        "validation": repo["validation"],
    }


def build(
    tmp_path: Path, *, argument: str = "", docstring_link: str = "", page_link: str = ""
) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    """Build the one-page site through the gate; return the run and the verdict's lines."""
    if importlib.util.find_spec("zensical") is None:
        pytest.fail(f"zensical is not installed for {sys.executable}; run {RUN_WITH_ZENSICAL}")
    # JSON is YAML, so Zensical reads it as mkdocs.yml.
    (tmp_path / "mkdocs.yml").write_text(json.dumps(site_config()), encoding="utf-8")
    (tmp_path / "canary.py").write_text(
        MODULE.format(argument=argument, link=docstring_link), encoding="utf-8"
    )
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "index.md").write_text(PAGE.format(link=page_link), encoding="utf-8")
    completed = subprocess.run(  # noqa: S603 - the interpreter runs the gate under test
        [sys.executable, str(SCRIPT)],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
        timeout=600,
    )
    lines = completed.stdout.splitlines()
    starts = [index for index, line in enumerate(lines) if line.startswith("Docs build gate:")]
    assert starts, completed.stdout + completed.stderr
    return completed, [line.strip() for line in lines[starts[-1] :]]


def test_the_gate_passes_the_site_as_it_is(tmp_path: Path) -> None:
    completed, verdict = build(tmp_path)

    assert completed.returncode == 0, completed.stdout
    assert verdict[0].startswith("Docs build gate: passed."), verdict


def test_the_gate_fails_a_griffe_warning_in_a_build_zensical_passes(tmp_path: Path) -> None:
    completed, verdict = build(
        tmp_path, argument="\n        nosuch: A parameter the function does not have."
    )

    assert completed.returncode == 1, completed.stdout
    assert not any(line.startswith("The build exited with status") for line in verdict), verdict
    griffe = [
        line
        for line in verdict
        if line.startswith("WARNING:")
        and "griffe" in line
        and "Parameter 'nosuch' does not appear in the function signature" in line
    ]
    assert griffe, verdict


def test_the_gate_fails_a_link_to_a_missing_anchor_and_names_its_place(tmp_path: Path) -> None:
    completed, verdict = build(tmp_path, page_link="[Nowhere](#nowhere)")

    assert completed.returncode == 1, completed.stdout
    located = [line for line in verdict if re.match(r"index\.md:\d+:\d+: Warning: ", line)]
    assert located, verdict


def test_the_gate_fails_a_broken_link_in_a_docstring(tmp_path: Path) -> None:
    completed, verdict = build(tmp_path, docstring_link=" See [elsewhere](elsewhere/).")

    assert completed.returncode == 1, completed.stdout
    assert "index.html: elsewhere/: elsewhere/index.html does not exist" in verdict, verdict
