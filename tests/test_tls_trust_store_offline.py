"""Offline tests of ``PermitConfig.ssl_context``, the trust store of the SDK's HTTPS requests.

PER-17739. Every request goes to a local HTTPS server that keeps its connections open, and
whose certificate is signed by a throwaway CA that trustme makes in memory. For each owner
of a session (the Permit API, Elements, the PDP decision routes, the PDP API, and facts
proxied through the PDP), through the async and the blocking client, and through each of
those objects built on its own from a config:

- the default config, with no ``ssl_context``, trusts Python's default store, which lacks
  the CA: the call raises ``PermitConnectionError`` with aiohttp's certificate error, and
  no request, which would carry the API key, reaches the server;
- a context that trusts the CA succeeds, and the request reaches the server;
- a context that trusts another CA is rejected as the default is.

The contexts trust their CA alone (``cadata`` skips the default store), so a call that
succeeds proves the SDK used the given context. The tests also check that every session
a client opens uses the context (one per event loop, and new ones after ``close()``),
that the calls of a client share one TLS connection, that the client ``wait_for_sync()``
yields uses it, that a plain-HTTP PDP stays reachable, that the config keeps the context it
is given and accepts a subclass of ``ssl.SSLContext``, that a value of another type, a
server context, or a context that does not verify the server's certificate or hostname
fails when the client is built, that such a context fails when a client or an owner on its
own is built from a config whose validator never saw it, that no module of the SDK but its
sessions module builds an aiohttp session or connector, and that no request sets a TLS
option of its own (``ssl``, ``verify_ssl``, ``ssl_context``, ``fingerprint`` or
``server_hostname``), which would replace the context for that request: so no request can
go around the context. A connection aiohttp closes before the session does, which the server
closes late, is aborted when the client closes, not left open past the event loop
(PER-21273).
"""

import ast
import asyncio
import contextlib
import gc
import http.server
import inspect
import json
import socket
import socketserver
import ssl
import threading
import time
import warnings
from collections.abc import Awaitable, Callable, Generator, Iterator
from functools import partial
from http import HTTPStatus
from operator import attrgetter
from pathlib import Path
from typing import Any, NamedTuple, cast
from urllib.parse import urlsplit

import aiohttp
import pytest
import trustme
from pydantic import ValidationError

import permit
from permit import Permit, PermitConfig
from permit.api.api_client import PermitApiClient
from permit.api.elements import ElementsApi, SyncElementsApi
from permit.api.sync_api_client import SyncPermitApiClient
from permit.enforcement.enforcer import Enforcer, SyncEnforcer
from permit.exceptions import PermitConnectionError
from permit.pdp_api.pdp_api_client import PermitPdpApiClient, SyncPDPApi
from permit.sync import Permit as SyncPermit
from permit.utils import http_sessions
from tests.facts_methods import USER
from tests.utils import FACTS, offline_config

FLAVOURS = ["async", "sync"]
# The address the server listens on, and the name its certificate is issued for.
HOST = "127.0.0.1"
# How long the server waits for a client to complete a TLS handshake.
HANDSHAKE_TIMEOUT_SECONDS = 5


class Case(NamedTuple):
    """A call to one owner of a session, and the request it sends."""

    owner: str
    """The client attribute that owns the session, or "enforcer" for the client's checks."""
    method: str
    """The method's dotted path under ``owner``."""
    args: tuple[Any, ...]
    route: tuple[str, str]
    """The HTTP method and path of the request the call sends."""
    response: object
    proxy_facts_via_pdp: bool = False


CASES = {
    "api": Case("api", "users.get", ("alice",), ("GET", f"{FACTS}/users/alice"), USER),
    "elements": Case(
        "elements",
        "login_as",
        ("alice", "acme"),
        ("POST", "/v2/auth/elements_login_as"),
        {"redirect_url": "https://app.example.com/login?token=abc", "token": "abc"},
    ),
    "enforcer": Case(
        "enforcer", "check", ("alice", "read", "document"), ("POST", "/allowed"), {"allow": True}
    ),
    "pdp_api": Case("pdp_api", "role_assignments.list", (), ("GET", "/local/role_assignments"), []),
    "facts_via_pdp": Case(
        "api",
        "users.get",
        ("alice",),
        ("GET", "/facts/users/alice"),
        USER,
        proxy_facts_via_pdp=True,
    ),
}
cases = pytest.mark.parametrize("case", CASES.values(), ids=CASES.keys())
flavours = pytest.mark.parametrize("flavour", FLAVOURS)

# The class of each owner when it is built on its own from a config: (async, blocking).
STANDALONE: dict[str, tuple[type[Any], type[Any]]] = {
    "api": (PermitApiClient, SyncPermitApiClient),
    "elements": (ElementsApi, SyncElementsApi),
    "enforcer": (Enforcer, SyncEnforcer),
    "pdp_api": (PermitPdpApiClient, SyncPDPApi),
}


