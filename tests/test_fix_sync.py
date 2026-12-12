"""Offline tests for the synchronous client.

Nothing here reaches the Permit REST API or a real PDP: every request is served
by a local ``pytest_httpserver`` instance and the API context is pre-populated,
so no API key and no ``/v2/api-key/scope`` lookup are needed.
"""

import functools
from collections.abc import Callable
from typing import Any

from pytest_httpserver import HTTPServer

from permit.config import PermitConfig
from permit.sync import Permit as SyncPermit
from permit.utils.sync import SYNC_WRAPPER_MARKER, SyncClass, run_coroutine_sync
from tests.utils import Runner


def sync_wrapper_depth(func: Callable[..., object]) -> int:
    """Count how many ``async_to_sync`` wrappers a callable is nested in."""
    depth = 0
    seen: set[int] = set()
    candidate: object = func
    while candidate is not None and id(candidate) not in seen:
        seen.add(id(candidate))
        if getattr(candidate, SYNC_WRAPPER_MARKER, False):
            depth += 1
        candidate = getattr(candidate, "__wrapped__", None)
    return depth


# --- the metaclass itself -------------------------------------------------


def test_subclass_does_not_rewrap_inherited_methods() -> None:
    class Base(metaclass=SyncClass):
        async def fetch(self) -> str:
            return "fetched"

    class Child(Base):
        async def other(self) -> str:
            return "other"

    assert sync_wrapper_depth(Child.fetch) == 1
    assert sync_wrapper_depth(Child.other) == 1
    assert Child().fetch() == "fetched"
    assert Child().other() == "other"


def test_genuinely_sync_method_is_left_untouched() -> None:
    class Mixed(metaclass=SyncClass):
        def ping(self) -> str:
            return "pong"

        async def fetch(self) -> str:
            return "fetched"

    assert sync_wrapper_depth(Mixed.ping) == 0
    assert not hasattr(Mixed.ping, "__wrapped__")
    assert Mixed().ping() == "pong"
    assert Mixed().fetch() == "fetched"


def test_method_wrapped_by_a_plain_decorator_is_still_converted() -> None:
    """A sync decorator returning the inner coroutine must not hide that it is async."""

    def passthrough(func: Callable[..., object]) -> Callable[..., object]:
        def wrapper(*args: Any, **kwargs: Any) -> object:
            return func(*args, **kwargs)

        # Records __wrapped__, as functools.wraps does, and copies nothing else from func.
        return functools.update_wrapper(wrapper, func, assigned=(), updated=())

    class Decorated(metaclass=SyncClass):
        @passthrough
        async def fetch(self) -> str:
            return "fetched"

    assert sync_wrapper_depth(Decorated.fetch) == 1
    assert Decorated().fetch() == "fetched"


def test_run_coroutine_sync_takes_just_the_coroutine(run: Runner) -> None:
    """run_coroutine_sync, public since 2.x, drives re-entrant awaits of converted methods.

    From a coroutine, it runs the coroutine in a worker thread, where they must work too.
    """

    class Api(metaclass=SyncClass):
        async def fetch(self) -> str:
            return "fetched"

    async def main() -> str:
        return await Api().fetch()

    assert run(lambda: run_coroutine_sync(main())) == "fetched"


def test_a_blocking_method_awaits_the_converted_methods_it_calls(run: Runner) -> None:
    """A blocking method of an object no client owns can await another converted method.

    Its coroutine runs in an event loop of its own: from a coroutine, in a worker thread.
    """

    class Api(metaclass=SyncClass):
        async def fetch(self) -> str:
            return await self.fetch_inner()

        async def fetch_inner(self) -> str:
            return "fetched"

    assert run(Api().fetch) == "fetched"


# --- the sync Permit facade ------------------------------------------------


def test_sync_pdp_api_role_assignments_list(httpserver: HTTPServer, config: PermitConfig) -> None:
    """The PDP role assignments list works through the sync client.

    ``RoleAssignmentsApi.list`` is decorated with pydantic's ``validate_call``, so the
    sync client converts the wrapper, not the ``async def`` itself.
    """
    httpserver.expect_oneshot_request(
        "/local/role_assignments",
        method="GET",
        query_string={"page": "1", "per_page": "100", "user": "user-1"},
    ).respond_with_json([])

    result = SyncPermit(config).pdp_api.role_assignments.list(user_key="user-1")

    assert result == []
    httpserver.check_assertions()
