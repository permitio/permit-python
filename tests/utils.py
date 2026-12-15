import asyncio
import functools
import inspect
import json
import socket
import time
import uuid
from collections.abc import Awaitable, Callable
from contextlib import AsyncExitStack
from operator import attrgetter
from typing import Any, Final, NamedTuple, Protocol, TypeVar, cast

import pytest
from loguru import logger
from pytest_httpserver import HTTPServer
from werkzeug import Request

from permit import Permit
from permit.api.context import ApiContext
from permit.api.resources import ResourcesApi
from permit.api.roles import RolesApi
from permit.api.tenants import TenantsApi
from permit.api.users import UsersApi
from permit.config import PermitConfig
from permit.exceptions import (
    PermitAlreadyExistsError,
    PermitApiDetailedError,
    PermitApiError,
    PermitNotFoundError,
)
from permit.sync import Permit as SyncPermit

T = TypeVar("T")

# --- offline tests ------------------------------------------------------------
#
# The offline tests serve every request from a local pytest_httpserver, so they
# need no API key. offline_config() resolves the SDK's context to this project
# and environment up front, and the request paths below embed them.

ORG = "test-org"
PROJECT = "test-project"
ENVIRONMENT = "test-env"
FACTS = f"/v2/facts/{PROJECT}/{ENVIRONMENT}"
SCHEMA = f"/v2/schema/{PROJECT}/{ENVIRONMENT}"


def offline_config(base_url: str) -> PermitConfig:
    """Build a PermitConfig for an API and PDP at ``base_url``, its context already resolved.

    This is the state the SDK holds after a successful ``/v2/api-key/scope`` lookup, so no
    method under test needs to perform one.
    """
    api_context = ApiContext()
    api_context._save_api_key_accessible_scope(org=ORG, project=PROJECT, environment=ENVIRONMENT)
    api_context.set_environment_level_context(ORG, PROJECT, ENVIRONMENT)
    return PermitConfig(token="test-token", api_url=base_url, pdp=base_url, api_context=api_context)


def permit_with_key_scope(
    httpserver: HTTPServer, org_id: str, project_id: str, env_id: str
) -> Permit:
    """An async client on ``httpserver``, which answers the API key's scope with these IDs."""
    base_url = httpserver.url_for("").rstrip("/")
    httpserver.expect_request("/v2/api-key/scope", method="GET").respond_with_json(
        {"organization_id": org_id, "project_id": project_id, "environment_id": env_id}
    )
    return Permit(PermitConfig(token="fake-api-key", pdp=base_url, api_url=base_url))


class Call(NamedTuple):
    """A method, by the dotted path a user writes, and the arguments to call it with."""

    path: str
    args: tuple[Any, ...]
    kwargs: dict[str, Any]


def call(path: str, *args: Any, **kwargs: Any) -> Call:
    return Call(path, args, kwargs)


def sent(request: Request) -> dict[str, Any]:
    """What a request put on the wire, in a form two requests can be compared by."""
    body = request.get_data()
    return {
        "method": request.method,
        "path": request.path,
        "query": sorted(request.args.items(multi=True)),
        "body": json.loads(body) if body else None,
    }


def chained_exceptions(error: BaseException) -> list[BaseException]:
    """Every exception reachable from `error` through `__cause__` and `__context__`."""
    found: list[BaseException] = []
    pending: list[BaseException | None] = [error]
    while pending:
        current = pending.pop()
        if current is not None and not any(current is seen for seen in found):
            found.append(current)
            pending += [current.__cause__, current.__context__]
    return found


# --- offline wire tests of a permit.api method --------------------------------
#
# A wire test calls a method through the async and the blocking client, each closed once
# the call returns, and checks the request, its headers, what the response parses into
# and the error an API error response raises.