# --- certificates and the HTTPS server ------------------------------------------------


@pytest.fixture(scope="module")
def ca() -> trustme.CA:
    """The CA that signs the server's certificate."""
    return trustme.CA()


@pytest.fixture(scope="module")
def other_ca() -> trustme.CA:
    """A CA that signs nothing the server holds."""
    return trustme.CA()


def trusting(authority: trustme.CA) -> ssl.SSLContext:
    """A client context that trusts ``authority`` alone: ``cadata`` skips the default store."""
    return ssl.create_default_context(cadata=authority.cert_pem.bytes().decode("ascii"))


class KeepAliveServer(socketserver.ThreadingTCPServer):
    """A local HTTP server, HTTPS when given an ``ssl_context``, that keeps connections open.

    It answers each request with the JSON body ``responses`` holds for its method and path,
    or 404, and logs the method and path in ``requests``. ``connections`` counts the
    connections it accepted, after their TLS handshake on HTTPS.

    It keeps connections open so that aiohttp pools them, unless ``closes_after_answer`` is
    set: then it answers ``Connection: close`` and closes each connection after its answer.
    It closes its side of a connection ``close_delay`` seconds after the client is done with
    it, as the answer to a TLS shutdown takes a round trip from a remote server.
    """

    daemon_threads = True
    # A client may keep a connection open: closing the server does not wait for its thread.
    block_on_close = False

    def __init__(self, ssl_context: ssl.SSLContext | None) -> None:
        super().__init__((HOST, 0), _KeepAliveHandler)
        self.ssl_context = ssl_context
        self.responses: dict[tuple[str, str], object] = {}
        self.connections = 0
        self.closes_after_answer = False
        self.close_delay = 0.0
        self._lock = threading.Lock()
        self._requests: list[tuple[str, str]] = []

    @property
    def url(self) -> str:
        scheme = "http" if self.ssl_context is None else "https"
        return f"{scheme}://{HOST}:{self.server_address[1]}"

    def record(self, method: str, path: str) -> None:
        with self._lock:
            self._requests.append((method, path))

    @property
    def requests(self) -> list[tuple[str, str]]:
        """The method and path of each request the server read."""
        with self._lock:
            return list(self._requests)

    def clear(self) -> None:
        self.responses.clear()
        self.connections = 0
        self.closes_after_answer = False
        self.close_delay = 0.0
        with self._lock:
            self._requests.clear()

    def get_request(self) -> tuple[socket.socket, Any]:
        """Accept a connection, and complete its TLS handshake when the server is HTTPS.

        A failed handshake, as when the client does not trust the certificate, raises an
        ``OSError``, on which ``socketserver`` drops the connection.
        """
        connection, address = super().get_request()
        if self.ssl_context is not None:
            # A client that stalls in the handshake holds up the next one, and shutdown(),
            # for this long at most.
            connection.settimeout(HANDSHAKE_TIMEOUT_SECONDS)
            connection = self.ssl_context.wrap_socket(connection, server_side=True)
            connection.settimeout(None)
        self.connections += 1
        return connection, address

    def shutdown_request(self, request: Any) -> None:  # noqa: ANN401 - socketserver's type
        time.sleep(self.close_delay)
        super().shutdown_request(request)


class _KeepAliveHandler(http.server.BaseHTTPRequestHandler):
    # HTTP/1.1 keeps the connection open after a response that gives its length.
    protocol_version = "HTTP/1.1"
    # The headers and the body go out in two writes: without this, Nagle's algorithm holds
    # the body back until the client acknowledges the headers.
    disable_nagle_algorithm = True

    def _respond(self) -> None:
        server = cast("KeepAliveServer", self.server)
        route = (self.command, urlsplit(self.path).path)
        server.record(*route)
        self.rfile.read(int(self.headers.get("Content-Length", "0")))
        if route in server.responses:
            status, answer = HTTPStatus.OK, server.responses[route]
        else:
            status, answer = HTTPStatus.NOT_FOUND, {"detail": f"No response is set for {route}"}
        body = json.dumps(answer).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        if server.closes_after_answer:
            self.send_header("Connection", "close")
            self.close_connection = True
        self.end_headers()
        self.wfile.write(body)

    # http.server dispatches a request to the do_<METHOD> attribute; the cases send these two.
    do_GET = do_POST = _respond  # noqa: N815

    def log_request(self, code: int | str = "-", size: int | str = "-") -> None:
        """Write no line per request, which ``requests`` logs; errors still go to stderr."""


