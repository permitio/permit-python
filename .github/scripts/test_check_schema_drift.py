"""Contract tests for check_schema_drift.py.

These pin what the workflow relies on: which differences fail and which are only
reported, that the allowlist suppresses exactly what it records and nothing else,
that a run which could not compare exits 2 instead of passing, and that the
generator the script runs is the one scripts/generate_models.sh runs. No network
and no generator: each test compares small model modules written as source text.
The `report=` line the script writes to GITHUB_OUTPUT is what the Slack message reads;
the tests check that the script writes the examples in testdata/schema-drift-report. The
last tests read schema-drift.yml with yq (mikefarah v4) and check that its notify job hands
that line to the message, with every count of it.

Run with:
uv run --only-dev pytest -c .github/scripts/pytest.ini .github/scripts/test_check_schema_drift.py
"""

from __future__ import annotations

import http.client
import io
import json
import re
import shlex
import shutil
import subprocess
import sys
import textwrap
import time
import urllib.error
import urllib.request
from email.message import Message
from pathlib import Path
from typing import Any

import pytest

SCRIPT = Path(__file__).parent / "check_schema_drift.py"
REPO_ROOT = Path(__file__).resolve().parents[2]

sys.path.insert(0, str(Path(__file__).parent))

from check_schema_drift import (  # noqa: E402 - importable only once sys.path has its directory
    GENERATOR_EXCLUDE_NEWER,
    GENERATOR_FLAGS,
    GENERATOR_PACKAGE,
    GENERATOR_PYTHON,
    DriftError,
    apply_allowlist,
    compare,
    fetch_spec,
    load_allowlist,
    main,
    parse_models,
    render,
)

HEADER = """\
from __future__ import annotations
from enum import Enum
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, ConfigDict, Field, RootModel, constr
from permit.api.model_base import PermitBaseModel
"""

BASE_MODELS = """\
class Color(str, Enum):
    red = 'red'
    blue = 'blue'


class UserRead(PermitBaseModel):
    model_config = ConfigDict(
        extra='allow',
    )
    key: str = Field(..., title='Key')
    email: Optional[str] = Field(default=None, title='Email')
    color: Optional[Color] = Field(default='red', title='Color')
    source: str = Field(default=None, alias='from', title='From')
"""


def module(body: str = BASE_MODELS) -> str:
    return HEADER + "\n\n" + textwrap.dedent(body)


def differences(sdk: str, spec: str) -> dict[str, tuple[str, str]]:
    found = compare(parse_models(sdk, "sdk"), parse_models(spec, "spec"))
    return {d.id: (d.sdk, d.spec) for d in found}


def cli(*args: str | Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 - runs the script under test with this interpreter
        [sys.executable, str(SCRIPT), *map(str, args)], capture_output=True, text=True, check=False
    )


def run(
    tmp_path: Path,
    sdk: str,
    spec: str,
    entries: list[dict[str, str]] | None = None,
    *extra: str,
) -> subprocess.CompletedProcess[str]:
    sdk_path = tmp_path / "models.py"
    spec_path = tmp_path / "generated.py"
    allowlist = tmp_path / "allowlist.json"
    sdk_path.write_text(sdk)
    spec_path.write_text(spec)
    allowlist.write_text(json.dumps({"entries": entries or []}))
    return cli("--models", sdk_path, "--generated", spec_path, "--allowlist", allowlist, *extra)


# --- CLI contract -------------------------------------------------------------


def test_identical_modules_pass(tmp_path: Path) -> None:
    result = run(tmp_path, module(), module())
    assert result.returncode == 0, result.stderr
    assert "matches the API schema" in result.stdout


def test_failing_drift_exits_1_and_names_it(tmp_path: Path) -> None:
    spec = module().replace(
        "key: str = Field(..., title='Key')", "key: int = Field(..., title='Key')"
    )
    result = run(tmp_path, module(), spec)
    assert result.returncode == 1
    assert "field_type_changed:UserRead.key" in result.stdout
    assert "field_type_changed:UserRead.key" in result.stderr


def test_informational_drift_does_not_fail(tmp_path: Path) -> None:
    spec = module() + "\n\nclass NewThing(BaseModel):\n    name: str\n"
    result = run(tmp_path, module(), spec)
    assert result.returncode == 0
    assert "class_added:NewThing" in result.stdout


