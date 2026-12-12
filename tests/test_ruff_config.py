"""ruff's ban on pydantic's validate_call and TypeAdapter, run on planted imports.

What pydantic raises from these two holds the values it refused; ``validated_call`` and
``parse_as`` in permit/api/model_base.py raise the error without them. ruff's banned-api rule,
TID251, matches the qualified name a use resolves to, so these tests feed ruff each way to
reach the two, from the package and from the module that defines each, with this
repository's pyproject.toml.
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
VALIDATE_CALL = "Use permit.api.model_base.validated_call"
TYPE_ADAPTER = "Use permit.api.model_base.parse_as"
# Each use, by name, with the start of the reason ruff gives for banning it.
USES: dict[str, tuple[str, str]] = {
    "validate_call": ("from pydantic import validate_call\n", VALIDATE_CALL),
    "validate_call from its module": (
        "from pydantic.validate_call_decorator import validate_call\n",
        VALIDATE_CALL,
    ),
    "pydantic.validate_call": ("import pydantic\n\npydantic.validate_call()\n", VALIDATE_CALL),
    "TypeAdapter": ("from pydantic import TypeAdapter\n", TYPE_ADAPTER),
    "TypeAdapter from its module": (
        "from pydantic.type_adapter import TypeAdapter\n",
        TYPE_ADAPTER,
    ),
    "pydantic.type_adapter.TypeAdapter": (
        "import pydantic.type_adapter\n\npydantic.type_adapter.TypeAdapter(int)\n",
        TYPE_ADAPTER,
    ),
}


def run_ruff(source: str, file_name: str) -> subprocess.CompletedProcess[str]:
    """Run ``ruff check`` with TID251 alone on ``source``, read as the file ``file_name``."""
    env = {name: value for name, value in os.environ.items() if not name.startswith("RUFF")}
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "ruff",
            "check",
            "--no-cache",
            "--select",
            "TID251",
            "--output-format",
            "concise",
            "--stdin-filename",
            file_name,
            "-",
        ],
        input=source,
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.parametrize("use", USES)
def test_the_sdk_may_not_use_it(use: str) -> None:
    source, replacement = USES[use]

    result = run_ruff(source, "permit/planted.py")

    assert result.returncode == 1, result.stdout + result.stderr
    assert "TID251" in result.stdout
    assert replacement in result.stdout


@pytest.mark.parametrize("use", USES)
def test_model_base_may_wrap_it(use: str) -> None:
    source, _ = USES[use]

    result = run_ruff(source, "permit/api/model_base.py")

    assert result.returncode == 0, result.stdout + result.stderr