@contextlib.contextmanager
def running(ssl_context: ssl.SSLContext | None) -> Generator[KeepAliveServer, None, None]:
    """A ``KeepAliveServer`` that serves from a thread of its own until the block ends."""
    with KeepAliveServer(ssl_context) as server:
        # A short poll interval: shutdown() waits for the next poll.
        thread = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join()


@pytest.fixture(scope="module")
def https_server(ca: trustme.CA) -> Iterator[KeepAliveServer]:
    server_context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    ca.issue_cert(HOST).configure_cert(server_context)
    with running(server_context) as server:
        yield server


@pytest.fixture
def server(https_server: KeepAliveServer) -> KeepAliveServer:
    """The HTTPS server, with no responses and an empty log."""
    https_server.clear()
    return https_server


@pytest.fixture
def http_server() -> Iterator[KeepAliveServer]:
    """A plain-HTTP server."""
    with running(None) as server:
        yield server


def tls_config(
    server: KeepAliveServer,
    ssl_context: ssl.SSLContext | None,
    *,
    proxy_facts_via_pdp: bool = False,
    pdp: str | None = None,
) -> PermitConfig:
    """An offline config for the API at ``server``, and the PDP there too unless ``pdp`` is given.

    ``ssl_context`` None leaves the field out, as a config written before it existed does.
    """
    url = server.url
    assert url.startswith("https://")
    offline = offline_config(url)
    options: dict[str, Any] = {} if ssl_context is None else {"ssl_context": ssl_context}
    return PermitConfig(
        token=offline.token,
        api_url=offline.api_url,
        pdp=offline.pdp if pdp is None else pdp,
        api_context=offline.api_context,
        proxy_facts_via_pdp=proxy_facts_via_pdp,
        **options,
    )


def serve(server: KeepAliveServer, case: Case) -> None:
    server.responses[case.route] = case.response


# --- calls through a client, and through an owner built on its own ----------------------


def bound_method(client: object, case: Case) -> Callable[..., object]:
    owner = client if case.owner == "enforcer" else getattr(client, case.owner)
    method: Callable[..., object] = attrgetter(case.method)(owner)
    return method


async def _call_async_client(config: PermitConfig, case: Case) -> object:
    async with Permit(config) as client:
        return await cast("Awaitable[object]", bound_method(client, case)(*case.args))


def call_client(config: PermitConfig, flavour: str, case: Case) -> object:
    """Make ``case``'s call on a new async or blocking client, then close it."""
    if flavour == "async":
        return asyncio.run(_call_async_client(config, case))
    with SyncPermit(config) as client:
        result = bound_method(client, case)(*case.args)
    assert not inspect.isawaitable(result)
    return result


async def _await(call: Callable[..., Awaitable[object]], *args: object) -> object:
    return await call(*args)


def call_standalone(config: PermitConfig, flavour: str, case: Case) -> object:
    """Make ``case``'s call on its owner built on its own from ``config``."""
    async_class, sync_class = STANDALONE[case.owner]
    if flavour == "async":
        method = attrgetter(case.method)(async_class(config))
        return asyncio.run(_await(method, *case.args))
    result = attrgetter(case.method)(sync_class(config))(*case.args)
    assert not inspect.isawaitable(result)
    return result


Caller = Callable[[PermitConfig, str, Case], object]
CALLERS: dict[str, Caller] = {"client": call_client, "standalone": call_standalone}
callers = pytest.mark.parametrize("caller", CALLERS.values(), ids=CALLERS.keys())


def assert_rejected_before_any_request(
    raised: pytest.ExceptionInfo[PermitConnectionError], server: KeepAliveServer
) -> None:
    """The call failed on the server's certificate, before it sent the request."""
    assert type(raised.value) is PermitConnectionError
    assert isinstance(raised.value.original_error, aiohttp.ClientConnectorCertificateError)
    assert "CERTIFICATE_VERIFY_FAILED" in str(raised.value)
    assert server.requests == []


# --- each owner of a session, through each client ---------------------------------------


@callers
@flavours
@cases
def test_a_context_that_trusts_the_servers_ca_reaches_it(
    *,
    server: KeepAliveServer,
    ca: trustme.CA,
    case: Case,
    flavour: str,
    caller: Caller,
) -> None:
    serve(server, case)
    config = tls_config(server, trusting(ca), proxy_facts_via_pdp=case.proxy_facts_via_pdp)

    result = caller(config, flavour, case)

    assert server.requests == [case.route]
    if case.owner == "enforcer":
        assert result is True


