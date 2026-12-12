"""Offline tests of the names ``permit`` and ``permit.exceptions`` serve.

permit 3.x deprecated ``PermitException``: reading the name warned, and the SDK raised it only as
``PermitConnectionError``, its one subclass. permit 4.0 removes it, so importing it from
``permit`` or ``permit.exceptions`` raises ImportError, and ``PermitConnectionError`` derives from
``PermitError`` directly. The tests of ``__all__`` check that a star import of either module
binds every public name, now that no name is served apart from the module's attributes.
"""

import asyncio
import importlib
import pickle
from types import ModuleType

import aiohttp
import pytest

import permit
from permit import exceptions
from permit.api import models
from permit.exceptions import PermitConnectionError, PermitError, handle_client_error

# A pickle of PermitException("boom") as permit 3.x wrote it: the class, named by its module and
# name, called with the exception's arguments.
PERMIT_EXCEPTION_PICKLE = b"cpermit.exceptions\nPermitException\n(S'boom'\ntR."


@pytest.mark.parametrize("module", ["permit", "permit.exceptions"])
def test_importing_permit_exception_raises_import_error(module: str) -> None:
    with pytest.raises(ImportError, match="cannot import name 'PermitException'"):
        exec(f"from {module} import PermitException", {})  # noqa: S102 - the import under test


@pytest.mark.parametrize("module", ["permit", "permit.exceptions"])
def test_a_star_import_binds_no_permit_exception(module: str) -> None:
    namespace: dict[str, object] = {}
    exec(f"from {module} import *", namespace)  # noqa: S102 - the star import is the subject

    assert "PermitConnectionError" in namespace
    assert "PermitException" not in namespace


def test_a_connection_error_is_a_permit_error() -> None:
    assert [f"{cls.__module__}.{cls.__qualname__}" for cls in PermitConnectionError.__mro__] == [
        "permit.exceptions.PermitConnectionError",
        "permit.exceptions.PermitError",
        "builtins.Exception",
        "builtins.BaseException",
        "builtins.object",
    ]


def test_except_permit_error_catches_a_connection_failure() -> None:
    @handle_client_error
    async def send() -> None:
        raise aiohttp.ClientConnectionError

    async def call() -> type[BaseException] | None:
        try:
            await send()
        except PermitError as error:
            return type(error)
        return None

    assert asyncio.run(call()) is PermitConnectionError


def test_a_connection_error_pickles() -> None:
    error = PermitConnectionError("boom")

    restored = pickle.loads(pickle.dumps(error))  # noqa: S301 - this process pickled it

    assert type(restored) is PermitConnectionError
    assert restored.args == ("boom",)
    assert restored.original_error is None


def test_a_permit_exception_pickled_by_permit_3_does_not_load() -> None:
    with pytest.raises(AttributeError, match="PermitException"):
        pickle.loads(PERMIT_EXCEPTION_PICKLE)  # noqa: S301 - a fixed pickle written here


# Names a star import bound before the modules had __all__ and binds no longer: names the
# modules import for their own use from the standard library, typing, pydantic, aiohttp and
# multidict, and permit.exceptions' type variables and its imports of two SDK internals.
NOT_EXPORTED = {
    # What `from permit.api.models import *` brings into permit besides the models.
    "permit": {
        "Any",
        "AnyUrl",
        "ConfigDict",
        "Dict",
        "EmailStr",
        "Enum",
        "Field",
        "List",
        "Literal",
        "Optional",
        "PermitBaseModel",
        "RootModel",
        "UUID",
        "Union",
        "annotations",
        "conint",
        "constr",
        "datetime",
    },
    "permit.exceptions": {
        "Any",
        "Awaitable",
        "CIMultiDict",
        "CIMultiDictProxy",
        "Callable",
        "Coroutine",
        "ErrorCode",
        "HTTPStatus",
        "Mapping",
        "P",
        "ParamSpec",
        "R",
        "TypeVar",
        "ValidationError",
        "aiohttp",
        "asyncio",
        "cast",
        "functools",
        "json_module",
        "sdk_logger",
        "sys",
    },
}


def public_names(module: ModuleType) -> set[str]:
    """The names the module binds without a leading underscore, other than its submodules.

    Importing a submodule binds it in its package, so which ones ``permit`` has depends on what
    the process imported: ``sync`` only after ``import permit.sync``. A star import binds none.
    """
    return {
        name
        for name, value in vars(module).items()
        if not name.startswith("_")
        and not (isinstance(value, ModuleType) and value.__name__ == f"{module.__name__}.{name}")
    }


@pytest.mark.parametrize("module", [permit, exceptions], ids=["permit", "permit.exceptions"])
def test_all_lists_every_public_name(module: ModuleType) -> None:
    """A star import binds only what __all__ lists, so a public name missing from it is lost."""
    listed: list[str] = module.__all__
    public = public_names(module)
    not_exported = NOT_EXPORTED[module.__name__]

    missing = sorted(public - not_exported - set(listed))
    assert missing == [], f"Add these to {module.__name__}.__all__ (or to NOT_EXPORTED)"
    assert sorted(not_exported - public) == [], "The module no longer binds these: drop them"
    assert sorted(not_exported & set(listed)) == []
    assert len(set(listed)) == len(listed), f"{module.__name__}.__all__ lists a name twice"


@pytest.mark.parametrize("module", [permit, exceptions], ids=["permit", "permit.exceptions"])
def test_all_lists_only_names_the_module_serves(module: ModuleType) -> None:
    """Every listed name is an attribute of the module."""
    listed: list[str] = module.__all__

    assert sorted(set(listed) - public_names(module)) == []


def test_a_model_name_no_import_statement_can_name_is_not_served(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Pydantic 2.14 and later bind each parametrized model under such a name in its module.

    The star import of permit.api.models would copy it into permit, whose ``dir()`` would then
    list a name that ``__all__`` cannot hold and no import statement can name.
    """
    name = "RootModel[Union[str, int]]"
    monkeypatch.setitem(vars(models), name, object())

    importlib.reload(permit)

    assert name not in vars(permit)
