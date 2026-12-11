"""Offline tests of the cause and context of the exceptions a blocking call raises.

A blocking call runs its coroutine in one of three ways: on the background loop of a
`permit.sync.Permit`; in an event loop of its own, for a blocking object no client owns,
such as a `SyncPermitApiClient` built on its own, and for `run_coroutine_sync`; or, when
the calling thread already runs an event loop, in a worker thread with a loop of its own.
Whichever way it runs, the caller gets the exception the SDK raised, chained only to what
the SDK or the application was handling, never to the `RuntimeError` of the SDK's check
for a running event loop (PER-18026).
"""

import asyncio
import contextlib
import socket
from collections.abc import Callable, Generator, Iterator
from typing import NamedTuple, TypeVar, cast

import aiohttp
import pytest
from pydantic.v1 import ValidationError
from pytest_httpserver import HTTPServer

from permit.api.sync_api_client import SyncPermitApiClient
from permit.config import PermitConfig
from permit.enforcement.enforcer import SyncEnforcer
from permit.exceptions import PermitApiError, PermitConnectionError, PermitNotFoundError
from permit.sync import Permit as SyncPermit
from permit.utils.sync import _background_loop_of, run_coroutine_sync
from tests.utils import FACTS, NOT_FOUND, chained_exceptions, offline_config

T = TypeVar("T")

Runner = Callable[[Callable[[], object]], object]
"""Makes the blocking call it is given, and returns what the call returns."""


class BlockingCalls(NamedTuple):
    """A blocking API client and check, run in one of the ways a blocking call runs."""

    api: SyncPermitApiClient
    check: Callable[[str, str, str], bool]


KINDS = ["background-loop", "own-loop"]


@contextlib.contextmanager
def blocking_calls(kind: str, config: PermitConfig) -> Generator[BlockingCalls, None, None]:
    """The calls of a `permit.sync.Permit`, or, for "own-loop", of objects built on their own."""
    if kind == "background-loop":
        with SyncPermit(config) as client:
            assert _background_loop_of(client.api.users) is not None
            yield BlockingCalls(api=client.api, check=client.check)
        return
    api = SyncPermitApiClient(config)
    enforcer = SyncEnforcer(config)
    assert _background_loop_of(api.users) is None
    assert _background_loop_of(enforcer) is None
    yield BlockingCalls(api=api, check=enforcer.check)


@pytest.fixture(params=KINDS)
def blocking(request: pytest.FixtureRequest, config: PermitConfig) -> Iterator[BlockingCalls]:
    with blocking_calls(request.param, config) as calls:
        yield calls


def directly(call: Callable[[], T]) -> T:
    return call()


def inside_a_running_event_loop(call: Callable[[], T]) -> T:
    async def main() -> T:
        return call()

    return asyncio.run(main())


@pytest.fixture(params=[directly, inside_a_running_event_loop], ids=lambda run: run.__name__)
def run(request: pytest.FixtureRequest) -> Runner:
    """How the test makes the blocking call: from plain code, or from a coroutine."""
    return cast("Runner", request.param)


def assert_no_loop_check_in(error: BaseException) -> None:
    """Fail if the RuntimeError of the check for a running event loop is chained to `error`."""
    leaked = [
        chained
        for chained in chained_exceptions(error)
        if isinstance(chained, RuntimeError) and "no running event loop" in str(chained)
    ]
    assert leaked == []