# The results the Slack message reads, as the script writes them.
REPORT_TESTDATA = Path(__file__).parent / "testdata" / "schema-drift-report"


def reports(output: Path) -> list[dict[str, Any]]:
    """Each `report=` line in a GITHUB_OUTPUT file, as JSON; the last one is the output."""
    lines = output.read_text(encoding="utf-8").splitlines()
    assert all(line.startswith("report=") for line in lines), lines
    return [json.loads(line.removeprefix("report=")) for line in lines]


def example(name: str) -> dict[str, Any]:
    loaded: dict[str, Any] = json.loads((REPORT_TESTDATA / f"{name}.json").read_text())
    return loaded


def test_github_output_carries_a_pass_with_its_counts(tmp_path: Path) -> None:
    output = tmp_path / "github_output"
    spec = int_key_spec() + "\n\nclass NewThing(BaseModel):\n    name: str\n"
    allowlist = [entry("field_type_changed:UserRead.key", "str", "int")]
    result = run(tmp_path, module(), spec, allowlist, "--github-output", str(output))
    assert result.returncode == 0, result.stderr
    assert reports(output) == [example("pass")]
    assert example("pass") == {
        "result": "pass",
        "exit_code": 0,
        "failing": 0,
        "informational": 1,
        "stale": 0,
        "allowlisted": 1,
    }


def test_github_output_carries_drift_with_its_counts(tmp_path: Path) -> None:
    output = tmp_path / "github_output"
    spec = (
        module().replace("    blue = 'blue'\n", "")
        + "\n\nclass NewThing(BaseModel):\n    name: str\n"
    )
    stale = [entry("field_type_changed:UserRead.email", "str", "int")]
    result = run(tmp_path, module(), spec, stale, "--github-output", str(output))
    assert result.returncode == 1
    assert reports(output) == [example("fail")]
    assert example("fail") == {
        "result": "fail",
        "exit_code": 1,
        "failing": 1,
        "informational": 1,
        "stale": 1,
        "allowlisted": 0,
    }


def test_github_output_says_why_the_check_did_not_run(tmp_path: Path) -> None:
    output = tmp_path / "github_output"
    result = run(tmp_path, "class Broken(:\n", module(), None, "--github-output", str(output))
    assert result.returncode == 2
    (report,) = reports(output)
    assert report == {"result": "did-not-run", "exit_code": 2, "reason": report["reason"]}
    assert "does not parse" in report["reason"]


def test_a_schema_download_answering_500_writes_why_the_check_did_not_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sleeps: list[float]
) -> None:
    # The example of a run that could not fetch the schema. The stand-in answers every
    # attempt with HTTP 500, as the API does when it is down.
    def answer_500() -> urllib.error.HTTPError:
        return urllib.error.HTTPError(
            "https://api.permit.io/v2/openapi.json", 500, "Internal Server Error", Message(), None
        )

    answers = [answer_500() for _ in range(3)]
    urlopen = FlakyUrlopen(list(answers))
    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    models, allowlist = tmp_path / "models.py", tmp_path / "allowlist.json"
    models.write_text(module())
    allowlist.write_text('{"entries": []}')
    output, summary = tmp_path / "github_output", tmp_path / "summary.md"

    code = main(
        [
            "--models",
            str(models),
            "--allowlist",
            str(allowlist),
            "--summary",
            str(summary),
            "--github-output",
            str(output),
        ]
    )

    for answer in answers:
        answer.close()
    assert code == 2
    assert len(urlopen.requests) == 3
    assert sleeps == [5, 10]
    assert reports(output) == [example("did-not-run")]
    assert "HTTP Error 500" in example("did-not-run")["reason"]
    assert "The check did not run" in summary.read_text()


def test_summary_is_written_to_the_given_file_not_stdout(tmp_path: Path) -> None:
    summary = tmp_path / "summary.md"
    result = run(tmp_path, module(), module(), None, "--summary", str(summary))
    assert result.returncode == 0
    assert result.stdout == ""
    assert summary.read_text().startswith("## API schema drift")


def test_unparsable_models_exit_2_and_never_read_as_clean(tmp_path: Path) -> None:
    result = run(tmp_path, "class Broken(:\n", module())
    assert result.returncode == 2
    assert "did not run" in result.stdout
    assert "matches the API schema" not in result.stdout