@callers
@flavours
@cases
def test_the_default_trust_store_rejects_the_servers_certificate(
    *, server: KeepAliveServer, case: Case, flavour: str, caller: Caller
) -> None:
    serve(server, case)
    config = tls_config(server, None, proxy_facts_via_pdp=case.proxy_facts_via_pdp)
    assert config.ssl_context is None

    with pytest.raises(PermitConnectionError) as raised:
        caller(config, flavour, case)

    assert_rejected_before_any_request(raised, server)


@callers
@flavours
@cases
def test_a_context_that_trusts_another_ca_rejects_the_servers_certificate(
    *,
    server: KeepAliveServer,
    other_ca: trustme.CA,
    case: Case,
    flavour: str,
    caller: Caller,
) -> None:
    serve(server, case)
    config = tls_config(server, trusting(other_ca), proxy_facts_via_pdp=case.proxy_facts_via_pdp)

    with pytest.raises(PermitConnectionError) as raised:
        caller(config, flavour, case)

    assert_rejected_before_any_request(raised, server)


# --- every session a client opens -----------------------------------------------------


CHECK = CASES["enforcer"]
API = CASES["api"]


def test_every_session_the_async_client_opens_uses_the_context(
    server: KeepAliveServer, ca: trustme.CA
) -> None:
    """One session per event loop and per owner kind, and new ones after ``close()``."""
    serve(server, CHECK)
    serve(server, API)
    client = Permit(tls_config(server, trusting(ca)))

    async def call_close_and_call_again() -> None:
        assert await client.check(*CHECK.args) is True
        await client.api.users.get(*API.args)
        await client.close()
        assert await client.check(*CHECK.args) is True
        await client.api.users.get(*API.args)
        await client.close()

    asyncio.run(call_close_and_call_again())
    asyncio.run(call_close_and_call_again())

    assert server.requests == [CHECK.route, API.route] * 4


def test_every_session_the_blocking_client_opens_uses_the_context(
    server: KeepAliveServer, ca: trustme.CA
) -> None:
    """``close()`` stops the client's loop: the next call opens sessions on a new one."""
    serve(server, CHECK)
    serve(server, API)
    client = SyncPermit(tls_config(server, trusting(ca)))

    for _ in range(2):
        assert client.check(*CHECK.args) is True
        client.api.users.get(*API.args)
        client.close()

    assert server.requests == [CHECK.route, API.route] * 2


async def _check_twice_async(config: PermitConfig) -> list[bool]:
    async with Permit(config) as client:
        return [await client.check(*CHECK.args) for _ in range(2)]


@flavours
def test_the_calls_of_a_client_share_one_tls_connection(
    server: KeepAliveServer, ca: trustme.CA, flavour: str
) -> None:
    """Both calls go over one connection, which neither the client nor the server closes."""
    serve(server, CHECK)
    config = tls_config(server, trusting(ca))

    if flavour == "async":
        allowed = asyncio.run(_check_twice_async(config))
    else:
        with SyncPermit(config) as client:
            allowed = [client.check(*CHECK.args) for _ in range(2)]

    assert allowed == [True, True]
    assert server.requests == [CHECK.route] * 2
    assert server.connections == 1


# The server answers a TLS shutdown this long after the client sends it.
SERVER_CLOSE_DELAY_SECONDS = 0.5
# Long enough for aiohttp to close an idle connection whose keep-alive is 0.1 s.
IDLE_SECONDS = 0.4


async def _check_async(config: PermitConfig, idle: float) -> bool:
    async with Permit(config) as client:
        allowed = await client.check(*CHECK.args)
        await asyncio.sleep(idle)
        return allowed


