"""Offline tests of how the async client reuses and closes its HTTP connections (PER-16344).

The client sends its requests through one aiohttp session, with its pool of open
connections, for the Permit API and one for the PDP, per event loop. The connection tests
count connections at a local server that keeps them open between requests, as the Permit
API and the PDP do.
"""

import asyncio
import gc
import os
import socket
import subprocess
import sys
import textwrap
import threading
import time
import warnings
import weakref
from collections.abc import Callable, Coroutine, Iterator
from pathlib import Path
from typing import Any

import aiohttp
import pytest
from pytest_httpserver import HTTPServer
from yarl import URL

from permit import Permit, PermitConfig
from permit.api.base import BasePermitApi, SimpleHttpClient
from permit.exceptions import PermitApiError, PermitConnectionError
from permit.pdp_api.base import BasePdpPermitApi
from permit.sync import Permit as SyncPermit
from permit.utils import http_sessions
from permit.utils.http_sessions import LoopSessions
from tests.facts_methods import USER
from tests.keepalive_server import KeepAliveServer, ServedRequest
from tests.utils import FACTS, SdkRecord, closed_port, offline_config

REPO_ROOT = Path(__file__).resolve().parents[1]
USERS_PAGE = {"data": [], "total_count": 0, "page_count": 0}
# How long a test waits for a loop in another thread.
THREAD_TIMEOUT_SECONDS = 5.0


@pytest.fixture
def server() -> Iterator[KeepAliveServer]:
    with KeepAliveServer() as server:
        yield server


@pytest.fixture
def client(server: KeepAliveServer) -> Permit:
    server.respond(f"{FACTS}/users", USERS_PAGE)
    return Permit(offline_config(server.url))


def header(request: ServedRequest, name: str) -> str | None:
    """The value of the request's header ``name``, matched case-insensitively."""
    return next(
        (value for key, value in request.headers.items() if key.lower() == name.lower()), None
    )


async def check(client: Permit) -> bool:
    return await client.check("user-1", "read", "document")


# --- connection reuse ---------------------------------------------------------


async def test_sequential_checks_share_one_connection(
    server: KeepAliveServer, client: Permit
) -> None:
    for _ in range(5):
        assert await check(client)

    assert (len(server.requests), server.opened) == (5, 1)


async def test_the_api_calls_share_one_connection_and_the_pdp_calls_another(
    server: KeepAliveServer, client: Permit
) -> None:
    server.respond("/allowed/bulk", {"allow": [{"allow": True}]})
    server.respond("/user-permissions", {})
    server.respond("/user-tenants", [])
    server.respond("/allowed_url", {"allow": True})
    server.respond("/local/role_assignments", [])
    server.respond("/v2/auth/elements_login_as", {"redirect_url": "http://elements.test/login"})
    server.respond(f"{FACTS}/tenants", [])

    assert await check(client)
    assert await client.bulk_check([{"user": "user-1", "action": "read", "resource": "doc"}])
    await client.get_user_permissions("user-1")
    await client.get_user_tenants("user-1")
    assert await client.check_url("user-1", "GET", "https://app.example.com/d-1", "t1")
    await client.pdp_api.role_assignments.list()
    pdp_connections = server.opened
    await client.api.users.list()
    await client.api.tenants.list()
    await client.elements.login_as("user-1", "tenant-1")

    assert (len(server.requests), pdp_connections, server.opened) == (9, 1, 2)


@pytest.mark.parametrize(
    "client_class", [pytest.param(Permit, id="async"), pytest.param(SyncPermit, id="sync")]
)
def test_every_api_of_a_client_sends_through_the_client_sessions(
    client_class: type[Permit],
) -> None:
    """Each of the client's APIs, and each API they hold, uses the client's sessions."""
    config = offline_config("http://localhost:1")
    config.proxy_facts_via_pdp = True
    client = client_class(config)

    with client.wait_for_sync() as waiting:
        for each in (client, waiting):
            api = sessions_reachable_from(each._api) | sessions_reachable_from(each._elements)
            pdp = sessions_reachable_from(each._enforcer) | sessions_reachable_from(each._pdp_api)
            assert api == {id(client._api_sessions)}
            assert pdp == {id(client._pdp_sessions)}


def sessions_reachable_from(root: object) -> set[int]:
    """The ids of the ``LoopSessions`` that ``root`` and every API and client it holds use."""
    found: set[int] = set()
    pending = [root]
    while pending:
        holder = pending.pop()
        for value in vars(holder).values():
            if isinstance(value, LoopSessions):
                found.add(id(value))
            elif isinstance(value, (BasePermitApi, BasePdpPermitApi, SimpleHttpClient)):
                pending.append(value)
    return found


async def test_a_request_replaces_a_session_closed_under_the_client(
    server: KeepAliveServer, client: Permit
) -> None:
    """A request never goes through a closed session.

    close() keeps the session of a loop that stopped before closing it, and the close handed
    to that loop closes it once the loop runs again.
    """
    assert await check(client)
    await (await client._pdp_sessions.current()).close()

    assert await check(client)
    assert server.opened == 2


async def test_the_connections_are_not_capped_in_number(client: Permit) -> None:
    """As when every request had a session of its own, any number may be open at once."""
    session = await client._pdp_sessions.current()

    assert session.connector is not None
    assert session.connector.limit == 0