def test_missing_generated_file_exits_2(tmp_path: Path) -> None:
    allowlist = tmp_path / "allowlist.json"
    allowlist.write_text('{"entries": []}')
    models = tmp_path / "models.py"
    models.write_text(module())
    result = cli(
        "--models", models, "--generated", tmp_path / "absent.py", "--allowlist", allowlist
    )
    assert result.returncode == 2


def test_spec_that_is_not_json_exits_2_before_generating(tmp_path: Path) -> None:
    spec = tmp_path / "openapi.json"
    spec.write_text("<html>not a schema</html>")
    allowlist = tmp_path / "allowlist.json"
    allowlist.write_text('{"entries": []}')
    models = tmp_path / "models.py"
    models.write_text(module())
    result = cli("--models", models, "--spec", spec, "--allowlist", allowlist)
    assert result.returncode == 2
    assert "not valid JSON" in result.stderr


def test_an_unexpected_error_exits_2_not_1(tmp_path: Path) -> None:
    # A models file that is not UTF-8 raises UnicodeDecodeError, not DriftError. Exit 1
    # would read as drift with nothing listed.
    summary = tmp_path / "summary.md"
    run(tmp_path, module(), module())
    (tmp_path / "models.py").write_bytes(b"\xff\xfe not utf-8")
    result = cli(
        "--models",
        tmp_path / "models.py",
        "--generated",
        tmp_path / "generated.py",
        "--allowlist",
        tmp_path / "allowlist.json",
        "--summary",
        summary,
    )
    assert result.returncode == 2
    assert "Traceback" in result.stderr
    assert "UnicodeDecodeError" in result.stderr
    assert "The check did not run" in summary.read_text()
    assert "UnicodeDecodeError" in summary.read_text()


def test_an_output_file_that_cannot_be_written_exits_2_and_leaves_no_clean_report(
    tmp_path: Path,
) -> None:
    # An error writing the reports after the comparison must exit 2, and the summary
    # must not say the models match.
    summary = tmp_path / "summary.md"
    counts = tmp_path / "absent" / "github_output"
    result = run(
        tmp_path,
        module(),
        module(),
        None,
        "--summary",
        str(summary),
        "--github-output",
        str(counts),
    )
    assert result.returncode == 2
    assert "FileNotFoundError" in result.stderr
    assert "The check did not run" in summary.read_text()
    assert "matches the API schema" not in summary.read_text()


def test_a_summary_that_cannot_be_written_exits_2_not_1(tmp_path: Path) -> None:
    summary = tmp_path / "absent" / "summary.md"
    output = tmp_path / "github_output"
    result = run(
        tmp_path,
        module(),
        module(),
        None,
        "--summary",
        str(summary),
        "--github-output",
        str(output),
    )
    assert result.returncode == 2
    assert "FileNotFoundError" in result.stderr
    # The pass went out before the summary failed; the did-not-run line after it is the
    # step's output, as GitHub keeps the last value of an output written twice.
    passed, did_not_run = reports(output)
    assert passed["result"] == "pass"
    assert did_not_run["result"] == "did-not-run"
    assert "FileNotFoundError" in did_not_run["reason"]


SPEC_URL = "https://schema.test/openapi.json"


class FlakyUrlopen:
    """Stands in for urlopen: raises each of `failures` in turn, then serves `body`."""

    def __init__(self, failures: list[Exception], body: bytes = b"{}") -> None:
        self.failures = failures
        self.body = body
        self.requests: list[tuple[str, float]] = []

    def __call__(self, url: str, timeout: float) -> io.BytesIO:
        self.requests.append((url, timeout))
        if self.failures:
            raise self.failures.pop(0)
        return io.BytesIO(self.body)


@pytest.fixture
def sleeps(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    pauses: list[float] = []
    monkeypatch.setattr(time, "sleep", pauses.append)
    return pauses


def test_a_schema_download_that_succeeds_is_not_repeated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sleeps: list[float]
) -> None:
    urlopen = FlakyUrlopen([], b'{"openapi": "3"}')
    monkeypatch.setattr(urllib.request, "urlopen", urlopen)

    spec = fetch_spec(SPEC_URL, tmp_path)

    assert spec.read_text() == '{"openapi": "3"}'
    assert urlopen.requests == [(SPEC_URL, 60)]
    assert sleeps == []