@flavours
@pytest.mark.parametrize("closed_by", ["connection-close-answer", "keep-alive-expiry"])
def test_a_connection_aiohttp_closed_is_not_left_open_past_the_event_loop(
    server: KeepAliveServer,
    ca: trustme.CA,
    flavour: str,
    closed_by: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """PER-21273: closing the client aborts a connection whose TLS shutdown is unanswered.

    aiohttp closes a connection by itself after an answer that says ``Connection: close``,
    or once it idles past the keep-alive. The TLS shutdown of that close waits for the
    server, which answers it after the event loop has closed: without the abort, the socket
    stayed open, and its garbage collection raised a ResourceWarning in whichever test ran
    then.
    """
    serve(server, CHECK)
    server.close_delay = SERVER_CLOSE_DELAY_SECONDS
    idle = 0.0
    if closed_by == "connection-close-answer":
        server.closes_after_answer = True
    else:
        monkeypatch.setattr(http_sessions, "_KEEPALIVE_TIMEOUT_SECONDS", 0.1)
        idle = IDLE_SECONDS
    config = tls_config(server, trusting(ca))

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        if flavour == "async":
            allowed = asyncio.run(_check_async(config, idle))
        else:
            with SyncPermit(config) as client:
                allowed = client.check(*CHECK.args)
                time.sleep(idle)
        gc.collect()

    assert allowed is True
    assert server.requests == [CHECK.route]
    assert [str(warning.message) for warning in caught] == []


async def _check_and_get_async(config: PermitConfig) -> bool:
    async with Permit(config) as client:
        allowed = await client.check(*CHECK.args)
        await client.api.users.get(*API.args)
        return allowed


@flavours
def test_a_context_for_the_apis_certificate_leaves_a_plain_http_pdp_reachable(
    server: KeepAliveServer, http_server: KeepAliveServer, ca: trustme.CA, flavour: str
) -> None:
    """The default PDP address is plain HTTP, which a context has no part in."""
    serve(server, API)
    serve(http_server, CHECK)
    pdp_url = http_server.url
    assert pdp_url.startswith("http://")
    config = tls_config(server, trusting(ca), pdp=pdp_url)

    if flavour == "async":
        allowed = asyncio.run(_check_and_get_async(config))
    else:
        with SyncPermit(config) as client:
            allowed = client.check(*CHECK.args)
            client.api.users.get(*API.args)

    assert allowed is True
    assert server.requests == [API.route]
    assert http_server.requests == [CHECK.route]


# --- the client wait_for_sync() yields ------------------------------------------------


FACTS_VIA_PDP = CASES["facts_via_pdp"]


async def _get_while_waiting_async(config: PermitConfig) -> PermitConfig:
    async with Permit(config) as client:
        with client.wait_for_sync(timeout=1) as waiting:
            assert waiting is not client
            await waiting.api.users.get(*FACTS_VIA_PDP.args)
            return waiting.config


def get_while_waiting(config: PermitConfig, flavour: str) -> PermitConfig:
    """Get a user through the client ``wait_for_sync()`` yields; return that client's config."""
    if flavour == "async":
        return asyncio.run(_get_while_waiting_async(config))
    with SyncPermit(config) as client, client.wait_for_sync(timeout=1) as waiting:
        assert waiting is not client
        waiting.api.users.get(*FACTS_VIA_PDP.args)
        return waiting.config


@flavours
def test_the_client_wait_for_sync_yields_uses_the_context(
    server: KeepAliveServer, ca: trustme.CA, flavour: str
) -> None:
    serve(server, FACTS_VIA_PDP)
    context = trusting(ca)

    waiting_config = get_while_waiting(
        tls_config(server, context, proxy_facts_via_pdp=True), flavour
    )

    assert server.requests == [FACTS_VIA_PDP.route]
    assert waiting_config.ssl_context is context


@flavours
def test_the_client_wait_for_sync_yields_rejects_a_certificate_its_context_does_not_trust(
    server: KeepAliveServer, other_ca: trustme.CA, flavour: str
) -> None:
    serve(server, FACTS_VIA_PDP)

    with pytest.raises(PermitConnectionError) as raised:
        get_while_waiting(tls_config(server, trusting(other_ca), proxy_facts_via_pdp=True), flavour)

    assert_rejected_before_any_request(raised, server)


# --- the field ------------------------------------------------------------------------


CLIENTS = {"async": Permit, "sync": SyncPermit}


def test_the_default_is_none() -> None:
    assert PermitConfig(token="test-token").ssl_context is None


def _cert_optional_context() -> ssl.SSLContext:
    """A client context with CERT_OPTIONAL, which a client reads as CERT_REQUIRED."""
    context = ssl.create_default_context()
    context.verify_mode = ssl.CERT_OPTIONAL
    return context


KEPT_CONTEXTS: dict[str, Callable[[], ssl.SSLContext]] = {
    "default context": ssl.create_default_context,
    "empty client context": lambda: ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT),
    "CERT_OPTIONAL": _cert_optional_context,
}


@pytest.mark.parametrize("make_context", KEPT_CONTEXTS.values(), ids=KEPT_CONTEXTS.keys())
def test_the_config_keeps_the_context_it_is_given(
    make_context: Callable[[], ssl.SSLContext],
) -> None:
    """The context is kept as is, not copied, so a change the caller makes to it applies."""
    context = make_context()

    assert PermitConfig(token="test-token", ssl_context=context).ssl_context is context


@pytest.mark.parametrize("flavour", FLAVOURS)
def test_the_config_a_client_reports_holds_the_context_it_was_given(flavour: str) -> None:
    """``permit.config`` is a copy of the config, which keeps the context object itself."""
    context = ssl.create_default_context()
    client = CLIENTS[flavour](token="test-token", ssl_context=context)
    try:
        assert client.config.ssl_context is context
    finally:
        if isinstance(client, SyncPermit):
            client.close()


class _SubclassedContext(ssl.SSLContext):
    """A subclass, as ``truststore.SSLContext``, which trusts the platform's store, is."""