async def test_a_cookie_the_server_sets_is_not_sent_back(
    server: KeepAliveServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The shared session keeps no cookies, so each request carries the headers it did alone."""
    server.respond("/allowed", {"allow": True}, headers={"Set-Cookie": "balancer=a1; Path=/"})
    # By a host name: aiohttp's cookie jar ignores cookies from an IP address. The name
    # resolves to the server's 127.0.0.1 only: "localhost" resolves to ::1 first, where nothing
    # listens, and a ::1 socket the OS gives the server's port connects to itself.
    resolve = socket.getaddrinfo

    def resolve_to_the_server(host: bytes | str | None, *args: Any, **kwargs: Any) -> list[Any]:
        return resolve("127.0.0.1" if host == "localhost" else host, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", resolve_to_the_server)
    client = Permit(offline_config(server.url.replace("127.0.0.1", "localhost")))

    assert await check(client)
    assert await check(client)

    assert [header(request, "Cookie") for request in server.requests] == [None, None]


# --- event loops ---------------------------------------------------------------


def test_one_client_serves_two_successive_asyncio_runs(server: KeepAliveServer) -> None:
    client = Permit(offline_config(server.url))

    async def three_checks() -> list[bool]:
        return [await check(client) for _ in range(3)]

    assert asyncio.run(three_checks()) == [True] * 3
    # asyncio.run() closed the connection as it shut its loop down, without close().
    assert server.wait_until_closed(1) == 1
    assert asyncio.run(three_checks()) == [True] * 3
    assert server.wait_until_closed(2) == 2
    assert server.opened == 2


@pytest.mark.parametrize("close", [False, True], ids=["left open", "closed"])
def test_a_client_does_not_keep_a_finished_loop_alive(
    server: KeepAliveServer, *, close: bool
) -> None:
    client = Permit(offline_config(server.url))
    loops: list[weakref.ref[asyncio.AbstractEventLoop]] = []

    async def remember_the_loop_and_check() -> bool:
        loops.append(weakref.ref(asyncio.get_running_loop()))
        allowed = await check(client)
        if close:
            await client.close()
        return allowed

    assert asyncio.run(remember_the_loop_and_check())
    gc.collect()

    assert loops[0]() is None
    assert asyncio.run(check(client))


async def test_a_client_dropped_without_close_closes_its_connection(
    server: KeepAliveServer,
) -> None:
    """Dropping the last reference to a client closes its connections on their loop."""
    client = Permit(offline_config(server.url))
    assert await check(client)

    # Reference counting alone must free the client: nothing may hold it in a cycle.
    gc.disable()
    try:
        del client
        # Waits in another thread, so that this loop runs the close it was given.
        assert await asyncio.to_thread(server.wait_until_closed, 1) == 1
    finally:
        gc.enable()


async def get_user(client: Permit) -> object:
    return await client.api.users.get("user-1")


async def assert_freed_after_raising(
    config: PermitConfig,
    call: Callable[[Permit], Coroutine[Any, Any, object]],
    raises: type[Exception] | tuple[type[Exception], ...] = (PermitApiError, PermitConnectionError),
) -> None:
    """Make ``call`` raise on a new client, then check reference counting frees what it held.

    An error held in a local of a frame on its own traceback is in a reference cycle, which
    keeps every frame of that traceback alive, and what they hold, until the cycle collector
    runs: the client, its sessions, and the answer of an error status.
    """
    alive: set[str] = set()
    all_freed = asyncio.Event()

    def freed(name: str) -> None:
        alive.discard(name)
        if not alive:
            all_freed.set()

    client = Permit(config)
    # From before the raise, so that no collection can free a cycle before the check.
    gc.disable()
    try:
        with pytest.raises(raises) as raised:
            await call(client)
        held = {
            "the client": client,
            "its API sessions": client._api_sessions,
            "its PDP sessions": client._pdp_sessions,
        }
        if isinstance(raised.value, PermitApiError):
            held["the answer"] = raised.value.response
        del raised
        alive.update(held)
        for name, item in held.items():
            weakref.finalize(item, freed, name)
        del held, item

        del client
        # A lost connection leaves aiohttp callbacks that hold the error until the loop runs
        # them, so this waits. A reference cycle would hold them however long it waits.
        try:
            await asyncio.wait_for(all_freed.wait(), THREAD_TIMEOUT_SECONDS)
        except TimeoutError:
            pytest.fail(f"not freed: {', '.join(sorted(alive))}")
    finally:
        gc.enable()


@pytest.mark.parametrize(
    ("body", "content_type"),
    [("not json", "application/json"), ("<html></html>", "text/html")],
    ids=["labelled-json", "not-labelled-json"],
)
async def test_a_client_whose_call_got_an_answer_that_is_not_json_is_freed_by_reference_counting(
    httpserver: HTTPServer, config: PermitConfig, body: str, content_type: str
) -> None:
    httpserver.expect_request(f"{FACTS}/users/user-1").respond_with_data(
        body, status=500, content_type=content_type
    )

    await assert_freed_after_raising(config, get_user)


async def test_a_client_whose_api_call_lost_its_connection_is_freed_by_reference_counting() -> None:
    with KeepAliveServer(answers_per_connection=0) as server:
        await assert_freed_after_raising(offline_config(server.url), get_user)


async def test_a_client_whose_api_call_timed_out_is_freed_by_reference_counting() -> None:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        # Takes connections into its backlog, and never answers them.
        listener.listen()
        config = offline_config(f"http://127.0.0.1:{listener.getsockname()[1]}")
        config.api_timeout = 1

        await assert_freed_after_raising(config, get_user)


async def test_a_client_freed_by_the_cycle_collector_closes_its_connection_without_a_warning(
    server: KeepAliveServer,
) -> None:
    """A client held in a reference cycle, as an exception it raised can hold it, is freed by gc.

    The client's sessions must not be collected with it while they are open, or aiohttp
    reports them unclosed.
    """
    client = Permit(offline_config(server.url))
    assert await check(client)
    cycle: list[object] = [client]
    cycle.append(cycle)
    del client, cycle

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        gc.collect()
        # Waits in another thread, so that this loop runs the close it was given.
        assert await asyncio.to_thread(server.wait_until_closed, 1) == 1

    assert [f"{w.category.__name__}: {w.message}" for w in caught] == []


def assert_nothing_reported_unclosed(drop: Callable[[], None]) -> None:
    """Run ``drop`` and a garbage collection, and check aiohttp reported nothing unclosed."""
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        drop()
        gc.collect()
    assert [str(warning.message) for warning in caught] == []


def run_on_a_loop_closed_without_shutting_down(coroutine: Coroutine[Any, Any, bool]) -> bool:
    """Run ``coroutine`` the old way: on a new loop, closed without shutting down its generators."""
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coroutine)
    finally:
        loop.close()


# pytest-httpserver closes each connection after its response, so the closed loops in these
# tests keep no connection open, only their session.


def test_the_next_request_closes_the_session_of_a_loop_closed_without_shutting_down(
    httpserver: HTTPServer, config: PermitConfig
) -> None:
    httpserver.expect_request("/allowed", method="POST").respond_with_json({"allow": True})
    client = Permit(config)
    assert run_on_a_loop_closed_without_shutting_down(check(client))

    assert asyncio.run(check(client))

    def drop() -> None:
        nonlocal client
        del client

    assert_nothing_reported_unclosed(drop)


# --- per-request settings ------------------------------------------------------


async def call_check(client: Permit) -> object:
    return await check(client)


async def call_bulk_check(client: Permit) -> object:
    return await client.bulk_check([{"user": "user-1", "action": "read", "resource": "document"}])


async def call_authorized_users(client: Permit) -> object:
    return await client.authorized_users("read", "document")


async def call_get_user_permissions(client: Permit) -> object:
    return await client.get_user_permissions("user-1")


async def call_get_user_tenants(client: Permit) -> object:
    return await client.get_user_tenants("user-1")


async def call_pdp_api(client: Permit) -> object:
    return await client.pdp_api.role_assignments.list()


async def call_api(client: Permit) -> object:
    return await client.api.users.list()


@pytest.mark.parametrize(
    ("timeout_setting", "path", "call"),
    [
        ("pdp_timeout", "/allowed", call_check),
        ("pdp_timeout", "/allowed/bulk", call_bulk_check),
        ("pdp_timeout", "/authorized_users", call_authorized_users),
        ("pdp_timeout", "/user-permissions", call_get_user_permissions),
        ("pdp_timeout", "/user-tenants", call_get_user_tenants),
        ("pdp_timeout", "/local/role_assignments", call_pdp_api),
        ("api_timeout", f"{FACTS}/users", call_api),
    ],
    ids=[
        "check",
        "bulk_check",
        "authorized_users",
        "get_user_permissions",
        "get_user_tenants",
        "pdp_api",
        "api",
    ],
)
async def test_a_request_slower_than_its_timeout_fails(
    server: KeepAliveServer,
    timeout_setting: str,
    path: str,
    call: Callable[[Permit], Coroutine[Any, Any, object]],
) -> None:
    """Each request carries the client's timeout, now that the sessions are shared."""
    server.respond(path, [], delay=1.5)
    config = offline_config(server.url)
    setattr(config, timeout_setting, 1)
    client = Permit(config)

    with pytest.raises(PermitConnectionError, match="timed out after 1 s"):
        await call(client)


async def test_headers_given_to_a_request_go_over_the_client_headers(
    httpserver: HTTPServer,
) -> None:
    httpserver.expect_request(f"{FACTS}/users", method="GET").respond_with_json(USERS_PAGE)
    client = SimpleHttpClient(
        {
            "base_url": httpserver.url_for("/"),
            "headers": {"Content-Type": "application/json", "Authorization": "Bearer a"},
        },
        base_url=FACTS,
    )

    await client.get("/users", model=dict, headers={"authorization": "Bearer b", "X-Extra": "1"})

    [(request, _)] = httpserver.log
    sent = {
        name: request.headers.get(name) for name in ("Content-Type", "Authorization", "X-Extra")
    }
    assert sent == {"Content-Type": "application/json", "Authorization": "Bearer b", "X-Extra": "1"}


def test_a_client_config_option_requests_cannot_carry_is_refused() -> None:
    with pytest.raises(TypeError, match=r"\['cookies'\]"):
        SimpleHttpClient({"headers": {}, "cookies": {"session": "a"}})


BASE_URLS = [
    "http://pdp.test",
    "http://pdp.test/",
    "http://pdp.test:7766/prefix/",
    URL("http://pdp.test/prefix/"),
    "http://pdp.test/prefix",
    URL("http://pdp.test/prefix"),
    "pdp.test:7766",
    "//pdp.test/",
    "",
]
PATHS = ["/v2/facts/users", "v2/facts/users", "", "http://elsewhere.test/v2/x"]


@pytest.mark.parametrize("path", PATHS)
@pytest.mark.parametrize("base_url", BASE_URLS, ids=repr)
async def test_a_request_url_resolves_as_a_session_base_url_resolved_it(
    base_url: str | URL, path: str
) -> None:
    """The base URL moved from the session to each request without changing where it goes."""

    async def through_a_session() -> URL:
        async with aiohttp.ClientSession(base_url=base_url) as session:
            return session._build_url(path)

    async def through_the_client() -> URL:
        return SimpleHttpClient({"base_url": base_url})._request_url(path)

    assert await outcome(through_the_client) == await outcome(through_a_session)


async def outcome(resolve: Callable[[], Coroutine[Any, Any, URL]]) -> URL | tuple[type, str]:
    """What ``resolve`` returns, or the type and message of what it raises."""
    try:
        return await resolve()
    except ValueError as error:
        return type(error), str(error)


# --- connections the server closes ---------------------------------------------

DECISION_ANSWERS = {
    "/allowed": {"allow": True},
    "/allowed/bulk": {"allow": [{"allow": True}]},
    "/allowed_url": {"allow": True},
    "/allowed/all-tenants": {"allowed_tenants": []},
    "/authorized_users": {"resource": "document:*", "tenant": "default", "users": {}},
    "/user-permissions": {},
    "/user-tenants": [],
}
RETRY_RECORD = "sending the query again"


async def call_check_url(client: Permit) -> object:
    return await client.check_url("user-1", "GET", "https://app.test/documents/1", "default")


async def call_check_all_tenants(client: Permit) -> object:
    return await client.check_all_tenants("user-1", "read", "document")


DECISION_QUERIES = [
    pytest.param(call_check, id="check"),
    pytest.param(call_bulk_check, id="bulk_check"),
    pytest.param(call_check_url, id="check_url"),
    pytest.param(call_check_all_tenants, id="check_all_tenants"),
    pytest.param(call_authorized_users, id="authorized_users"),
    pytest.param(call_get_user_permissions, id="get_user_permissions"),
    pytest.param(call_get_user_tenants, id="get_user_tenants"),
]


def debug_config(url: str) -> PermitConfig:
    config = offline_config(url)
    config.log = config.log.model_copy(update={"level": "debug", "enable": True})
    return config


@pytest.mark.parametrize("query", DECISION_QUERIES)
async def test_a_decision_query_is_sent_again_when_the_server_closes_its_connection_on_it(
    query: Callable[[Permit], Coroutine[Any, Any, object]], sdk_records: list[SdkRecord]
) -> None:
    """A query that goes out on a kept connection just as the server closes it gets an answer.

    The server answers the first query, then closes the connection when the second one
    arrives on it, as a server whose idle timer fires just then does. aiohttp does not send a
    POST again, as it does a GET; the client sends a decision query again, once.
    """
    with KeepAliveServer(answers_per_connection=1) as server:
        for path, answer in DECISION_ANSWERS.items():
            server.respond(path, answer)
        client = Permit(debug_config(server.url))

        first = await query(client)
        second = await query(client)
        await client.close()

    assert second == first
    assert (len(server.requests), server.opened) == (3, 2)
    assert len([record for record in sdk_records if RETRY_RECORD in record.message]) == 1


def test_a_check_after_the_server_closed_the_idle_connection_gets_an_answer() -> None:
    """A loop that does not run between two checks only finds the closed connection by using it.

    Between two ``run_until_complete()`` calls, as between two runs of an
    ``asyncio.Runner``, nothing reads the server's close, so the next check goes out on the
    closed connection.
    """
    with KeepAliveServer(idle_timeout=0.1) as server:
        client = Permit(offline_config(server.url))
        loop = asyncio.new_event_loop()
        try:
            first = loop.run_until_complete(check(client))
            assert server.wait_until_closed(1) == 1
            second = loop.run_until_complete(check(client))
            loop.run_until_complete(client.close())
        finally:
            loop.run_until_complete(loop.shutdown_asyncgens())
            loop.close()

    assert (first, second) == (True, True)
    assert server.opened == 2


async def test_a_decision_query_is_sent_at_most_twice() -> None:
    with KeepAliveServer(answers_per_connection=0) as server:
        client = Permit(offline_config(server.url))

        with pytest.raises(PermitConnectionError) as raised:
            await check(client)
        await client.close()

    assert isinstance(raised.value.original_error, aiohttp.ServerDisconnectedError)
    assert len(server.requests) == 2


@pytest.mark.parametrize("query", DECISION_QUERIES)
async def test_a_client_whose_decision_query_lost_its_connection_is_freed_by_reference_counting(
    query: Callable[[Permit], Coroutine[Any, Any, object]],
) -> None:
    with KeepAliveServer(answers_per_connection=0) as server:
        await assert_freed_after_raising(offline_config(server.url), query)


async def test_a_query_sent_again_gets_only_the_time_left_of_its_timeout() -> None:
    with KeepAliveServer(answers_per_connection=0) as server:
        server.respond("/allowed", {"allow": True}, delay=0.7)
        config = offline_config(server.url)
        config.pdp_timeout = 1
        client = Permit(config)

        started = time.monotonic()
        with pytest.raises(PermitConnectionError, match="timed out after 1 s"):
            await check(client)
        elapsed = time.monotonic() - started
        await client.close()

    assert len(server.requests) == 2
    assert elapsed < 1.3  # the 1 s timeout, and slack for a slow machine


async def test_a_query_to_a_server_that_refuses_the_connection_is_not_sent_again(
    sdk_records: list[SdkRecord],
) -> None:
    client = Permit(debug_config(f"http://127.0.0.1:{closed_port()}"))

    with pytest.raises(PermitConnectionError) as raised:
        await check(client)
    await client.close()

    assert isinstance(raised.value.original_error, aiohttp.ClientConnectorError)
    assert [record for record in sdk_records if RETRY_RECORD in record.message] == []


async def test_a_write_to_the_api_is_sent_once() -> None:
    """A facts write that fails on a connection the server closed is not sent again."""
    with KeepAliveServer(answers_per_connection=1) as server:
        server.respond(f"{FACTS}/users", USERS_PAGE)
        client = Permit(offline_config(server.url))

        await client.api.users.list()
        with pytest.raises(PermitConnectionError):
            await client.api.users.create({"key": "user-1"})
        await client.close()

    assert [request.method for request in server.requests] == ["GET", "POST"]


async def test_an_idle_connection_is_not_reused_after_the_keep_alive_timeout(
    server: KeepAliveServer, client: Permit, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(http_sessions, "_KEEPALIVE_TIMEOUT_SECONDS", 0.2)

    assert await check(client)
    await asyncio.sleep(0.5)
    assert await check(client)
    await client.close()

    assert (server.opened, server.wait_until_closed(2)) == (2, 2)


# --- the connection of an error answer -----------------------------------------


@pytest.mark.parametrize(
    "body_delay",
    [pytest.param(0.0, id="body-with-the-status"), pytest.param(0.1, id="body-after-the-status")],
)
async def test_an_api_write_after_a_5xx_answer_goes_out_on_a_new_connection(
    body_delay: float,
) -> None:
    """A server may close its connection after an error answer, without ``Connection: close``.

    uvicorn does, when the application raises after its error answer. The server here keeps
    the connection after its 500, and closes it, unanswered, when the next request arrives on
    it: a client that reused it would lose that POST, which it does not send again.
    """
    with KeepAliveServer(answers_per_connection=1) as server:
        server.respond(
            f"{FACTS}/users/alice", {"detail": "boom"}, status=500, body_delay=body_delay
        )
        server.respond(f"{FACTS}/users", USER)
        client = Permit(offline_config(server.url))

        with pytest.raises(PermitApiError) as raised:
            await client.api.users.update("alice", {"attributes": {"plan": "pro"}})
        created = await client.api.users.create({"key": "alice"})
        await client.close()

    assert raised.value.status_code == 500
    assert created.key == "alice"
    assert [request.method for request in server.requests] == ["PATCH", "POST"]
    assert server.opened == 2


async def test_a_decision_query_after_a_5xx_answer_is_sent_once_on_a_new_connection() -> None:
    """The query is not sent on the connection of the 500 first, and then again."""
    with KeepAliveServer(answers_per_connection=1) as server:
        server.respond("/allowed/bulk", {"detail": "boom"}, status=500)
        client = Permit(offline_config(server.url))

        with pytest.raises(PermitConnectionError, match="500"):
            await client.bulk_check([{"user": "user-1", "action": "read", "resource": "doc"}])
        allowed = await check(client)
        await client.close()

    assert allowed
    assert [request.path for request in server.requests] == ["/allowed/bulk", "/allowed"]
    assert server.opened == 2


async def test_a_4xx_answer_leaves_its_connection_open_for_the_next_request(
    server: KeepAliveServer, client: Permit
) -> None:
    server.respond(f"{FACTS}/users/alice", {"detail": "no such user"}, status=404)
    server.respond(f"{FACTS}/users", USER)

    with pytest.raises(PermitApiError) as raised:
        await client.api.users.update("alice", {"attributes": {"plan": "pro"}})
    created = await client.api.users.create({"key": "alice"})
    await client.close()

    assert raised.value.status_code == 404
    assert created.key == "alice"
    assert server.opened == 1


async def test_an_answer_that_says_connection_close_is_not_reused() -> None:
    """The SDK leaves this to aiohttp, which closes the connection of such an answer."""
    with KeepAliveServer(answers_per_connection=1) as server:
        server.respond(f"{FACTS}/users", USERS_PAGE, headers={"Connection": "close"})
        client = Permit(offline_config(server.url))

        await client.api.users.list()
        server.respond(f"{FACTS}/users", USER)
        created = await client.api.users.create({"key": "alice"})
        await client.close()

    assert created.key == "alice"
    assert server.opened == 2


async def test_the_connection_of_an_answer_whose_body_could_not_be_read_is_not_reused() -> None:
    """The SDK leaves this to aiohttp, which closes a connection it failed to read from."""
    with KeepAliveServer(answers_per_connection=1) as server:
        server.respond(f"{FACTS}/users/alice", USER, body_delay=5.0)
        server.respond(f"{FACTS}/users", USER)
        config = offline_config(server.url)
        config.api_timeout = 1
        client = Permit(config)

        with pytest.raises(PermitConnectionError, match="timed out after 1 s"):
            await client.api.users.update("alice", {"attributes": {"plan": "pro"}})
        created = await client.api.users.create({"key": "alice"})
        await client.close()

    assert created.key == "alice"
    assert [request.method for request in server.requests] == ["PATCH", "POST"]
    assert server.opened == 2


# --- close() and the context manager -------------------------------------------


async def test_close_closes_the_connections(server: KeepAliveServer, client: Permit) -> None:
    assert await check(client)
    await client.api.users.list()

    await client.close()

    assert server.wait_until_closed(2) == 2


async def test_async_with_yields_the_client_and_closes_it_on_exit(
    server: KeepAliveServer,
) -> None:
    client = Permit(offline_config(server.url))

    async with client as entered:
        assert entered is client
        assert await check(client)

    assert server.wait_until_closed(1) == 1


async def test_async_with_closes_the_client_when_the_block_raises(
    server: KeepAliveServer,
) -> None:
    async def check_then_fail() -> None:
        async with Permit(offline_config(server.url)) as client:
            assert await check(client)
            raise LookupError

    with pytest.raises(LookupError):
        await check_then_fail()

    assert server.wait_until_closed(1) == 1


async def test_closing_twice_closes_nothing_more(server: KeepAliveServer, client: Permit) -> None:
    assert await check(client)

    await client.close()
    await client.close()

    assert server.wait_until_closed(1) == 1
    assert server.opened == 1


async def test_close_on_a_client_that_sent_nothing_does_nothing(server: KeepAliveServer) -> None:
    await Permit(offline_config(server.url)).close()

    assert (server.opened, server.closed) == (0, 0)


async def test_a_request_after_close_opens_a_new_connection(
    server: KeepAliveServer, client: Permit
) -> None:
    assert await check(client)
    await client.close()

    assert await check(client)
    assert await check(client)

    assert server.opened == 2
    assert server.wait_until_closed(1) == 1
    await client.close()
    assert server.wait_until_closed(2) == 2


async def test_a_wait_for_sync_copy_shares_the_connection_and_leaves_closing_it_to_its_client(
    server: KeepAliveServer,
) -> None:
    config = offline_config(server.url)
    config.proxy_facts_via_pdp = True
    client = Permit(config)

    with client.wait_for_sync(timeout=3.0, policy="fail") as waiting:
        await waiting.api.tenants.delete("tenant-1")
        await waiting.close()
    await client.api.tenants.delete("tenant-2")

    waited, not_waited = server.requests
    assert (header(waited, "X-Wait-Timeout"), header(waited, "X-Timeout-Policy")) == ("3.0", "fail")
    assert (header(not_waited, "X-Wait-Timeout"), header(not_waited, "X-Timeout-Policy")) == (
        None,
        None,
    )
    # The copy's close() left the connection open: the client's request went over it.
    assert server.opened == 1

    await client.close()
    assert server.wait_until_closed(1) == 1
    # The copy still works after its client closed: it opens a new connection.
    await waiting.api.tenants.delete("tenant-3")
    assert server.opened == 2
    await client.close()
    assert server.wait_until_closed(2) == 2


async def test_without_proxy_facts_via_pdp_wait_for_sync_yields_the_client_itself(
    server: KeepAliveServer, client: Permit
) -> None:
    """So the yielded client's close() closes the connections, unlike a copy's."""
    assert not client.config.proxy_facts_via_pdp
    assert await check(client)

    with client.wait_for_sync() as waiting:
        assert waiting is client
        await waiting.close()

    assert server.wait_until_closed(1) == 1


async def test_close_also_closes_the_connection_of_a_loop_running_in_another_thread(
    server: KeepAliveServer, client: Permit
) -> None:
    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()
    try:
        assert asyncio.run_coroutine_threadsafe(check(client), loop).result(THREAD_TIMEOUT_SECONDS)
        assert await check(client)
        assert server.opened == 2
        other_session = asyncio.run_coroutine_threadsafe(
            client._pdp_sessions.current(), loop
        ).result(THREAD_TIMEOUT_SECONDS)
        # Keep the other loop busy, so its session is closed only if close() waits for it.
        loop.call_soon_threadsafe(time.sleep, 0.2)

        await client.close()

        assert other_session.closed
        assert server.wait_until_closed(2) == 2
    finally:
        loop.call_soon_threadsafe(loop.stop)
        thread.join(THREAD_TIMEOUT_SECONDS)
        loop.close()


def test_close_leaves_the_connection_of_an_idle_loop_to_that_loop(
    server: KeepAliveServer, client: Permit
) -> None:
    """A loop that is not running cannot close its session from another loop's close()."""
    idle = asyncio.new_event_loop()
    try:
        assert idle.run_until_complete(check(client))

        asyncio.run(client.close())
        # The idle loop's connection is still open: its next request goes over it.
        assert idle.run_until_complete(check(client))
        assert server.opened == 1

        idle.run_until_complete(client.close())
        assert server.wait_until_closed(1) == 1
    finally:
        idle.close()


def keep_the_loop_busy(busy: threading.Event, seconds: float = 0.5) -> None:
    """Block the running loop for ``seconds``, as a slow callback does: what it is handed waits."""
    busy.set()
    time.sleep(seconds)


async def test_close_returns_when_a_loop_in_another_thread_ends_before_closing_its_session(
    server: KeepAliveServer, client: Permit
) -> None:
    """That loop's asyncio.run() cancels the close handed to it, and closes the session itself."""
    assert await check(client)
    busy = threading.Event()

    async def check_then_end_busy() -> None:
        assert await check(client)
        keep_the_loop_busy(busy)

    other = threading.Thread(target=asyncio.run, args=(check_then_end_busy(),))
    other.start()
    try:
        assert await asyncio.to_thread(busy.wait, THREAD_TIMEOUT_SECONDS)
        await asyncio.wait_for(client.close(), THREAD_TIMEOUT_SECONDS)
    finally:
        await asyncio.to_thread(other.join, THREAD_TIMEOUT_SECONDS)

    assert await asyncio.to_thread(server.wait_until_closed, 2) == 2


async def test_close_returns_when_a_loop_in_another_thread_stops_before_closing_its_session(
    server: KeepAliveServer, client: Permit, caplog: pytest.LogCaptureFixture
) -> None:
    """The stopped loop closes the session as it shuts down its async generators."""
    assert await check(client)
    loop = asyncio.new_event_loop()
    # In debug mode, asyncio would log the callback that keeps this loop busy on purpose as slow.
    loop.slow_callback_duration = THREAD_TIMEOUT_SECONDS

    def run_then_shut_down() -> None:
        loop.run_forever()
        loop.run_until_complete(loop.shutdown_asyncgens())
        loop.close()

    other = threading.Thread(target=run_then_shut_down, daemon=True)
    other.start()
    busy = threading.Event()

    def stay_busy_then_stop() -> None:
        keep_the_loop_busy(busy)
        loop.stop()

    try:
        assert asyncio.run_coroutine_threadsafe(check(client), loop).result(THREAD_TIMEOUT_SECONDS)
        loop.call_soon_threadsafe(stay_busy_then_stop)
        assert await asyncio.to_thread(busy.wait, THREAD_TIMEOUT_SECONDS)
        await asyncio.wait_for(client.close(), THREAD_TIMEOUT_SECONDS)
    finally:
        await asyncio.to_thread(other.join, THREAD_TIMEOUT_SECONDS)

    assert loop.is_closed()
    assert await asyncio.to_thread(server.wait_until_closed, 2) == 2
    assert [record.getMessage() for record in caplog.records if record.name == "asyncio"] == []


def test_close_closes_every_other_session_when_one_loop_ends_before_closing_its_own(
    httpserver: HTTPServer, config: PermitConfig
) -> None:
    httpserver.expect_request("/allowed", method="POST").respond_with_json({"allow": True})
    client = Permit(config)
    busy = threading.Event()

    async def check_then_end_busy() -> None:
        assert await check(client)
        keep_the_loop_busy(busy)

    # The session of the loop that ends first is the first the client opened.
    other = threading.Thread(target=asyncio.run, args=(check_then_end_busy(),))
    other.start()
    try:
        assert busy.wait(THREAD_TIMEOUT_SECONDS)
        assert run_on_a_loop_closed_without_shutting_down(check(client))
        asyncio.run(asyncio.wait_for(client.close(), THREAD_TIMEOUT_SECONDS))
    finally:
        other.join(THREAD_TIMEOUT_SECONDS)

    def drop() -> None:
        nonlocal client
        del client

    assert_nothing_reported_unclosed(drop)


def test_close_keeps_the_session_of_a_loop_that_stops_and_closes_before_closing_it(
    httpserver: HTTPServer, config: PermitConfig
) -> None:
    """The next request marks it closed, as it does the session of any closed loop."""
    httpserver.expect_request("/allowed", method="POST").respond_with_json({"allow": True})
    client = Permit(config)
    loop = asyncio.new_event_loop()

    def run_then_close() -> None:
        loop.run_forever()
        loop.close()

    other = threading.Thread(target=run_then_close, daemon=True)
    busy = threading.Event()

    def stay_busy_then_stop() -> None:
        keep_the_loop_busy(busy)
        loop.stop()

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        other.start()
        assert asyncio.run_coroutine_threadsafe(check(client), loop).result(THREAD_TIMEOUT_SECONDS)
        loop.call_soon_threadsafe(stay_busy_then_stop)
        assert busy.wait(THREAD_TIMEOUT_SECONDS)

        asyncio.run(asyncio.wait_for(client.close(), THREAD_TIMEOUT_SECONDS))
        other.join(THREAD_TIMEOUT_SECONDS)
        gc.collect()
        assert asyncio.run(check(client))
        del client
        gc.collect()

    assert loop.is_closed()
    assert [f"{w.category.__name__}: {w.message}" for w in caught] == []


async def test_the_next_close_closes_a_session_close_failed_to_close(
    server: KeepAliveServer, client: Permit, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert await check(client)
    session = await client._pdp_sessions.current()

    async def fail(_: aiohttp.ClientSession) -> None:
        msg = "the session did not close"
        raise OSError(msg)

    monkeypatch.setattr(aiohttp.ClientSession, "close", fail)
    with pytest.raises(OSError, match="the session did not close"):
        await client.close()
    monkeypatch.undo()
    assert server.closed == 0

    await client.close()

    assert session.closed
    assert await asyncio.to_thread(server.wait_until_closed, 1) == 1


def test_close_still_closes_the_other_sessions_when_one_fails_to_close(
    httpserver: HTTPServer, config: PermitConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The session that failed to close is kept, and the next close() closes it."""
    httpserver.expect_request("/allowed", method="POST").respond_with_json({"allow": True})
    client = Permit(config)
    # The first session the client opens is the one that fails to close. Its loop closes
    # only once the other session is open: opening a session closes those of closed loops.
    closed_later = asyncio.new_event_loop()
    assert closed_later.run_until_complete(check(client))
    [failing] = [entry.session for entry in client._pdp_sessions._sessions.values()]
    close_session = aiohttp.ClientSession.close

    async def close_or_fail(session: aiohttp.ClientSession) -> None:
        if session is failing:
            msg = "the session did not close"
            raise OSError(msg)
        await close_session(session)

    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()
    try:
        assert asyncio.run_coroutine_threadsafe(check(client), loop).result(THREAD_TIMEOUT_SECONDS)
        other = asyncio.run_coroutine_threadsafe(client._pdp_sessions.current(), loop).result(
            THREAD_TIMEOUT_SECONDS
        )
        closed_later.close()
        monkeypatch.setattr(aiohttp.ClientSession, "close", close_or_fail)

        with pytest.raises(OSError, match="the session did not close"):
            asyncio.run(client.close())

        assert other.closed
        assert not failing.closed
        monkeypatch.undo()
        asyncio.run(client.close())
        assert failing.closed
    finally:
        loop.call_soon_threadsafe(loop.stop)
        thread.join(THREAD_TIMEOUT_SECONDS)
        loop.close()
        closed_later.close()


async def fail_to_close(client: Permit) -> None:
    """Close ``client``, each of its sessions failing to close."""

    async def fail(_: aiohttp.ClientSession) -> None:
        msg = "the session did not close"
        raise OSError(msg)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(aiohttp.ClientSession, "close", fail)
        await client.close()


async def check_then_fail_to_close(client: Permit) -> None:
    assert await check(client)
    await fail_to_close(client)


async def test_a_client_whose_close_failed_is_freed_by_reference_counting(
    server: KeepAliveServer,
) -> None:
    await assert_freed_after_raising(
        offline_config(server.url), check_then_fail_to_close, raises=OSError
    )

    # Waits in another thread, so that this loop runs the close the client's sessions left.
    assert await asyncio.to_thread(server.wait_until_closed, 1) == 1


async def test_a_client_whose_close_on_another_loop_failed_is_freed_by_reference_counting(
    server: KeepAliveServer,
) -> None:
    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()

    async def check_there_then_fail_to_close(client: Permit) -> None:
        assert await asyncio.wrap_future(asyncio.run_coroutine_threadsafe(check(client), loop))
        await fail_to_close(client)

    try:
        await assert_freed_after_raising(
            offline_config(server.url), check_there_then_fail_to_close, raises=OSError
        )

        assert await asyncio.to_thread(server.wait_until_closed, 1) == 1
    finally:
        loop.call_soon_threadsafe(loop.stop)
        await asyncio.to_thread(thread.join, THREAD_TIMEOUT_SECONDS)
        loop.close()


def test_a_loop_closed_without_shutting_down_leaves_its_connection_to_the_garbage_collector(
    server: KeepAliveServer, client: Permit
) -> None:
    """The documented limit of a loop closed with ``loop.close()`` alone.

    Nothing can close a connection on a closed loop, so it stays open until the next request
    marks the session closed and the garbage collector frees the connection, which Python
    reports with a ResourceWarning. Running close() on the loop before closing it closes the
    connection instead (test_close_leaves_the_connection_of_an_idle_loop_to_that_loop).
    """
    assert run_on_a_loop_closed_without_shutting_down(check(client))
    assert server.wait_until_closed(1, timeout=0.2) == 0

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        assert asyncio.run(check(client))
        gc.collect()

    assert caught
    assert {warning.category for warning in caught} == {ResourceWarning}
    assert all("unclosed" in str(warning.message) for warning in caught)
    # The connection of the closed loop, and the one asyncio.run() closed as it ended.
    assert server.wait_until_closed(2) == 2


def test_close_closes_the_session_of_a_loop_closed_without_shutting_down(
    httpserver: HTTPServer, config: PermitConfig
) -> None:
    httpserver.expect_request("/allowed", method="POST").respond_with_json({"allow": True})
    client = Permit(config)
    assert run_on_a_loop_closed_without_shutting_down(check(client))

    asyncio.run(client.close())

    def drop() -> None:
        nonlocal client
        del client

    assert_nothing_reported_unclosed(drop)


def test_a_close_handed_to_a_loop_that_closes_first_leaves_nothing_unawaited(
    httpserver: HTTPServer, config: PermitConfig
) -> None:
    """A client collected on its running loop hands it the close, and the loop may stop first."""
    httpserver.expect_request("/allowed", method="POST").respond_with_json({"allow": True})
    client = Permit(config)
    loop = asyncio.new_event_loop()
    assert loop.run_until_complete(check(client))

    def drop_and_stop() -> None:
        nonlocal client
        del client
        loop.stop()

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        loop.call_soon(drop_and_stop)
        loop.run_forever()
        loop.close()
        gc.collect()
        # The next request marks the session of the closed loop closed.
        assert asyncio.run(check(Permit(config)))
        gc.collect()

    assert [f"{w.category.__name__}: {w.message}" for w in caught] == []


def test_a_client_dropped_after_its_loop_closed_without_shutting_down_reports_nothing(
    httpserver: HTTPServer, config: PermitConfig
) -> None:
    """Its session is kept until the next request, from any client, marks it closed."""
    httpserver.expect_request("/allowed", method="POST").respond_with_json({"allow": True})
    client = Permit(config)
    assert run_on_a_loop_closed_without_shutting_down(check(client))
    [entry] = client._pdp_sessions._sessions.values()
    session = weakref.ref(entry.session)
    del entry

    def drop() -> None:
        nonlocal client
        del client

    assert_nothing_reported_unclosed(drop)
    assert session() is not None

    assert asyncio.run(check(Permit(config)))
    gc.collect()

    assert session() is None


EXIT_SCRIPT = """
import asyncio
import sys
import threading

from permit import Permit

client = Permit(token="test-token", pdp=sys.argv[1], api_url=sys.argv[1])
loop = asyncio.new_event_loop()
check = client.check("user-1", "read", "document")
{use}
print("checked")
"""

EXIT_SCENARIOS = {
    "a loop still running in a daemon thread": """
threading.Thread(target=loop.run_forever, daemon=True).start()
assert asyncio.run_coroutine_threadsafe(check, loop).result(5)
""",
    "a loop that is not running": """
assert loop.run_until_complete(check)
""",
    "a loop closed without shutting down": """
assert loop.run_until_complete(check)
loop.close()
""",
    "a client dropped after its loop closed without shutting down": """
assert loop.run_until_complete(check)
loop.close()
del check, client
""",
}


@pytest.mark.parametrize("use", EXIT_SCENARIOS.values(), ids=EXIT_SCENARIOS.keys())
def test_a_client_never_closed_reports_nothing_unclosed_at_exit(
    server: KeepAliveServer, use: str
) -> None:
    """The interpreter's exit closes the sessions whose loop it finds still open.

    The script runs under Python's default warning filters, as an application does: they
    hide ResourceWarnings, but not what aiohttp logs about a session it finds unclosed.
    """
    script = EXIT_SCRIPT.format(use=textwrap.dedent(use))
    env = {
        name: value
        for name, value in os.environ.items()
        if name not in ("PYTHONWARNINGS", "PYTHONDEVMODE")
    }

    result = subprocess.run(
        [sys.executable, "-c", script, server.url],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )

    assert (result.returncode, result.stdout) == (0, "checked\n"), result.stderr
    reported = [
        line
        for line in result.stderr.splitlines()
        if "nclosed" in line or "Exception ignored" in line
    ]
    assert reported == []


FORK_SCRIPT = """
import asyncio
import os
import sys
import threading
import warnings

from permit import Permit

client = Permit(token="test-token", pdp=sys.argv[1], api_url=sys.argv[1])
loop = asyncio.new_event_loop()
threading.Thread(target=loop.run_forever, daemon=True).start()
check = client.check("user-1", "read", "document")
assert asyncio.run_coroutine_threadsafe(check, loop).result(5)
# Python 3.12+ warns that forking a process that runs threads can deadlock the child.
warnings.simplefilter("ignore", DeprecationWarning)
pid = os.fork()
if pid == 0:
    print("child:", asyncio.run(client.check("user-1", "read", "document")), flush=True)
    asyncio.run(client.close())
    print("child closed", flush=True)
    sys.exit(0)
_, status = os.waitpid(pid, 0)
print("child exit status:", status)
"""


@pytest.mark.skipif(sys.platform == "win32", reason="os.fork")
def test_a_forked_child_leaves_the_parent_sessions_alone(server: KeepAliveServer) -> None:
    """The parent's loop does not run in the child, so close() must not wait for it there."""
    env = {
        name: value
        for name, value in os.environ.items()
        if name not in ("PYTHONWARNINGS", "PYTHONDEVMODE")
    }

    result = subprocess.run(
        [
            sys.executable,
            "-c",
            FORK_SCRIPT,
            server.url,
        ],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )

    assert (result.returncode, result.stderr) == (0, "")
    assert result.stdout == "child: True\nchild closed\nchild exit status: 0\n"
    # The parent's connection and the child's, which the child's asyncio.run() closed.
    assert server.opened == 2