def closed_port() -> int:
    """A port on 127.0.0.1 nothing listens on: a connection to it is refused."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return cast("int", probe.getsockname()[1])


def test_an_api_error_has_neither_cause_nor_context(
    httpserver: HTTPServer, blocking: BlockingCalls, run: Runner
) -> None:
    httpserver.expect_request(f"{FACTS}/users/user-1", method="GET").respond_with_json(
        NOT_FOUND.body, status=NOT_FOUND.status
    )

    with pytest.raises(PermitNotFoundError) as caught:
        run(lambda: blocking.api.users.get("user-1"))

    assert caught.value.__cause__ is None
    assert caught.value.__context__ is None


def test_an_api_error_with_an_unexpected_body_is_caused_by_its_validation_error(
    httpserver: HTTPServer, blocking: BlockingCalls, run: Runner
) -> None:
    # A 404 whose `detail` is a string mostly raises PermitNotFoundError (PER-20732); a list
    # never does.
    httpserver.expect_request(f"{FACTS}/users/user-1", method="GET").respond_with_json(
        {"detail": ["not found"]}, status=404
    )

    with pytest.raises(PermitApiError) as caught:
        run(lambda: blocking.api.users.get("user-1"))

    assert type(caught.value) is PermitApiError
    assert isinstance(caught.value.__cause__, ValidationError)
    assert caught.value.__context__ is caught.value.__cause__
    assert_no_loop_check_in(caught.value)


def test_a_pdp_error_has_neither_cause_nor_context(
    httpserver: HTTPServer, blocking: BlockingCalls, run: Runner
) -> None:
    httpserver.expect_request("/allowed", method="POST").respond_with_data("down", status=500)

    with pytest.raises(PermitConnectionError, match="unexpected status code: 500") as caught:
        run(lambda: blocking.check("user-1", "read", "document"))

    assert caught.value.__cause__ is None
    assert caught.value.__context__ is None


def test_an_error_raised_before_sending_has_neither_cause_nor_context(
    blocking: BlockingCalls, run: Runner
) -> None:
    with pytest.raises(ValueError, match="invalid resource string") as caught:
        run(lambda: blocking.check("user-1", "read", "too:many:parts"))

    assert caught.value.__cause__ is None
    assert caught.value.__context__ is None


@pytest.mark.parametrize("kind", KINDS)
def test_a_refused_connection_is_caused_by_the_client_error(kind: str, run: Runner) -> None:
    config = offline_config(f"http://127.0.0.1:{closed_port()}")

    with blocking_calls(kind, config) as blocking, pytest.raises(PermitConnectionError) as caught:
        run(lambda: blocking.api.users.get("user-1"))

    assert isinstance(caught.value.__cause__, aiohttp.ClientConnectorError)
    assert caught.value.__cause__ is caught.value.original_error
    assert caught.value.__context__ is None
    assert_no_loop_check_in(caught.value)


class AppError(Exception):
    """The exception an application is handling when it makes a blocking call."""


def test_an_error_raised_while_the_application_handles_one_has_that_as_its_context(
    httpserver: HTTPServer, blocking: BlockingCalls, run: Runner
) -> None:
    httpserver.expect_request(f"{FACTS}/users/user-1", method="GET").respond_with_json(
        NOT_FOUND.body, status=NOT_FOUND.status
    )

    handled = AppError("the application's own")
    try:
        raise handled
    except AppError:
        with pytest.raises(PermitNotFoundError) as caught:
            run(lambda: blocking.api.users.get("user-1"))

    assert caught.value.__context__ is handled
    assert caught.value.__cause__ is None


async def fail() -> None:
    message = "raised by the coroutine"
    raise LookupError(message)


def test_run_coroutine_sync_raises_the_coroutine_error_with_no_context(run: Runner) -> None:
    with pytest.raises(LookupError, match="raised by the coroutine") as caught:
        run(lambda: run_coroutine_sync(fail()))

    assert caught.value.__cause__ is None
    assert caught.value.__context__ is None


def test_run_coroutine_sync_keeps_the_exception_the_application_handles_as_context(
    run: Runner,
) -> None:
    handled = AppError("the application's own")
    try:
        raise handled
    except AppError:
        with pytest.raises(LookupError, match="raised by the coroutine") as caught:
            run(lambda: run_coroutine_sync(fail()))

    assert caught.value.__context__ is handled