@pytest.mark.parametrize("flavour", FLAVOURS)
def test_a_subclass_of_ssl_context_is_accepted_and_used(
    server: KeepAliveServer, ca: trustme.CA, flavour: str
) -> None:
    serve(server, CHECK)
    context = _SubclassedContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_verify_locations(cadata=ca.cert_pem.bytes().decode("ascii"))

    allowed = call_client(tls_config(server, context), flavour, CHECK)

    assert allowed is True
    assert server.requests == [CHECK.route]


NOT_A_CONTEXT = {
    "False": False,
    "True": True,
    "a CA bundle path": "/etc/ssl/certs/ca-certificates.crt",
    "a CA bundle Path": Path("/etc/ssl/certs/ca-certificates.crt"),
    "PEM bytes": b"-----BEGIN CERTIFICATE-----",
}
# The message of each rejection says what to pass instead.
INSTEAD = "ssl.create_default_context(cafile="


@pytest.mark.parametrize("value", NOT_A_CONTEXT.values(), ids=NOT_A_CONTEXT.keys())
@pytest.mark.parametrize("flavour", FLAVOURS)
def test_a_value_that_is_not_an_ssl_context_fails_when_the_client_is_built(
    value: object, flavour: str
) -> None:
    """No switch turns verification off, and no second spelling names a CA bundle."""
    with pytest.raises(ValidationError) as raised:
        CLIENTS[flavour](token="test-token", ssl_context=value)

    assert [error["loc"] for error in raised.value.errors()] == [("ssl_context",)]
    assert INSTEAD in str(raised.value)


Spoil = Callable[[ssl.SSLContext], None]


def _stop_verifying(context: ssl.SSLContext) -> None:
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE


def _stop_checking_hostnames(context: ssl.SSLContext) -> None:
    context.check_hostname = False


def spoiled(spoil: Spoil) -> ssl.SSLContext:
    """A default client context, changed by ``spoil`` so that it no longer verifies."""
    context = ssl.create_default_context()
    spoil(context)
    return context


# Each change that stops a context verifying the server, and the setting its rejection names.
SPOILS: dict[str, tuple[Spoil, str]] = {
    "CERT_NONE": (_stop_verifying, "CERT_NONE"),
    "no hostname check": (_stop_checking_hostnames, "check_hostname"),
}
# Each context, and the setting its rejection names.
CONTEXTS_THAT_DO_NOT_VERIFY: dict[str, tuple[Callable[[], ssl.SSLContext], str]] = {
    "server context": (lambda: ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER), "PROTOCOL_TLS_SERVER"),
    **{name: (partial(spoiled, spoil), setting) for name, (spoil, setting) in SPOILS.items()},
}


@pytest.mark.parametrize(
    ("make_context", "setting"),
    CONTEXTS_THAT_DO_NOT_VERIFY.values(),
    ids=CONTEXTS_THAT_DO_NOT_VERIFY.keys(),
)
@pytest.mark.parametrize("flavour", FLAVOURS)
def test_a_context_that_does_not_verify_the_server_fails_when_the_client_is_built(
    make_context: Callable[[], ssl.SSLContext], setting: str, flavour: str
) -> None:
    """A context that does not verify the server is refused when the config or client is built."""
    with pytest.raises(ValidationError) as raised:
        CLIENTS[flavour](token="test-token", ssl_context=make_context())

    assert [error["loc"] for error in raised.value.errors()] == [("ssl_context",)]
    assert setting in str(raised.value)
    assert INSTEAD in str(raised.value)


# --- a context the config's validator never saw ---------------------------------------


def _assigned(spoil: Spoil) -> PermitConfig:
    config = PermitConfig(token="test-token")
    config.ssl_context = spoiled(spoil)
    return config


def _copied(spoil: Spoil) -> PermitConfig:
    return PermitConfig(token="test-token").model_copy(update={"ssl_context": spoiled(spoil)})


def _constructed(spoil: Spoil) -> PermitConfig:
    return PermitConfig.model_construct(token="test-token", ssl_context=spoiled(spoil))


def _changed_after_the_config_was_created(spoil: Spoil) -> PermitConfig:
    context = ssl.create_default_context()
    config = PermitConfig(token="test-token", ssl_context=context)
    spoil(context)
    return config


# Ways a config comes to hold a context its validator did not check: PermitConfig does not
# validate on assignment, model_copy(update=...) and model_construct() skip the validators,
# and the context is kept by reference.
UNCHECKED_CONFIGS: dict[str, Callable[[Spoil], PermitConfig]] = {
    "assigned": _assigned,
    "copied with update": _copied,
    "constructed": _constructed,
    "changed after the config was created": _changed_after_the_config_was_created,
}
# Each client, and each owner of a session built on its own, as it is built from a config.
BUILT_FROM_A_CONFIG: dict[str, Callable[[PermitConfig], object]] = {
    "async client": Permit,
    "blocking client": SyncPermit,
    **{
        f"{flavour} {owner}": owner_class
        for owner, classes in STANDALONE.items()
        for flavour, owner_class in zip(FLAVOURS, classes, strict=True)
    },
}