def test_a_failed_schema_download_is_retried(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sleeps: list[float]
) -> None:
    urlopen = FlakyUrlopen(
        [urllib.error.URLError("connection reset"), http.client.IncompleteRead(b"{")],
        b'{"openapi": "3"}',
    )
    monkeypatch.setattr(urllib.request, "urlopen", urlopen)

    spec = fetch_spec(SPEC_URL, tmp_path)

    assert spec.read_text() == '{"openapi": "3"}'
    assert urlopen.requests == [(SPEC_URL, 60)] * 3
    assert sleeps == [5, 10]


def test_a_schema_download_that_keeps_failing_is_a_drift_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sleeps: list[float]
) -> None:
    urlopen = FlakyUrlopen([urllib.error.URLError("down") for _ in range(3)])
    monkeypatch.setattr(urllib.request, "urlopen", urlopen)

    with pytest.raises(DriftError, match="in 3 attempts: <urlopen error down>"):
        fetch_spec(SPEC_URL, tmp_path)

    assert urlopen.requests == [(SPEC_URL, 60)] * 3
    assert sleeps == [5, 10]


# --- what counts as a difference ----------------------------------------------


def test_formatting_titles_and_field_order_are_not_differences() -> None:
    spec = module(
        """\
        class Color(str, Enum):
            blue = "blue"
            red = "red"


        class UserRead(PermitBaseModel):
            model_config = ConfigDict(extra="allow")

            source: str = Field(None, alias="from", title="Source", description="where from")
            color: Optional[Color] = Field("red")
            email: Optional[str] = Field(
                default=None,
                title="E-mail",
            )
            key: str = Field(..., example="k")
        """
    )
    assert differences(module(), spec) == {}


@pytest.mark.parametrize(
    ("sdk_field", "spec_field", "expected"),
    [
        ("x: str = Field(...)", "x: int = Field(...)", {"field_type_changed:M.x": ("str", "int")}),
        (
            "x: Optional[str] = Field(default=None)",
            "x: Optional[str] = Field(...)",
            {"field_required_changed:M.x": ("optional", "required")},
        ),
        (
            "x: str = Field(default='a')",
            "x: str = Field(default='b')",
            {"field_default_changed:M.x": ("'a'", "'b'")},
        ),
        (
            "x: str = Field(default=None, alias='a')",
            "x: str = Field(default=None, alias='b')",
            {"field_alias_changed:M.x": ("'a'", "'b'")},
        ),
        (
            "x: List[str] = Field(...)",
            "x: List[str] = Field(..., max_length=5)",
            {"field_type_changed:M.x": ("List[str]", "List[str] [max_length=5]")},
        ),
    ],
)
def test_changed_field_is_detected(
    sdk_field: str, spec_field: str, expected: dict[str, tuple[str, str]]
) -> None:
    sdk = module(f"class M(BaseModel):\n    {sdk_field}\n")
    spec = module(f"class M(BaseModel):\n    {spec_field}\n")
    assert differences(sdk, spec) == expected


@pytest.mark.parametrize(
    ("declaration", "expected"),
    [
        ("x: str", "required"),
        # pydantic 2 requires a field with no default, whatever its annotation.
        ("x: Optional[str]", "required"),
        ("x: str = Field(...)", "required"),
        ("x: str = Field(default=...)", "required"),
        ("x: Optional[str] = Field(..., title='X')", "required"),
        ("x: str = Field(default=None)", "optional"),
        ("x: str = Field(None)", "optional"),
        ("x: str = 'a'", "optional"),
        ("x: Dict[str, Any] = Field(default_factory=dict)", "optional"),
    ],
)
def test_required_follows_pydantic_2(declaration: str, expected: str) -> None:
    shapes = parse_models(module(f"class M(BaseModel):\n    {declaration}\n"), "m")
    assert ("required" if shapes["M"].fields["x"].required else "optional") == expected


def test_field_in_one_module_only() -> None:
    sdk = module("class M(BaseModel):\n    a: str\n    gone: str\n")
    spec = module(
        "class M(BaseModel):\n    a: str\n    needed: str\n    maybe: Optional[str] = None\n"
    )
    assert differences(sdk, spec) == {
        "field_removed_from_spec:M.gone": ("required str", "(absent)"),
        "field_added_required:M.needed": ("(absent)", "required str"),
        "field_added_optional:M.maybe": ("(absent)", "optional Optional[str]"),
    }


