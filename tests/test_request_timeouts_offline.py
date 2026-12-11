"""Offline tests of a request that takes longer than ``api_timeout`` or ``pdp_timeout`` (PER-18035).

aiohttp ends such a request with a bare ``asyncio.TimeoutError``, which is not an
``aiohttp.ClientError``. The SDK raises it as a ``PermitConnectionError`` that names the
request and the timeout, chained from the timeout, and logs it at ERROR.

Every request goes to a local server that stalls in one of four ways: it accepts the
connection and never answers; it sends a 200 status line and headers, then never sends the
body; it does the same with an error status; or the connection never opens, because the
host name's lookup never returns. Each test sends every kind of request the SDK makes at
once, through the async or the blocking client, so the timeouts run out together: the five
PDP decision queries and ``filter_objects()``, a request of each HTTP method to the Permit
API, one to the PDP API, and a facts request sent through the PDP.
"""

import asyncio
import contextlib
import functools
import socket
import socketserver
import threading
import time
import traceback
from collections.abc import Awaitable, Callable, Generator, Iterator
from concurrent.futures import ThreadPoolExecutor
from typing import Any, ClassVar, NamedTuple, TypedDict, cast

import aiohttp
import pytest
from loguru import logger
from typing_extensions import Unpack

from permit import Permit, PermitConfig
from permit.api.base import SimpleHttpClient
from permit.config import LoggerConfig
from permit.exceptions import PermitConnectionError
from permit.sync import Permit as SyncPermit
from permit.utils.sdk_logger import sdk_logger
from tests.utils import FACTS, chained_exceptions, offline_config

SENTINEL = "permit_key_SENTINEL_5b1e0c9d7a3f42e8b6d4c2a0f9e8d7c6"
TIMEOUT = 1
# How much later than its timeout a request may end: the timeout, not the server, ends it.
SLACK_SECONDS = 4.0
# The longest the server keeps a connection open. A client that ignored its timeout gets a
# closed connection then, and the test fails instead of hanging.
SERVER_SECONDS = 10.0
STALLED_HOST = "permit-pdp.invalid"
URL_USER = "proxy-user-7c1d"
URL_PASSWORD = "proxy-pass-3e9a"
CLIENT_CLASSES = [pytest.param(Permit, id="async"), pytest.param(SyncPermit, id="sync")]

_HEAD_ENDS = (b"\r\n", b"\n", b"")
_BODY_STALLS = b"Content-Type: application/json\r\nContent-Length: 64\r\n\r\n"
_FIRST_BYTES = {
    "silent": b"",
    "stalled-body": b"HTTP/1.1 200 OK\r\n" + _BODY_STALLS,
    "stalled-error-body": b"HTTP/1.1 502 Bad Gateway\r\n" + _BODY_STALLS,
}


class _StallingHandler(socketserver.StreamRequestHandler):
    """Reads a request, sends the server's first bytes, and waits for the client to close."""

    timeout: ClassVar[float | None] = SERVER_SECONDS

    def handle(self) -> None:
        server = cast("_StallingServer", self.server)
        request_line = self.rfile.readline().decode("latin-1")
        length = 0
        line = self.rfile.readline()
        while line not in _HEAD_ENDS:
            name, _, value = line.decode("latin-1").partition(":")
            if name.strip().lower() == "content-length":
                length = int(value)
            line = self.rfile.readline()
        self.rfile.read(length)
        method, target, _ = request_line.split(" ", 2)
        server.record(method, target.partition("?")[0])
        self.wfile.write(server.first_bytes)
        self.wfile.flush()
        with contextlib.suppress(OSError):
            self.rfile.read(1)


class _StallingServer(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True
    # Room for every connection a test opens at once: past socketserver's default of 5, the
    # OS may refuse a connection before the server accepts it.
    request_queue_size = 64

    def __init__(self, first_bytes: bytes) -> None:
        super().__init__(("127.0.0.1", 0), _StallingHandler)
        self.first_bytes = first_bytes
        self._lock = threading.Lock()
        self._requests: list[tuple[str, str]] = []

    def record(self, method: str, path: str) -> None:
        with self._lock:
            self._requests.append((method, path))

    @property
    def requests(self) -> list[tuple[str, str]]:
        """The method and path of each request the server read."""
        with self._lock:
            return list(self._requests)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server_address[1]}"