# The headers the SDK sets. The wait-for-sync ones are listed so that sending one shows.
HEADERS = ("Authorization", "Content-Type", "X-Wait-Timeout", "X-Timeout-Policy")
# HEADERS on a request with a JSON body from a client of offline_config() that has no
# facts sync timeout.
JSON_HEADERS: dict[str, str | None] = {
    "Authorization": "Bearer test-token",
    "Content-Type": "application/json",
    "X-Wait-Timeout": None,
    "X-Timeout-Policy": None,
}


def sent_headers(request: Request) -> dict[str, str | None]:
    """The value of each of ``HEADERS`` on ``request``, None for one it does not carry."""
    return {name: request.headers.get(name) for name in HEADERS}


async def _invoke_async(config: PermitConfig, target: Call) -> object:
    async with Permit(config) as permit:
        return await attrgetter(target.path)(permit)(*target.args, **target.kwargs)


def invoke_permit(config: PermitConfig, flavour: str, target: Call) -> object:
    """Call ``permit.<target.path>`` on a new async or blocking client, then close it.

    ``flavour`` is "async" for ``permit.Permit`` or "sync" for ``permit.sync.Permit``.
    """
    if flavour == "async":
        return asyncio.run(_invoke_async(config, target))
    with SyncPermit(config) as permit:
        result = attrgetter(target.path)(permit)(*target.args, **target.kwargs)
    assert not inspect.isawaitable(result)
    return result


def invoke(config: PermitConfig, flavour: str, target: Call) -> object:
    """Call ``permit.api.<target.path>`` on a new async or blocking client, then close it.

    ``flavour`` is "async" for ``permit.Permit`` or "sync" for ``permit.sync.Permit``.
    """
    return invoke_permit(config, flavour, target._replace(path=f"api.{target.path}"))


def close_client(client: Permit) -> None:
    """Close an async or a blocking client."""
    if isinstance(client, SyncPermit):
        client.close()
    else:
        asyncio.run(client.close())


def closed_port() -> int:
    """A port on 127.0.0.1 nothing listens on: a connection to it is refused."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return cast("int", probe.getsockname()[1])


class SdkRecord(NamedTuple):
    """A record the SDK passed to loguru's sinks: the name of its level, and its message."""

    level: str
    message: str


# --- blocking calls made from plain code or from a coroutine ----------------------------

Runner = Callable[[Callable[[], object]], object]
"""Makes the blocking call it is given, and returns what the call returns."""


def directly(call: Callable[[], T]) -> T:
    return call()


def inside_a_running_event_loop(call: Callable[[], T]) -> T:
    """Make the call from a coroutine: a blocking call then runs in a worker thread."""

    async def main() -> T:
        return call()

    return asyncio.run(main())


class ApiError(NamedTuple):
    """An error status, the API's JSON body with it, and the error the SDK raises for it."""

    status: int
    body: dict[str, Any]
    raises: type[PermitApiError]


def error_details(error_code: str, title: str) -> dict[str, Any]:
    """The body the API sends with an error status other than 422: its ``ErrorDetails``."""
    return {
        "id": "6a1b2c3d0000400080000000000000ee",
        "title": title,
        "error_code": error_code,
        "message": f"{title}.",
        "support_link": "https://docs.permit.io/errors",
    }


NOT_FOUND = ApiError(404, error_details("NOT_FOUND", "Not found"), PermitNotFoundError)
DUPLICATE = ApiError(
    409, error_details("DUPLICATE_ENTITY", "Already exists"), PermitAlreadyExistsError
)
FORBIDDEN = ApiError(403, error_details("FORBIDDEN_ACCESS", "Forbidden"), PermitApiDetailedError)


# --- end-to-end tests ---------------------------------------------------------

# The hosted cloud PDP. conftest.py's fixtures can default to it, and the e2e tests that
# run only on it, or never on it, compare the PDP address they are given with it.
CLOUD_PDP_URL = "https://cloudpdp.api.permit.io"


def handle_api_error(error: PermitApiError, message: str) -> None:
    err = (
        f"{message}: status={error.status_code}, url={error.request_url}, "
        f"method={error.response.method}, "
        f"details={error.details}, content-type={error.content_type}"
    )
    logger.error(err)
    pytest.fail(err)