def test_enum_members_are_compared() -> None:
    sdk = module("class E(str, Enum):\n    a = 'a'\n    b = 'b'\n    c = 'c'\n")
    spec = module("class E(str, Enum):\n    a = 'a'\n    b = 'B'\n    d = 'd'\n")
    assert differences(sdk, spec) == {
        "enum_value_changed:E.b": ("'b'", "'B'"),
        "enum_member_removed:E.c": ("'c'", "(absent)"),
        "enum_member_added:E.d": ("(absent)", "'d'"),
    }


def test_class_level_differences() -> None:
    sdk = module(
        """\
        class Kind(BaseModel):
            a: str


        class Extra1(BaseModel):
            model_config = ConfigDict(extra='forbid')

            a: str


        class Gone(BaseModel):
            a: str
        """
    )
    spec = module(
        """\
        class Kind(str, Enum):
            a = 'a'


        class Extra1(BaseModel):
            model_config = ConfigDict(extra='allow')

            a: str


        class Added(BaseModel):
            a: str
        """
    )
    assert differences(sdk, spec) == {
        "class_kind_changed:Kind": ("model", "enum(str)"),
        "config_extra_changed:Extra1": ("forbid", "allow"),
        "class_removed_from_spec:Gone": ("model", "(absent)"),
        "class_added:Added": ("(absent)", "model"),
    }


def test_inherited_fields_are_compared() -> None:
    sdk = module("class Base(BaseModel):\n    a: str\n\n\nclass Child(Base):\n    b: str\n")
    spec = module(
        "class Base(BaseModel):\n    a: str\n\n\nclass Child(BaseModel):\n    a: int\n    b: str\n"
    )
    assert differences(sdk, spec) == {"field_type_changed:Child.a": ("str", "int")}


def test_root_models_compare_their_root_type() -> None:
    sdk = module("class R(RootModel[List[str]]):\n    root: List[str] = Field(..., title='R')\n")
    spec = module("class R(RootModel[List[int]]):\n    root: List[int] = Field(..., title='R')\n")
    assert parse_models(sdk, "sdk")["R"].kind == "root"
    assert differences(sdk, spec) == {"field_type_changed:R.root": ("List[str]", "List[int]")}


def test_a_root_model_differs_from_a_model_with_a_root_field() -> None:
    """A RootModel parses and sends its bare value, a model with a `root` field {"root": ...}."""
    sdk = module("class R(PermitBaseModel):\n    root: List[str] = Field(..., title='R')\n")
    spec = module("class R(RootModel[List[str]]):\n    root: List[str] = Field(..., title='R')\n")
    assert differences(sdk, spec) == {"class_kind_changed:R": ("model", "root")}


def test_a_root_model_with_another_base_or_a_root_model_base_is_a_root_model() -> None:
    models = parse_models(
        module(
            "class R(RootModel[List[str]]):\n    root: List[str]\n\n\n"
            "class Child(R):\n    pass\n\n\n"
            "class Both(PermitBaseModel, RootModel[List[str]]):\n    root: List[str]\n"
        ),
        "sdk",
    )
    assert {name: models[name].kind for name in ("Child", "Both")} == {
        "Child": "root",
        "Both": "root",
    }


def test_a_subclass_inherits_its_bases_extra_setting() -> None:
    sdk = module(
        "class Base(PermitBaseModel):\n    model_config = ConfigDict(extra='allow')\n"
        "    a: str\n\n\nclass Child(Base):\n    b: str\n"
    )
    spec = module(
        "class Base(PermitBaseModel):\n    model_config = ConfigDict(extra='allow')\n"
        "    a: str\n\n\nclass Child(PermitBaseModel):\n    a: str\n    b: str\n"
    )
    assert parse_models(sdk, "sdk")["Child"].extra == "allow"
    assert differences(sdk, spec) == {"config_extra_changed:Child": ("allow", "default")}


def test_a_module_without_classes_is_an_error() -> None:
    with pytest.raises(DriftError, match="no classes"):
        parse_models(HEADER, "empty")


def test_the_sdk_models_module_parses() -> None:
    shapes = parse_models(
        (REPO_ROOT / "permit" / "api" / "models.py").read_text(encoding="utf-8"), "models.py"
    )
    assert len(shapes) > 300
    assert shapes["UserRead"].kind == "model"
    assert shapes["UserRead"].fields["key"].required is True
    assert shapes["AttributeType"].kind == "enum(str)"
    assert "json" in shapes["AttributeType"].members
    assert shapes["UserRead"].extra == "allow"
    assert shapes["EmailConfigurationRead"].kind == "root"
    assert set(shapes["EmailConfigurationRead"].fields) == {"root"}
    # Imported names are not classes; only top-level classes count.
    assert "EmailStr" not in shapes