@pytest.mark.parametrize("build", BUILT_FROM_A_CONFIG.values(), ids=BUILT_FROM_A_CONFIG.keys())
@pytest.mark.parametrize(
    "unchecked_config", UNCHECKED_CONFIGS.values(), ids=UNCHECKED_CONFIGS.keys()
)
@pytest.mark.parametrize(("spoil", "setting"), SPOILS.values(), ids=SPOILS.keys())
def test_a_context_the_config_did_not_check_fails_when_a_client_is_built_from_it(
    *,
    spoil: Spoil,
    setting: str,
    unchecked_config: Callable[[Spoil], PermitConfig],
    build: Callable[[PermitConfig], object],
) -> None:
    """The sessions check the context as they are built, whatever the config's validator saw."""
    config = unchecked_config(spoil)
    assert config.ssl_context is not None

    with pytest.raises(ValueError, match=setting) as raised:
        build(config)

    # Raised by the sessions, not by a validator: pydantic's ValidationError is a ValueError.
    assert type(raised.value) is ValueError
    assert INSTEAD in str(raised.value)


# --- no session or connector outside the sessions module ------------------------------


PACKAGE_DIR = Path(permit.__file__).resolve().parent
SESSIONS_MODULE = PACKAGE_DIR / "utils" / "http_sessions.py"
# What builds an aiohttp session or connector: the classes, and aiohttp.request(), which
# opens a session of its own for one request.
SESSION_BUILDERS = frozenset(
    {
        "ClientSession",
        "BaseConnector",
        "TCPConnector",
        "UnixConnector",
        "NamedPipeConnector",
        "request",
    }
)
SESSION_CLASSES = SESSION_BUILDERS - {"request"}


def _dotted_name(node: ast.expr) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return f"{_dotted_name(node.value)}.{node.attr}"
    return "<expression>"


def session_builders(source: str) -> list[tuple[int, str]]:
    """The line and name of each aiohttp session or connector ``source`` builds or imports.

    A call to ``ClientSession`` or ``TCPConnector``, by any module alias, or to
    ``aiohttp.request``; a class built on one of them, whose calls build one too; and a
    ``from aiohttp... import`` of any of them, which would let a call use a name of its own.
    They come in line order.
    """
    found: list[tuple[int, str]] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Call):
            name = _dotted_name(node.func)
            if name.rpartition(".")[2] in SESSION_CLASSES or name == "aiohttp.request":
                found.append((node.lineno, name))
        elif isinstance(node, ast.ClassDef):
            found.extend(
                (node.lineno, f"class {node.name}({_dotted_name(base)})")
                for base in node.bases
                if _dotted_name(base).rpartition(".")[2] in SESSION_CLASSES
            )
        elif (
            isinstance(node, ast.ImportFrom) and (node.module or "").partition(".")[0] == "aiohttp"
        ):
            found.extend(
                (node.lineno, f"from {node.module} import {alias.name}")
                for alias in node.names
                if alias.name in SESSION_BUILDERS
            )
    return sorted(found)


def test_the_scan_finds_each_way_to_build_a_session() -> None:
    planted = (
        "import aiohttp\n"
        "import aiohttp as http\n"
        "from aiohttpx import ClientSession as Unrelated\n"
        "from aiohttp import TCPConnector as Connector\n"
        "from aiohttp.client import ClientSession\n"
        "session = aiohttp.ClientSession()\n"
        "connector = http.TCPConnector(limit=0)\n"
        "response = aiohttp.request('GET', 'https://example.com')\n"
        "other = Connector()\n"
        "session.request('GET', 'https://example.com')\n"
        "unix = aiohttp.UnixConnector(path='/run/pdp.sock')\n"
        "class Pool(aiohttp.TCPConnector): pass\n"
        "class Handler(Base): pass\n"
    )

    assert session_builders(planted) == [
        (4, "from aiohttp import TCPConnector"),
        (5, "from aiohttp.client import ClientSession"),
        (6, "aiohttp.ClientSession"),
        (7, "http.TCPConnector"),
        (8, "aiohttp.request"),
        (11, "aiohttp.UnixConnector"),
        (12, "class Pool(aiohttp.TCPConnector)"),
    ]