# Only 404: the object is already gone, which is the state teardown wanted.
#
# 429 is deliberately NOT tolerated. Swallowing a throttled DELETE leaves the
# object alive, and the assert-it-is-gone check that follows then fails with
# "DID NOT RAISE" -- the tolerance manufactures a worse failure than the one it
# hides. Throttling is handled where it belongs, by the retry-with-backoff
# fixture in conftest.py, which makes the delete actually succeed.
_CLEANUP_TOLERATED_STATUSES = frozenset({404})


def handle_cleanup_error(error: PermitApiError, message: str) -> None:
    """Report a teardown failure without failing an otherwise-passing test.

    Failing a test for a teardown hiccup hides whatever it was actually
    asserting, and makes every ordering difference or rate-limit spike look
    like a product defect. Tolerated statuses are logged loudly and skipped.

    Every other status still fails the test: that is a real teardown problem.
    """
    if error.status_code in _CLEANUP_TOLERATED_STATUSES:
        logger.warning(
            f"{message}: tolerated during cleanup (status={error.status_code}), "
            f"continuing. url={error.request_url}"
        )
        return
    handle_api_error(error, message)


async def delete_quietly(delete: Callable[[], Awaitable[None]], description: str) -> None:
    """Delete one object at teardown. A 404 means it is already gone, which is the goal."""
    try:
        await delete()
    except PermitApiError as error:
        handle_cleanup_error(error, f"could not delete {description}")


def delete_quietly_blocking(delete: Callable[[], None], description: str) -> None:
    """Delete one object at teardown through the blocking client, as ``delete_quietly``."""
    try:
        delete()
    except PermitApiError as error:
        handle_cleanup_error(error, f"could not delete {description}")


async def delete_and_check_gone(
    delete: Callable[[], Awaitable[None]], get: Callable[[], Awaitable[object]], description: str
) -> None:
    """Delete one object at teardown, as ``delete_quietly``, then wait for ``get`` to answer 404.

    ``read_until_gone`` reads it again while it is still found: a role read can trail its
    delete.
    """
    await delete_quietly(delete, description)
    await read_until_gone(get, f"{description} to be gone after cleanup")


async def create(
    teardown: AsyncExitStack,
    api: ResourcesApi | RolesApi | TenantsApi | UsersApi,
    key: str,
    data: dict[str, Any],
) -> None:
    """Create an object through ``api``, its delete registered first."""
    teardown.push_async_callback(delete_quietly, functools.partial(api.delete, key), key)
    await api.create({"key": key, **data})


PER_PAGE: Final[int] = 100


class Keyed(Protocol):
    @property
    def key(self) -> str: ...


KeyedT = TypeVar("KeyedT", bound=Keyed)


async def find_by_key(
    list_page: Callable[[int], Awaitable[list[KeyedT]]], key: str
) -> KeyedT | None:
    """Find an object by key across all pages of a paginated list endpoint.

    The environment is shared, so the object under test is not necessarily on
    the first page and the total count is not something a test may assert on.
    """
    page = 1
    while True:
        items = await list_page(page)
        for item in items:
            if item.key == key:
                return item
        if len(items) < PER_PAGE:
            return None
        page += 1


async def poll_for(
    fetch: Callable[[], Awaitable[T]],
    expected: T,
    *,
    timeout: float,  # noqa: ASYNC109 - a polling deadline: past it, return the last answer
    interval: float,
) -> T:
    """Poll ``fetch`` every ``interval`` seconds until it returns ``expected``.

    It stops after ``timeout`` seconds. The last answer is returned either way, so the
    caller's assertion reports the value it got.
    """
    deadline = time.monotonic() + timeout
    answer = await fetch()
    while answer != expected and time.monotonic() < deadline:
        await asyncio.sleep(interval)
        answer = await fetch()
    return answer