# --- allowlist ----------------------------------------------------------------


def entry(entry_id: str, sdk: str, spec: str, reason: str = "known") -> dict[str, str]:
    return {"id": entry_id, "sdk": sdk, "spec": spec, "reason": reason}


def int_key_spec() -> str:
    return module().replace(
        "key: str = Field(..., title='Key')", "key: int = Field(..., title='Key')"
    )


def test_allowlist_suppresses_an_exact_match(tmp_path: Path) -> None:
    result = run(
        tmp_path, module(), int_key_spec(), [entry("field_type_changed:UserRead.key", "str", "int")]
    )
    assert result.returncode == 0, result.stdout
    assert "| 0 | 0 | 0 | 1 |" in result.stdout


def test_allowlist_does_not_suppress_a_further_change(tmp_path: Path) -> None:
    spec = module().replace(
        "key: str = Field(..., title='Key')", "key: float = Field(..., title='Key')"
    )
    result = run(tmp_path, module(), spec, [entry("field_type_changed:UserRead.key", "str", "int")])
    assert result.returncode == 1
    assert "field_type_changed:UserRead.key" in result.stdout


def test_informational_entries_match_on_id_alone(tmp_path: Path) -> None:
    # Recorded as a model, now an enum: still the same missing class, so still allowlisted.
    spec = module() + "\n\nclass NewThing(str, Enum):\n    a = 'a'\n"
    result = run(tmp_path, module(), spec, [entry("class_added:NewThing", "(absent)", "model")])
    assert result.returncode == 0
    assert "| 0 | 0 | 0 | 1 |" in result.stdout


def test_stale_entry_fails(tmp_path: Path) -> None:
    result = run(
        tmp_path, module(), module(), [entry("field_type_changed:UserRead.key", "str", "int")]
    )
    assert result.returncode == 1
    assert "Stale allowlist entries" in result.stdout
    assert "stale allowlist entry: field_type_changed:UserRead.key" in result.stderr


@pytest.mark.parametrize(
    ("content", "message"),
    [
        ("{not json", "not valid JSON"),
        (json.dumps({"entries": {}}), '"entries" list'),
        (json.dumps({"entries": [entry("class_added:A", "", "model", reason="")]}), '"reason"'),
        (json.dumps({"entries": [entry("class_added:A", "", "model")] * 2}), "more than once"),
        (json.dumps({"entries": [entry("made_up_kind:A", "", "")]}), "unknown kind"),
    ],
)
def test_invalid_allowlist_exits_2(tmp_path: Path, content: str, message: str) -> None:
    (tmp_path / "models.py").write_text(module())
    (tmp_path / "allowlist.json").write_text(content)
    result = cli(
        "--models",
        tmp_path / "models.py",
        "--generated",
        tmp_path / "models.py",
        "--allowlist",
        tmp_path / "allowlist.json",
    )
    assert result.returncode == 2
    assert message in result.stderr


def test_the_committed_allowlist_is_valid_and_every_entry_has_a_reason() -> None:
    entries = load_allowlist(Path(__file__).parent / "schema_drift_allowlist.json")
    assert entries
    assert all(len(e.reason.strip()) > 10 for e in entries)


def test_every_committed_allowlist_entry_names_its_ticket() -> None:
    # The ticket that decided to keep a difference says when it can go.
    entries = load_allowlist(Path(__file__).parent / "schema_drift_allowlist.json")
    without_ticket = [e.id for e in entries if not re.search(r"\bPER-\d+\b", e.reason)]
    assert not without_ticket, f"allowlist entries whose reason names no ticket: {without_ticket}"


# --- report -------------------------------------------------------------------


def test_pipes_and_backticks_in_schema_text_cannot_break_the_table() -> None:
    sdk = module("class M(BaseModel):\n    x: constr(regex='^a$')\n")
    spec = module("class M(BaseModel):\n    x: constr(regex='^a|`b`$')\n")
    result = apply_allowlist(compare(parse_models(sdk, "sdk"), parse_models(spec, "spec")), [])
    report = render(result, "test")
    row = next(line for line in report.splitlines() if "field_type_changed:M.x" in line)
    assert "a\\|'b'$" in row
    assert row.count("`") == 6


