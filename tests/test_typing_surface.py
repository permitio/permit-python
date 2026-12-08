"""Checks on the SDK's surface as type checkers see it.

permit ships py.typed, so a user's type checker analyzes every call into the SDK. These
tests keep that surface free of false errors and keep the generated stub for the blocking
client in step with the async classes it mirrors.
"""

import ast
import difflib
import importlib
import importlib.util
import pkgutil
import re
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

import permit
from permit.utils.sync import SYNC_WRAPPER_MARKER, SyncClass, iscoroutine_func

REPO_ROOT = Path(__file__).resolve().parents[1]
TYPE_CHECK_DIR = REPO_ROOT / "tests" / "type_check"
STUB = REPO_ROOT / "permit" / "_sync_types.pyi"
# A call such as ``permit.api.users.get(`` and the dotted name it calls.
CALL = re.compile(r"([\w.]+)\s*\(")
# The same, awaited: ``await permit.check(`` or ``await(permit.check(``.
AWAITED_CALL = re.compile(r"\bawait\b\s*\(?\s*([\w.]+)\s*\(")


def load_stub_generator() -> ModuleType:
    path = REPO_ROOT / "scripts" / "generate_sync_stubs.py"
    spec = importlib.util.spec_from_file_location("generate_sync_stubs", path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_consumer_code_type_checks_without_errors(tmp_path: Path) -> None:
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "mypy",
            "--config-file",
            str(TYPE_CHECK_DIR / "mypy.ini"),
            "--cache-dir",
            str(tmp_path),
            str(TYPE_CHECK_DIR / "consumer.py"),
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stdout + result.stderr


def test_sync_stub_matches_the_async_classes() -> None:
    generator = load_stub_generator()

    expected = generator.render_stub()
    committed = STUB.read_text()

    diff = "".join(
        difflib.unified_diff(
            committed.splitlines(keepends=True),
            expected.splitlines(keepends=True),
            "committed",
            "generated",
        )
    )
    regenerate = "uv run python scripts/generate_sync_stubs.py"
    assert not diff, f"permit/_sync_types.pyi is out of date. Run `{regenerate}`.\n{diff}"


def test_stub_imports_order_names_as_ruff_does() -> None:
    """Constants, then classes, then the rest, each group compared case-insensitively."""
    generator = load_stub_generator()
    names: set[str | None] = {
        "Pdpx",
        "a_var",
        "PDPDataRefreshResponse",
        "CONST",
        "Ab",
        "APIa",
        "PaginatedResultUserRead",
    }

    block = generator.import_block({"models": names})

    assert block == (
        "from models import CONST, Ab, APIa, PaginatedResultUserRead, PDPDataRefreshResponse, "
        "Pdpx, a_var"
    )


def runtime_sync_classes() -> dict[str, type]:
    """Every class declared with ``metaclass=SyncClass``, keyed by qualified name."""
    found: dict[str, type] = {}
    for info in pkgutil.walk_packages(permit.__path__, "permit."):
        for value in vars(importlib.import_module(info.name)).values():
            if (
                isinstance(value, SyncClass)
                and value.__module__ == info.name
                and not any(isinstance(base, SyncClass) for base in value.__bases__)
            ):
                found[f"{value.__module__}.{value.__qualname__}"] = value
    return found


def stub_plain_methods() -> dict[str, set[str]]:
    """Public, undecorated ``def`` names of every class in the stub."""
    classes = {}
    for node in ast.parse(STUB.read_text()).body:
        if isinstance(node, ast.ClassDef):
            classes[node.name] = {
                member.name
                for member in node.body
                if isinstance(member, ast.FunctionDef)
                and not member.name.startswith("_")
                and not member.decorator_list
            }
    return classes


def test_sync_stub_declares_exactly_the_methods_sync_class_makes_blocking() -> None:
    generator = load_stub_generator()
    stub = stub_plain_methods()
    runtime = runtime_sync_classes()

    assert sorted(stub) == sorted(generator.stub_name(cls) for cls in runtime.values())
    for sync_cls in runtime.values():
        (async_cls,) = sync_cls.__bases__
        # SyncClass's own rule: every public attribute whose call returns an awaitable.
        converted = {
            name
            for name in dir(async_cls)
            if not name.startswith("_") and iscoroutine_func(getattr(async_cls, name))
        }
        assert stub[generator.stub_name(sync_cls)] == converted, sync_cls
        for name in converted:
            method = getattr(sync_cls, name)
            assert getattr(method, SYNC_WRAPPER_MARKER, False), f"{sync_cls.__name__}.{name}"
            assert not iscoroutine_func(method), f"{sync_cls.__name__}.{name}"


def test_sync_stub_examples_do_not_await_blocking_methods() -> None:
    """The stub's docstrings are what an editor shows for the blocking client."""
    plain_methods = stub_plain_methods()
    awaited: list[str] = []
    calls_shown: set[tuple[str, str]] = set()
    for node in ast.parse(STUB.read_text()).body:
        if not isinstance(node, ast.ClassDef):
            continue
        blocking = plain_methods[node.name]
        documented: list[ast.ClassDef | ast.FunctionDef] = [
            node,
            *(member for member in node.body if isinstance(member, ast.FunctionDef)),
        ]
        for owner in documented:
            label = node.name if owner is node else f"{node.name}.{owner.name}"
            for line in (ast.get_docstring(owner) or "").splitlines():
                if any(m[1].rpartition(".")[2] in blocking for m in CALL.finditer(line)):
                    calls_shown.add((node.name, owner.name))
                if any(m[1].rpartition(".")[2] in blocking for m in AWAITED_CALL.finditer(line)):
                    awaited.append(f"{label}: {line.strip()}")

    assert ("SyncEnforcer", "check") in calls_shown, "no example shows SyncEnforcer.check"
    assert not awaited, (
        "permit/_sync_types.pyi has examples that await a blocking method; the generator "
        "drops `await` only in ```python examples:\n" + "\n".join(awaited)
    )


def test_stub_generator_drops_await_from_blocking_calls_in_python_examples() -> None:
    generator = load_stub_generator()
    docstring = '''"""Checks a user.

    Prose such as ``await permit.check(...)`` is left alone.

    Examples:
        ```python
        # await in a comment stays
        await permit.check(user, "read", "doc")

        résultat = await permit.api.users.get("await ")
        await(permit.check(user, "read", "doc"))
        both = await permit.check(a, "read", "doc") and await permit.check(b, "read", "doc")
        ```

        ```sh
        await permit.check
        ```
    """'''

    expected = '''"""Checks a user.

    Prose such as ``await permit.check(...)`` is left alone.

    Examples:
        ```python
        # await in a comment stays
        permit.check(user, "read", "doc")

        résultat = permit.api.users.get("await ")
        (permit.check(user, "read", "doc"))
        both = permit.check(a, "read", "doc") and permit.check(b, "read", "doc")
        ```

        ```sh
        await permit.check
        ```
    """'''

    converted = generator.blocking_examples(docstring, {"check", "get"}, "check")

    assert converted == expected


@pytest.mark.parametrize(
    ("example", "error"),
    [
        ("await asyncio.sleep(1)", r"awaits `asyncio\.sleep\(1\)`"),
        ("await permit.close()", r"awaits `permit\.close\(\)`"),
        ("await pending", r"awaits `pending`"),
        ("async with permit:\n    pass", "async syntax"),
        ("async for event in events:\n    pass", "async syntax"),
        ("async def handler():\n    return 1", "async syntax"),
        ("users = [user async for user in pages]", "async syntax"),
        ("permit.check(", "not valid Python"),
    ],
)
def test_stub_generator_rejects_examples_it_cannot_make_blocking(example: str, error: str) -> None:
    generator = load_stub_generator()
    body = "\n".join(f"        {line}" for line in example.splitlines())
    docstring = f'''"""Checks a user.

    Examples:
        ```python
{body}
        ```
    """'''

    with pytest.raises(generator.StubError, match=rf"^docstring of check: .*{error}"):
        generator.blocking_examples(docstring, {"check"}, "check")


def test_stub_generator_rejects_an_unclosed_python_example() -> None:
    generator = load_stub_generator()
    docstring = '''"""Checks a user.

    ```python
    await permit.check()
    """'''

    with pytest.raises(generator.StubError, match=r"^docstring of check: .*no closing fence"):
        generator.blocking_examples(docstring, {"check"}, "check")