def test_no_module_but_the_sessions_module_builds_an_aiohttp_session_or_connector() -> None:
    """A session built elsewhere would send its requests without the config's context."""
    modules = sorted(PACKAGE_DIR.rglob("*.py"))
    builders = {
        module.relative_to(PACKAGE_DIR.parent).as_posix(): session_builders(
            module.read_text(encoding="utf-8")
        )
        for module in modules
    }

    sessions_module = SESSIONS_MODULE.relative_to(PACKAGE_DIR.parent).as_posix()
    # The scan read the whole package, and found the session the sessions module builds.
    assert {"permit/enforcement/enforcer.py", "permit/api/base.py", sessions_module} <= set(
        builders
    )
    assert {name for _, name in builders.pop(sessions_module)} == {
        "aiohttp.ClientSession",
        "class _Connector(aiohttp.TCPConnector)",
    }
    assert {module: found for module, found in builders.items() if found} == {}


# --- no request with TLS options of its own -------------------------------------------


# The request options that replace, for one request, how the connector's context verifies
# the server: ``ssl=False`` verifies nothing, a fingerprint pins one certificate instead of
# checking its chain and name, ``verify_ssl`` and ``ssl_context`` are older spellings of
# ``ssl``, and ``server_hostname`` checks the certificate against another name.
TLS_OPTIONS = frozenset({"ssl", "verify_ssl", "ssl_context", "fingerprint", "server_hostname"})


def tls_overrides(source: str) -> list[tuple[int, str]]:
    """The line and text of each place ``source`` sets a TLS option, in line order.

    A keyword in ``TLS_OPTIONS`` on any call but ``LoopSessions(ssl_context=...)``, which
    hands the sessions their context; and one of them as the key of a dict, or of a
    subscript, which is how a dict of options a request takes with ``**`` gets it.
    """
    found: list[tuple[int, str]] = []
    for node in ast.walk(ast.parse(source)):
        keys: list[ast.expr | None] = []
        if isinstance(node, ast.Call):
            name = _dotted_name(node.func)
            found.extend(
                (node.lineno, f"{name}({keyword.arg}=)")
                for keyword in node.keywords
                if keyword.arg in TLS_OPTIONS
                and (name.rpartition(".")[2], keyword.arg) != ("LoopSessions", "ssl_context")
            )
        elif isinstance(node, ast.Dict):
            keys = node.keys
        elif isinstance(node, ast.Subscript):
            keys = [node.slice]
        found.extend(
            (key.lineno, repr(key.value))
            for key in keys
            if isinstance(key, ast.Constant) and key.value in TLS_OPTIONS
        )
    return sorted(found)


def test_the_scan_finds_each_tls_option() -> None:
    planted = (
        "session.post(url, ssl=False)\n"
        "client.request('GET', url, server_hostname='pdp.internal')\n"
        "session.get(url, verify_ssl=False, fingerprint=digest)\n"
        "session.get(url, ssl_context=context)\n"
        "LoopSessions(ssl_context=config.ssl_context)\n"
        "http_sessions.LoopSessions(ssl_context=None)\n"
        "options = {'timeout': timeout, 'ssl': False}\n"
        "options['fingerprint'] = digest\n"
        "session.get(url, **{'server_hostname': 'pdp.internal'})\n"
        "send = partial(session.post, ssl=False)\n"
        "session.get(url, params={'sslmode': 'require', 'ssl_': 1}, timeout=timeout)\n"
        "options['ssl_context'] = context\n"
        "packages = frozenset({'ssl', 'socket'})\n"
        "@validator('ssl_context', pre=True)\n"
        "def check(value): return value\n"
    )

    assert tls_overrides(planted) == [
        (1, "session.post(ssl=)"),
        (2, "client.request(server_hostname=)"),
        (3, "session.get(fingerprint=)"),
        (3, "session.get(verify_ssl=)"),
        (4, "session.get(ssl_context=)"),
        (7, "'ssl'"),
        (8, "'fingerprint'"),
        (9, "'server_hostname'"),
        (10, "partial(ssl=)"),
        (12, "'ssl_context'"),
    ]


def test_no_request_sets_tls_options_of_its_own() -> None:
    """A request's own TLS options would replace the connector's context for that request.

    So the only TLS option in the package is the ``ssl`` of the connector the sessions
    module builds.
    """
    overrides = {
        module.relative_to(PACKAGE_DIR.parent).as_posix(): tls_overrides(
            module.read_text(encoding="utf-8")
        )
        for module in sorted(PACKAGE_DIR.rglob("*.py"))
    }

    sessions_module = SESSIONS_MODULE.relative_to(PACKAGE_DIR.parent).as_posix()
    assert [text for _, text in overrides.pop(sessions_module)] == ["_Connector(ssl=)"]
    assert {module: found for module, found in overrides.items() if found} == {}