# --- reads that follow a write ------------------------------------------------
#
# The API commits a write before it answers, but serves some GETs from a read replica,
# which can trail it by milliseconds (PER-21191): today the role reads,
# GET /v2/schema/{project}/{environment}/roles and .../roles/{role}. Such a read right
# after a write can answer 404, or the object as it was before the write. These read it
# again for a few seconds. They retry only a 404 or an answer that does not match yet:
# any other error is raised at once, so a real bug still fails the test.

REPLICA_LAG_SECONDS: Final[float] = 10.0
_FIRST_RETRY_DELAY: Final[float] = 0.05
_LONGEST_RETRY_DELAY: Final[float] = 1.0


class _ReadRetry:
    """When to read again: after 0.05 s, doubling up to 1 s, until ``timeout`` seconds pass."""

    def __init__(self, waiting_for: str, timeout: float) -> None:
        self._waiting_for = waiting_for
        self._timeout = timeout
        self._deadline = time.monotonic() + timeout
        self._delay = _FIRST_RETRY_DELAY

    def next_delay(self, last: str) -> float:
        """How long to wait before the next read; fails the test once the time is up."""
        remaining = self._deadline - time.monotonic()
        if remaining <= 0:
            pytest.fail(
                f"Waited {self._timeout:g} s for {self._waiting_for}; the last read gave {last}"
            )
        delay = min(self._delay, remaining)
        self._delay = min(self._delay * 2, _LONGEST_RETRY_DELAY)
        return delay


async def read_until(
    read: Callable[[], Awaitable[T]],
    matches: Callable[[T], bool],
    waiting_for: str,
    *,
    timeout: float = REPLICA_LAG_SECONDS,  # noqa: ASYNC109 - a deadline past which the test fails
) -> T:
    """Read until ``matches`` holds for what ``read`` returns, and return that answer.

    A 404, or an answer ``matches`` rejects, is read again. Any other error is raised at
    once. Past ``timeout`` seconds the test fails, naming ``waiting_for`` (what the test
    waited for, such as "role 'admin' renamed") and the last answer or 404.
    """
    retry = _ReadRetry(waiting_for, timeout)
    while True:
        try:
            answer = await read()
        except PermitApiError as error:
            if error.status_code != 404:
                raise
            last = f"a {error.status_code}: {error}"
        else:
            if matches(answer):
                return answer
            last = repr(answer)
        await asyncio.sleep(retry.next_delay(last))


async def read_until_gone(
    read: Callable[[], Awaitable[object]],
    waiting_for: str,
    *,
    timeout: float = REPLICA_LAG_SECONDS,  # noqa: ASYNC109 - a deadline past which the test fails
) -> None:
    """Read until ``read`` answers 404, as ``read_until`` reads until an answer matches."""
    retry = _ReadRetry(waiting_for, timeout)
    while True:
        try:
            answer = await read()
        except PermitApiError as error:
            if error.status_code != 404:
                raise
            return
        await asyncio.sleep(retry.next_delay(repr(answer)))


def read_until_gone_blocking(
    read: Callable[[], object], waiting_for: str, *, timeout: float = REPLICA_LAG_SECONDS
) -> None:
    """``read_until_gone`` for a read through the blocking client."""
    retry = _ReadRetry(waiting_for, timeout)
    while True:
        try:
            answer = read()
        except PermitApiError as error:
            if error.status_code != 404:
                raise
            return
        time.sleep(retry.next_delay(repr(answer)))


def print_break() -> None:
    """Print a separator between the steps an end-to-end test reports."""
    print("\n\n ----------- \n\n")


def unique_key(prefix: str) -> str:
    """A key no concurrently-running test can collide with.

    The end-to-end tests all run against one environment, so any fixed key
    (``admin``, ``viewer``, ``document``) is shared mutable state: whichever
    test tears it down first breaks the others. Callers should derive every
    object key they create from this.
    """
    return f"{prefix}-{uuid.uuid4().hex[:12]}"