# --- the generator is the one scripts/generate_models.sh runs -----------------


def test_generator_matches_the_generate_models_script() -> None:
    script = (REPO_ROOT / "scripts" / "generate_models.sh").read_text(encoding="utf-8")
    # The command starts on a line beginning with `uvx ` and continues over every
    # line that ends in a backslash.
    command = re.search(r"^uvx (?:.*\\\n)*.*", script, re.MULTILINE)
    assert command, "scripts/generate_models.sh has no line starting with `uvx `"
    words = shlex.split(command.group(0).replace("\\\n", " "))
    assert words[:7] == [
        "uvx",
        "--python",
        GENERATOR_PYTHON,
        "--exclude-newer",
        GENERATOR_EXCLUDE_NEWER,
        "--from",
        GENERATOR_PACKAGE.replace("==", "[http]=="),
    ]
    assert words[7] == "datamodel-codegen"
    flags = words[8:]
    # --url and --output name the source and the target; everything else must match.
    for option in ("--url", "--output"):
        index = flags.index(option)
        del flags[index : index + 2]
    assert tuple(flags) == GENERATOR_FLAGS


# --- the workflow's Slack message ---------------------------------------------
#
# schema-drift.yml's notify job runs permitio/actions/slack-notify, which words the drift
# job's result and its `report` output. These tests read the workflow with yq (mikefarah
# v4) and check the hand-over: the check step writes the line, the job passes it on, the
# notify job runs after any drift job, and the message names every count of the line.

WORKFLOW = REPO_ROOT / ".github" / "workflows" / "schema-drift.yml"
POST_STEP = "Post the result to Slack"


def tool(name: str) -> str:
    path = shutil.which(name)
    if path is None:
        pytest.fail(f"{name} is not on PATH; the workflow tests need it")
    return path


@pytest.fixture(scope="module")
def drift_workflow() -> dict[str, Any]:
    completed = subprocess.run(  # noqa: S603 - yq reads the workflow file under test
        [tool("yq"), "-o=json", ".", str(WORKFLOW)], capture_output=True, text=True, check=True
    )
    workflow: dict[str, Any] = json.loads(completed.stdout)
    return workflow


def test_the_drift_job_hands_the_report_line_to_its_output(
    drift_workflow: dict[str, Any],
) -> None:
    job = drift_workflow["jobs"]["drift"]
    (check,) = [step for step in job["steps"] if step.get("id") == "check"]
    assert '--github-output "$GITHUB_OUTPUT"' in check["run"]
    assert job["outputs"] == {"report": "${{ steps.check.outputs.report }}"}


def test_notify_runs_after_any_drift_job_of_a_scheduled_or_manual_run(
    drift_workflow: dict[str, Any],
) -> None:
    # !cancelled() would skip it when the run is cancelled, and the default success()
    # whenever the drift job failed: both are weeks with no result, which must not be
    # silent. Whether a run that passed posts is the `post` of the message to decide.
    notify = drift_workflow["jobs"]["notify"]
    assert notify["needs"] == ["drift"]
    condition = " ".join(notify["if"].split())
    assert condition == (
        "${{ always() && (github.event_name == 'schedule' || "
        "github.event_name == 'workflow_dispatch') }}"
    )


def test_the_message_reads_the_drift_jobs_result_and_every_count_of_its_report(
    drift_workflow: dict[str, Any],
) -> None:
    steps = drift_workflow["jobs"]["notify"]["steps"]
    (post,) = [step for step in steps if step.get("name") == POST_STEP]
    assert post["with"]["message"] == "checks"
    assert post["with"]["webhook-url"] == "${{ secrets.PERMITIO_RND_SLACK_WEBHOOK_URL }}"
    config = json.loads(post["with"]["config"])
    # A scheduled run that passed posts nothing; a manual one says that it passed.
    assert config["post"] == "manual"
    (part,) = config["parts"]
    assert part["type"] == "check"
    assert part["job"] == "drift"
    assert part["report"] == "{needs.drift.outputs.report}"
    # Only a count marked informational leaves the check passed. `allowlisted` is what the
    # maintainers accepted, so the message does not list it.
    counts = {count["key"]: count.get("informational", False) for count in part["counts"]}
    assert counts == {"failing": False, "stale": False, "informational": True}
    assert counts.keys() == example("fail").keys() - {"result", "exit_code", "allowlisted"}