@contextlib.contextmanager
def stalling_server(first_bytes: bytes) -> Generator[_StallingServer, None, None]:
    server = _StallingServer(first_bytes)
    # A short poll interval: shutdown() waits for the next poll.
    thread = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()


@contextlib.contextmanager
def stalled_lookups(monkeypatch: pytest.MonkeyPatch) -> Generator[None, None, None]:
    """Make the lookup of ``STALLED_HOST`` wait until the test ends, then fail."""
    release = threading.Event()
    resolve = socket.getaddrinfo

    def getaddrinfo(
        host: bytes | str | None,
        *args: Any,
        **kwargs: Any,
    ) -> Any:  # noqa: ANN401 - as socket's
        if host == STALLED_HOST:
            release.wait(SERVER_SECONDS)
            raise socket.gaierror(socket.EAI_NONAME, "stalled on purpose")
        return resolve(host, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    try:
        yield
    finally:
        release.set()


class Case(NamedTuple):
    """A request the SDK makes: the call that makes it, and its method and path."""

    id: str
    call: Callable[[Permit], object]
    method: str
    path: str
    # Made by a client with proxy_facts_via_pdp on.
    proxied: bool = False


CASES = [
    Case("check", lambda p: p.check("user-1", "read", "document"), "POST", "/allowed"),
    Case(
        "bulk_check",
        lambda p: p.bulk_check([{"user": "user-1", "action": "read", "resource": "document"}]),
        "POST",
        "/allowed/bulk",
    ),
    Case(
        "filter_objects",
        lambda p: p.filter_objects("user-1", "read", {}, [{"type": "document", "key": "d-1"}]),
        "POST",
        "/allowed/bulk",
    ),
    Case(
        "authorized_users",
        lambda p: p.authorized_users("read", "document"),
        "POST",
        "/authorized_users",
    ),
    Case(
        "get_user_permissions",
        lambda p: p.get_user_permissions("user-1"),
        "POST",
        "/user-permissions",
    ),
    Case("get_user_tenants", lambda p: p.get_user_tenants("user-1"), "POST", "/user-tenants"),
    Case(
        "pdp_api",
        lambda p: p.pdp_api.role_assignments.list(),
        "GET",
        "/local/role_assignments",
    ),
    Case("api-get", lambda p: p.api.users.list(), "GET", f"{FACTS}/users"),
    Case("api-post", lambda p: p.api.users.create({"key": "user-1"}), "POST", f"{FACTS}/users"),
    Case(
        "api-patch",
        lambda p: p.api.users.update("user-1", {"first_name": "Ada"}),
        "PATCH",
        f"{FACTS}/users/user-1",
    ),
    Case("api-put", lambda p: p.api.users.sync({"key": "user-1"}), "PUT", f"{FACTS}/users/user-1"),
    Case("api-delete", lambda p: p.api.users.delete("user-1"), "DELETE", f"{FACTS}/users/user-1"),
    Case(
        "facts-via-pdp",
        lambda p: p.api.users.create({"key": "user-1"}),
        "POST",
        "/facts/users",
        proxied=True,
    ),
    Case(
        "check_url",
        lambda p: p.check_url("user-1", "GET", "https://app.example.com/d-1", "default"),
        "POST",
        "/allowed_url",
    ),
    Case(
        "check_all_tenants",
        lambda p: p.check_all_tenants("user-1", "read", "document"),
        "POST",
        "/allowed/all-tenants",
    ),
]
# users.delete() reads no body from a 2xx answer, so a body that never comes cannot hold it up.
STALLED_BODY_CASES = [case for case in CASES if case.id != "api-delete"]
# get_user_permissions() raises for an error status without reading the body.
STALLED_ERROR_BODY_CASES = [case for case in CASES if case.id != "get_user_permissions"]

STALLS = [
    pytest.param("silent", CASES, id="no-answer"),
    pytest.param("stalled-body", STALLED_BODY_CASES, id="headers-then-stall"),
    pytest.param("stalled-error-body", STALLED_ERROR_BODY_CASES, id="error-headers-then-stall"),
    pytest.param("lookup", CASES, id="connection-never-opens"),
]


class Timeouts(TypedDict, total=False):
    """The request timeouts a test sets, in seconds, as PermitConfig takes them."""

    api_timeout: int
    pdp_timeout: int


def config_for(url: str, *, proxied: bool = False, **timeouts: Unpack[Timeouts]) -> PermitConfig:
    """A config for an API and PDP at ``url``, its context already resolved, logging on."""
    return PermitConfig(
        token=SENTINEL,
        api_url=url,
        pdp=url,
        api_context=offline_config(url).api_context,
        proxy_facts_via_pdp=proxied,
        log=LoggerConfig(enable=True),
        **timeouts,
    )


class Outcome(NamedTuple):
    """What a call raised, if anything, and how long it took."""

    error: BaseException | None
    seconds: float


async def outcome_of(call: Callable[[], object]) -> Outcome:
    """The outcome of a call of the async client."""
    started = time.monotonic()
    try:
        await cast("Awaitable[object]", call())
    except Exception as error:
        return Outcome(error, time.monotonic() - started)
    return Outcome(None, time.monotonic() - started)


def blocking_outcome_of(call: Callable[[], object]) -> Outcome:
    """The outcome of a call of the blocking client."""
    started = time.monotonic()
    try:
        call()
    except Exception as error:
        return Outcome(error, time.monotonic() - started)
    return Outcome(None, time.monotonic() - started)


async def outcomes(
    client_class: type[Permit], url: str, cases: list[Case], **timeouts: Unpack[Timeouts]
) -> dict[str, Outcome]:
    """Make each case's request at once, through a client of ``client_class`` per kind."""
    clients = {
        proxied: client_class(config_for(url, proxied=proxied, **timeouts))
        for proxied in (False, True)
    }

    def call_of(case: Case) -> Callable[[], object]:
        return functools.partial(case.call, clients[case.proxied])

    try:
        if client_class is SyncPermit:
            with ThreadPoolExecutor(len(cases)) as pool:
                results = list(pool.map(lambda case: blocking_outcome_of(call_of(case)), cases))
        else:
            results = await asyncio.gather(*(outcome_of(call_of(case)) for case in cases))
    finally:
        for client in clients.values():
            closed = client.close()
            if isinstance(closed, Awaitable):
                await closed
    return {case.id: result for case, result in zip(cases, results, strict=True)}


@pytest.fixture
def sdk_errors() -> Iterator[list[str]]:
    """The messages of the ERROR records the SDK logs during the test."""
    saved = vars(sdk_logger).copy()
    messages: list[str] = []
    sink_id = logger.add(
        lambda message: messages.append(message.record["message"]),
        level="ERROR",
        filter="permit",
    )
    yield messages
    logger.remove(sink_id)
    vars(sdk_logger).update(saved)


@pytest.mark.parametrize(("stall", "cases"), STALLS)
@pytest.mark.parametrize("client_class", CLIENT_CLASSES)
async def test_a_request_that_takes_longer_than_its_timeout_raises_permit_connection_error(
    client_class: type[Permit],
    stall: str,
    cases: list[Case],
    monkeypatch: pytest.MonkeyPatch,
    sdk_errors: list[str],
) -> None:
    with stalling_server(_FIRST_BYTES.get(stall, b"")) as server, stalled_lookups(monkeypatch):
        url = f"http://{STALLED_HOST}" if stall == "lookup" else server.url
        results = await outcomes(client_class, url, cases, api_timeout=TIMEOUT, pdp_timeout=TIMEOUT)
        requests = server.requests

    for case in cases:
        error, seconds = results[case.id]
        request = f"{case.method} {url}{case.path}"
        assert isinstance(error, PermitConnectionError), (case.id, repr(error))
        # What such a timeout raised before 3.1.0, so a handler written for that catches it.
        assert isinstance(error, asyncio.TimeoutError), (case.id, repr(error))
        message = str(error)
        assert request in message, (case.id, message)
        assert f"timed out after {TIMEOUT} s" in message, (case.id, message)
        # Chained from aiohttp's timeout, which is not one of aiohttp's own errors.
        assert isinstance(error.__cause__, asyncio.TimeoutError), (case.id, error.__cause__)
        assert not isinstance(error.__cause__, aiohttp.ClientError), case.id
        assert "not attached" not in str(error.__cause__), case.id
        assert error.original_error is None, case.id
        assert SENTINEL not in "".join(traceback.format_exception(error)), case.id
        # The client's timeout ended it, not the server or aiohttp's default of five minutes.
        assert TIMEOUT - 0.05 <= seconds < TIMEOUT + SLACK_SECONDS, (case.id, seconds)
        assert any(request in logged and "timed out" in logged for logged in sdk_errors), case.id
    assert SENTINEL not in "".join(sdk_errors)
    if stall == "lookup":
        assert requests == []
    else:
        assert sorted(requests) == sorted((case.method, case.path) for case in cases)


@pytest.mark.parametrize("client_class", CLIENT_CLASSES)
async def test_the_message_names_aiohttp_s_default_timeout_when_none_is_set(
    client_class: type[Permit], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without api_timeout and pdp_timeout, a request may take up to aiohttp's five minutes.

    The test shortens aiohttp's default to keep the wait short: the sessions read it when
    they are created.
    """
    monkeypatch.setattr(
        aiohttp.client, "DEFAULT_TIMEOUT", aiohttp.ClientTimeout(total=TIMEOUT, sock_connect=30)
    )
    cases = [case for case in CASES if case.id in {"check", "api-get"}]
    with stalling_server(_FIRST_BYTES["silent"]) as server:
        results = await outcomes(client_class, server.url, cases)

    for case in cases:
        error = results[case.id].error
        assert isinstance(error, PermitConnectionError), (case.id, repr(error))
        assert f"timed out after {TIMEOUT} s" in str(error), case.id
        assert "aiohttp's default timeout" in str(error), case.id
        assert isinstance(error.__cause__, asyncio.TimeoutError), case.id


@pytest.mark.parametrize("case", [CASES[0], CASES[7]], ids=["check", "api-get"])
async def test_a_timeout_the_application_sets_around_a_call_still_raises_timeout_error(
    case: Case,
) -> None:
    """The SDK converts only its own requests' timeouts, never a cancellation from outside."""
    with stalling_server(_FIRST_BYTES["silent"]) as server:
        client = Permit(config_for(server.url))
        try:
            with pytest.raises(asyncio.TimeoutError):
                await asyncio.wait_for(cast("Awaitable[object]", case.call(client)), 0.5)
        finally:
            await client.close()


async def test_aiohttp_s_own_timeout_errors_stay_attached_as_the_original_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A ``ConnectionTimeoutError`` is an ``aiohttp.ClientError`` and a ``TimeoutError``.

    The SDK raises it as it raises any aiohttp error, with the error as ``original_error``.
    aiohttp raises it when its connector times out, as with a ``connect`` timeout.
    """

    async def time_out(*_: object, **__: object) -> None:
        raise TimeoutError

    monkeypatch.setattr(aiohttp.BaseConnector, "connect", time_out)
    with stalling_server(_FIRST_BYTES["silent"]) as server:
        results = await outcomes(
            Permit, server.url, CASES, api_timeout=TIMEOUT, pdp_timeout=TIMEOUT
        )

    for case in CASES:
        error = results[case.id].error
        assert isinstance(error, PermitConnectionError), (case.id, repr(error))
        assert isinstance(error.original_error, aiohttp.ConnectionTimeoutError), case.id
        assert error.__cause__ is error.original_error, case.id
        assert isinstance(error.__cause__, asyncio.TimeoutError), case.id
        # As before 3.1.0: only a bare timeout raised a TimeoutError then.
        assert not isinstance(error, asyncio.TimeoutError), case.id
        assert "timed out after" not in str(error), case.id


async def test_a_timeout_the_api_key_cannot_be_removed_from_is_not_chained(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("permit.exceptions.scrub_request_info", lambda *_, **__: False)
    cases = [case for case in CASES if case.id in {"check", "api-get"}]
    with stalling_server(_FIRST_BYTES["silent"]) as server:
        results = await outcomes(
            Permit, server.url, cases, api_timeout=TIMEOUT, pdp_timeout=TIMEOUT
        )

    for case in cases:
        error = results[case.id].error
        assert isinstance(error, PermitConnectionError), (case.id, repr(error))
        assert isinstance(error, asyncio.TimeoutError), (case.id, repr(error))
        replacement = error.__cause__
        assert isinstance(replacement, asyncio.TimeoutError), case.id
        assert "could not be removed" in str(replacement), case.id
        # Neither aiohttp's timeout nor the cancellation under it is reachable.
        assert chained_exceptions(error) == [error, replacement], case.id


async def test_the_stand_in_for_an_aiohttp_timeout_error_left_out_is_a_timeout_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An aiohttp timeout error the API key cannot be removed from is left out, as any is.

    Its stand-in is an ``aiohttp.ClientError`` and an ``asyncio.TimeoutError`` too, so
    ``isinstance(error.__cause__, asyncio.TimeoutError)`` still tells the timeout apart.
    """

    async def time_out(*_: object, **__: object) -> None:
        raise TimeoutError

    monkeypatch.setattr(aiohttp.BaseConnector, "connect", time_out)
    monkeypatch.setattr("permit.exceptions.scrub_request_info", lambda *_, **__: False)
    cases = [case for case in CASES if case.id in {"check", "api-get"}]
    with stalling_server(_FIRST_BYTES["silent"]) as server:
        results = await outcomes(
            Permit, server.url, cases, api_timeout=TIMEOUT, pdp_timeout=TIMEOUT
        )

    for case in cases:
        error = results[case.id].error
        assert isinstance(error, PermitConnectionError), (case.id, repr(error))
        replacement = error.original_error
        assert isinstance(replacement, aiohttp.ClientError), (case.id, repr(replacement))
        assert isinstance(replacement, asyncio.TimeoutError), (case.id, repr(replacement))
        assert "ConnectionTimeoutError, not attached" in str(replacement), case.id
        assert error.__cause__ is replacement, case.id
        # Neither aiohttp's timeout error nor what is chained under it is reachable.
        assert chained_exceptions(error) == [error, replacement], case.id


class AppError(Exception):
    """An application's exception that holds the key."""

    def __init__(self) -> None:
        super().__init__(f"the application's own text, with the key {SENTINEL}")


@pytest.mark.parametrize("case", [CASES[0], CASES[7]], ids=["check", "api-get"])
async def test_an_exception_the_application_is_handling_is_left_alone(case: Case) -> None:
    """A call made while the application handles an exception that holds the key.

    The SDK leaves that exception as it is, and still chains the timeout: the key in the
    application's exception does not make it leave the timeout out.
    """
    handled = AppError()
    with stalling_server(_FIRST_BYTES["silent"]) as server:
        client = Permit(config_for(server.url, api_timeout=TIMEOUT, pdp_timeout=TIMEOUT))
        try:
            try:
                raise handled
            except AppError:
                with pytest.raises(PermitConnectionError) as caught:
                    await cast("Awaitable[object]", case.call(client))
        finally:
            await client.close()

    assert handled.args == (f"the application's own text, with the key {SENTINEL}",)
    assert isinstance(caught.value.__cause__, asyncio.TimeoutError)
    assert "not attached" not in str(caught.value.__cause__)


async def test_a_timeout_given_to_a_request_is_the_one_its_error_names() -> None:
    """A request's own ``timeout`` goes over the client's; aiohttp takes a number of seconds."""
    with stalling_server(_FIRST_BYTES["silent"]) as server:
        client = SimpleHttpClient({"base_url": f"{server.url}/", "headers": {}}, timeout=30)
        try:
            with pytest.raises(PermitConnectionError) as caught:
                await client.get("/probe", model=dict, timeout=TIMEOUT)
        finally:
            await client._sessions.close()

    assert f"GET {server.url}/probe timed out after {TIMEOUT} s before" in str(caught.value)
    assert isinstance(caught.value.__cause__, asyncio.TimeoutError)


async def test_a_timeout_error_shows_the_request_url_without_its_credentials(
    sdk_errors: list[str],
) -> None:
    """A SimpleHttpClient without an Authorization header sends a URL's credentials.

    aiohttp sends them as basic auth. The error's message and its ERROR record name the
    request by its URL without them.
    """
    with stalling_server(_FIRST_BYTES["silent"]) as server:
        address = server.url.removeprefix("http://")
        base_url = f"http://{URL_USER}:{URL_PASSWORD}@{address}/"
        client = SimpleHttpClient({"base_url": base_url, "headers": {}}, timeout=TIMEOUT)
        try:
            with pytest.raises(PermitConnectionError) as caught:
                await client.get("/probe", model=dict)
        finally:
            await client._sessions.close()
        requests = server.requests

    assert requests == [("GET", "/probe")]
    message = str(caught.value)
    assert f"GET {server.url}/probe timed out after {TIMEOUT} s before" in message
    assert any(f"GET {server.url}/probe timed out" in logged for logged in sdk_errors)
    for credential in (URL_USER, URL_PASSWORD):
        assert credential not in message
        assert credential not in "".join(sdk_errors)
