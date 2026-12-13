"""CONTRIBUTING.md's Setup lists, one tool at a time, the checks the prek hooks run.

A contributor who runs those commands instead of `prek run` should check what the hooks
check: the same tools, on the same files. The hooks' options that only change how a tool
runs, such as ruff's `--fix`, are left out of the comparison.

Its offline tests section gives the commands that record permit 3.2.0's requests for the wire
test, as scripts/record_wire_compat.py does.
"""

import ast
import re
import shlex
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]


def without_options(command: str) -> tuple[str, ...]:
    return tuple(word for word in shlex.split(command) if not word.startswith("--"))


def hook_commands() -> set[tuple[str, ...]]:
    config = (REPO_ROOT / ".pre-commit-config.yaml").read_text()
    entries = re.findall(r"^\s+entry: uv run --locked (.+)$", config, re.MULTILINE)
    assert entries, ".pre-commit-config.yaml has no `uv run --locked` hook"
    return {without_options(entry) for entry in entries}


def setup_commands() -> set[tuple[str, ...]]:
    contributing = (REPO_ROOT / "CONTRIBUTING.md").read_text()
    block = re.search(
        r"^The same checks one tool at a time:\n\n```sh\n(.*?)```",
        contributing,
        re.MULTILINE | re.DOTALL,
    )
    assert block, "CONTRIBUTING.md's Setup has no one-tool-at-a-time block"
    commands = [line.split("#", 1)[0].strip() for line in block.group(1).splitlines()]
    return {without_options(command.removeprefix("uv run ")) for command in commands if command}


def test_setup_runs_each_check_a_prek_hook_runs() -> None:
    assert setup_commands() == hook_commands()


def sh_block_after(text: str, marker: str) -> str:
    block = re.search(re.escape(marker) + r".*?```sh\n(.*?)```", text, re.DOTALL)
    assert block, f"no sh block after {marker!r}"
    return block.group(1)


def test_the_wire_record_commands_are_the_ones_the_recorder_gives() -> None:
    script = (REPO_ROOT / "scripts" / "record_wire_compat.py").read_text()
    docstring = ast.get_docstring(ast.parse(script))
    assert docstring
    contributing = (REPO_ROOT / "CONTRIBUTING.md").read_text()

    from_script = sh_block_after(docstring, "record with permit 3.2.0 from PyPI")
    from_contributing = sh_block_after(contributing, "`scripts/record_wire_compat.py` and permit")
    assert from_contributing == from_script
