"""Offline tests of answers labelled JSON whose body the SDK cannot decode (PER-18023).

A body labelled ``application/json`` that is not JSON the SDK can decode, such as a proxy's
page or a truncated body, used to raise the parser's own error from a 2xx answer of the
Permit API: a ``json.JSONDecodeError``, or a ``UnicodeDecodeError`` for bytes not valid in
the body's charset. Neither is a ``PermitError``, and each keeps the raw body, so a body that
echoes the API key put the key in it. A charset that is not a text encoding, such as base64,
raised a ``LookupError``, one that cannot replace the bytes it cannot decode, such as idna, a
``UnicodeError`` even while the SDK read the body for its error, and arrays nested deeper
than Python's JSON parser goes a ``RecursionError``, from the PDP's queries and from error
statuses too. Punycode raised like idna before Python 3.13; from 3.13 it decodes such a body
to nothing, and the error for it showed an empty body.

Now each raises the SDK's own error. A 2xx answer from the Permit API, the PDP's API or the
facts sent through the PDP raises a ``PermitApiError`` with the answer's status, whose
message and ``details`` show the body as text, every API key replaced, cut to 1,000
characters. A body its charset cannot decode, or decodes to nothing, is shown read as UTF-8.
An authorization query raises the ``PermitConnectionError`` it raises for any answer it cannot
read (see tests/test_pdp_answers_offline.py), and an error status the error it raises for any
body that is not JSON. None of them chains a decode error: neither its cause nor its context
is set.

Each call goes through the async and the blocking client, and every request is served by a
local ``pytest_httpserver``, so no API key or PDP is needed.
"""

import asyncio
import inspect
import json
import re
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from operator import attrgetter
from typing import NamedTuple

import pytest
from loguru import logger
from pytest_httpserver import HTTPServer

from permit import Permit
from permit.config import PermitConfig
from permit.exceptions import PermitApiDetailedError, PermitApiError, PermitConnectionError
from permit.sync import Permit as SyncPermit
from permit.utils.sdk_logger import REDACTED, sdk_logger
from tests.facts_methods import USER
from tests.utils import FACTS, Call, call, offline_config

FLAVOURS = ["async", "sync"]
# Long enough for the SDK to redact it.
SECRET = "Zq7Xv9Kp2Lm4Nb6Wc8Rt0Ys3Hd5Jf1"
JSON = "application/json"
# Deeper than Python's JSON parser goes, on every supported Python and in every thread: from
# Python 3.14 the stack bounds it, and the blocking client's loop thread parses 100,000
# levels on macOS.
TOO_DEEP = 1_000_000


class Answer(NamedTuple):
    """The body and content type of an answer, every body holding ``SECRET``."""

    body: bytes
    content_type: str = JSON


# Bodies labelled JSON that json.loads cannot decode, each holding the key in its first 1,000
# characters.
UNDECODABLE = {
    "not-json": Answer(f"key: {SECRET}".encode()),
    "truncated-json": Answer(f'{{"key": "{SECRET}", "email": "al'.encode()),
    "html-page": Answer(f"<html><body>Gateway timeout {SECRET}</body></html>".encode()),
    "invalid-utf-8": Answer(b'\xff\xfe{"key": "' + SECRET.encode() + b'"}\xff'),
    "charset-not-a-text-encoding": Answer(
        json.dumps({"key": SECRET}).encode(), f"{JSON}; charset=base64"
    ),
    # Idna cannot replace the bytes it cannot decode: it raises even with errors="replace".
    "charset-that-cannot-replace": Answer(
        b'{"key": "' + SECRET.encode() + b'"}\xff', f"{JSON}; charset=idna"
    ),
    # With errors="replace", punycode decodes this body to "" from Python 3.13, and raises
    # before it.
    "charset-that-decodes-to-nothing": Answer(
        b'{"key": "' + SECRET.encode() + b'"}\xff', f"{JSON}; charset=punycode"
    ),
    "nested-too-deep": Answer(f'{{"key": "{SECRET}", "a": '.encode() + b"[" * TOO_DEEP),
}


class Route(NamedTuple):
    """A call, the method and path of the request it sends, and the 2xx status of its answer."""

    call: Call
    method: str
    path: str
    status: int = 200


# One of each HTTP method to the Permit API, one to the PDP's API, and a facts request sent
# through the PDP (by a client with proxy_facts_via_pdp on).
API_ROUTES = {
    "get": Route(call("api.users.get", "alice"), "GET", f"{FACTS}/users/alice"),
    "post": Route(call("api.users.create", {"key": "alice"}), "POST", f"{FACTS}/users", 201),
    "put": Route(call("api.users.sync", {"key": "alice"}), "PUT", f"{FACTS}/users/alice"),
    "patch": Route(
        call("api.users.update", "alice", {"first_name": "Alice"}), "PATCH", f"{FACTS}/users/alice"
    ),
    "delete": Route(call("api.users.bulk_delete", ["alice"]), "DELETE", f"{FACTS}/bulk/users"),
    "pdp-api": Route(call("pdp_api.role_assignments.list"), "GET", "/local/role_assignments"),
    "facts-via-pdp": Route(call("api.users.get", "alice"), "GET", "/facts/users/alice"),
}

# Each authorization query and its PDP route.
PDP_ROUTES = {
    "check": Route(call("check", "alice", "read", "document:readme"), "POST", "/allowed"),
    "bulk_check": Route(
        call("bulk_check", [{"user": "alice", "action": "read", "resource": "document"}]),
        "POST",
        "/allowed/bulk",
    ),
    "authorized_users": Route(
        call("authorized_users", "read", "document:readme"), "POST", "/authorized_users"
    ),
    "get_user_permissions": Route(
        call("get_user_permissions", "alice"), "POST", "/user-permissions"
    ),
    "get_user_tenants": Route(call("get_user_tenants", "alice"), "POST", "/user-tenants"),
    "check_url": Route(
        call("check_url", "alice", "GET", "https://app.example.com/documents/1", "t1"),
        "POST",
        "/allowed_url",
    ),
    "check_all_tenants": Route(
        call("check_all_tenants", "alice", "read", "document"), "POST", "/allowed/all-tenants"
    ),
}


@pytest.fixture
def secret_config(httpserver: HTTPServer) -> PermitConfig:
    """An offline config whose API key is ``SECRET``, so the SDK redacts it."""
    config = offline_config(httpserver.url_for("").rstrip("/"))
    config.token = SECRET
    return config


def invoke(config: PermitConfig, flavour: str, target: Call) -> object:
    """Call ``permit.<target.path>`` on a new async or blocking client, then close it."""
    if flavour == "async":

        async def run() -> object:
            async with Permit(config) as permit:
                return await attrgetter(target.path)(permit)(*target.args, **target.kwargs)

        return asyncio.run(run())
    with SyncPermit(config) as permit:
        result = attrgetter(target.path)(permit)(*target.args, **target.kwargs)
    assert not inspect.isawaitable(result)
    return result


def serve(httpserver: HTTPServer, route: Route, answer: Answer, status: int) -> None:
    httpserver.expect_request(route.path, method=route.method).respond_with_data(
        answer.body, status=status, content_type=answer.content_type
    )


def raise_from(
    httpserver: HTTPServer,
    config: PermitConfig,
    flavour: str,
    route: Route,
    raises: type[Exception],
) -> Exception:
    """Call ``route``, which must raise ``raises`` after exactly one request."""
    if route.path.startswith("/facts/"):
        config.proxy_facts_via_pdp = True
    with pytest.raises(raises) as raised:
        invoke(config, flavour, route.call)
    assert len(httpserver.log) == 1
    return raised.value


def assert_holds_no_key_or_raw_body(error: Exception, *, shows_body: bool = True) -> None:
    """``error`` chains no decode error, which keeps the raw body, and shows the key nowhere.

    Args:
        error: The error the call raised.
        shows_body: Whether its message shows the body, with the key replaced.
    """
    assert error.__cause__ is None
    assert error.__context__ is None
    shown = [str(error), repr(error), repr(error.args), repr(vars(error))]
    assert not [text for text in shown if SECRET in text]
    assert (REDACTED in str(error)) is shows_body


# --- a 2xx answer from the Permit API, the PDP's API and the facts sent through the PDP --


@pytest.mark.parametrize("flavour", FLAVOURS)
@pytest.mark.parametrize("answer", UNDECODABLE.values(), ids=UNDECODABLE.keys())
@pytest.mark.parametrize("route", API_ROUTES.values(), ids=API_ROUTES.keys())
def test_a_2xx_answer_that_is_not_json_raises_a_permit_api_error_with_its_status(
    httpserver: HTTPServer, secret_config: PermitConfig, route: Route, answer: Answer, flavour: str
) -> None:
    serve(httpserver, route, answer, route.status)

    error = raise_from(httpserver, secret_config, flavour, route, PermitApiError)

    assert type(error) is PermitApiError
    assert error.status_code == route.status
    message = str(error)
    assert message.startswith(
        f"{route.method} {httpserver.url_for(route.path)} got status {route.status}, but its "
        f"body, labelled {JSON}, is not JSON the SDK can decode.\nResponse body: "
    )
    assert error.details is not None
    assert set(error.details) == {"details"}
    assert f"Response body: {error.details['details']}\n" in message
    assert_holds_no_key_or_raw_body(error)


@pytest.mark.parametrize("flavour", FLAVOURS)
@pytest.mark.parametrize("content_type", [JSON, f"{JSON}; charset=utf-8"])
def test_a_2xx_json_answer_is_returned_as_the_api_sent_it(
    httpserver: HTTPServer, secret_config: PermitConfig, content_type: str, flavour: str
) -> None:
    """Only the error's text is redacted: a value that holds the key comes back whole."""
    route = API_ROUTES["get"]
    user = {**USER, "attributes": {"note": SECRET}}
    serve(httpserver, route, Answer(json.dumps(user).encode(), content_type), 200)

    result = invoke(secret_config, flavour, route.call)

    assert getattr(result, "key", None) == "alice"
    assert getattr(result, "attributes", None) == {"note": SECRET}


@pytest.mark.parametrize("flavour", FLAVOURS)
def test_a_2xx_answer_not_labelled_json_still_raises_a_connection_error(
    httpserver: HTTPServer, secret_config: PermitConfig, flavour: str
) -> None:
    """Unchanged: aiohttp refuses to decode it, and the SDK raises that as a connection error."""
    route = API_ROUTES["get"]
    serve(httpserver, route, Answer(f"<html>{SECRET}</html>".encode(), "text/html"), 200)

    error = raise_from(httpserver, secret_config, flavour, route, PermitConnectionError)

    assert "unexpected mimetype: text/html" in str(error)
    assert SECRET not in str(error)


# --- an error status from the Permit API and the PDP's API ------------------------------


@pytest.mark.parametrize("flavour", FLAVOURS)
@pytest.mark.parametrize("answer", UNDECODABLE.values(), ids=UNDECODABLE.keys())
@pytest.mark.parametrize("route", API_ROUTES.values(), ids=API_ROUTES.keys())
def test_an_error_status_whose_body_is_not_json_raises_a_permit_api_error_with_its_text(
    httpserver: HTTPServer, secret_config: PermitConfig, route: Route, answer: Answer, flavour: str
) -> None:
    serve(httpserver, route, answer, 500)

    error = raise_from(httpserver, secret_config, flavour, route, PermitApiError)

    assert type(error) is PermitApiError
    assert not isinstance(error, PermitApiDetailedError)
    assert error.status_code == 500
    assert error.details is not None
    assert set(error.details) == {"details"}
    assert str(error) == f"500 API Error: {error.details}"
    assert_holds_no_key_or_raw_body(error)


# --- an authorization query --------------------------------------------------------------


@pytest.mark.parametrize("flavour", FLAVOURS)
@pytest.mark.parametrize("answer", UNDECODABLE.values(), ids=UNDECODABLE.keys())
@pytest.mark.parametrize("route", PDP_ROUTES.values(), ids=PDP_ROUTES.keys())
@pytest.mark.parametrize("status", [200, 500])
def test_a_pdp_answer_that_is_not_json_raises_a_connection_error_with_its_text(
    *,
    httpserver: HTTPServer,
    secret_config: PermitConfig,
    route: Route,
    answer: Answer,
    status: int,
    flavour: str,
) -> None:
    serve(httpserver, route, answer, status)

    error = raise_from(httpserver, secret_config, flavour, route, PermitConnectionError)

    assert isinstance(error, PermitConnectionError)
    assert error.original_error is None
    if status == 200:
        assert f"permit.{route.call.path}() got status 200 from the PDP at" in str(error)
        assert "so the SDK cannot read an answer from it" in str(error)
    else:
        assert re.search(r"status code:? 500\b", str(error))
    # get_user_permissions() does not show the body of an error status.
    shows_body = status == 200 or route.call.path != "get_user_permissions"
    assert_holds_no_key_or_raw_body(error, shows_body=shows_body)


# --- the log record, the redaction and the cut -------------------------------------------


@pytest.fixture
def error_records() -> Iterator[list[str]]:
    """The messages of the ERROR records the SDK logs during the test.

    The client the test creates logs at ERROR and up; the SDK logger's settings and
    loguru's switch for the package are put back afterwards.
    """
    saved = vars(sdk_logger).copy()
    logger.enable("permit")
    messages: list[str] = []
    sink_id = logger.add(
        lambda message: messages.append(message.record["message"]), level="ERROR", filter="permit"
    )
    yield messages
    logger.remove(sink_id)
    vars(sdk_logger).update(saved)
    if saved["_disabled_package"]:
        logger.disable("permit")


@pytest.mark.parametrize("flavour", FLAVOURS)
def test_the_2xx_answer_is_logged_at_error_and_raised_redacted_and_cut(
    httpserver: HTTPServer, error_records: list[str], flavour: str
) -> None:
    """The key is replaced before the body is cut, so no part of it shows."""
    url = httpserver.url_for("").rstrip("/")
    config = offline_config(url)
    config.token = SECRET
    config.log.enable = True
    config.log.level = "error"
    route = API_ROUTES["get"]
    # Cut before the key were replaced, the body would end with the key's first 15
    # characters; replaced first, the whole "[REDACTED]" shows.
    body = "<" + "x" * 984 + SECRET + "y" * 50_000
    serve(httpserver, route, Answer(body.encode()), 200)

    error = raise_from(httpserver, config, flavour, route, PermitApiError)

    message = str(error)
    assert error_records == [f"[Permit] {message}"]
    shown = f"<{'x' * 984}{REDACTED}{'y' * 5}... ({50_000 - 5} more characters)"
    assert isinstance(error, PermitApiError)
    assert error.details == {"details": shown}
    assert f"Response body: {shown}\n" in message
    assert SECRET[:4] not in message
    assert len(message) < 2_000


def test_the_nested_body_is_too_deep_for_the_json_parser_in_any_thread() -> None:
    """A sentinel: parsing the nested body raises RecursionError on either client's thread.

    The async client parses on the calling thread, the blocking client on its loop thread,
    whose stack is larger on macOS. From Python 3.14 the stack bounds how deep the parser goes.
    """
    body = UNDECODABLE["nested-too-deep"].body
    with ThreadPoolExecutor(max_workers=1) as thread:
        parsed = thread.submit(json.loads, body)
        with pytest.raises(RecursionError):
            parsed.result()
    with pytest.raises(RecursionError):
        json.loads(body)


def test_every_case_table_holds_the_cases_the_ticket_names() -> None:
    """A sentinel: the parametrized tests above run each case PER-18023 names."""
    assert {"not-json", "truncated-json", "invalid-utf-8"} <= set(UNDECODABLE)
    assert {"get", "post", "put", "patch", "delete", "pdp-api", "facts-via-pdp"} <= set(API_ROUTES)
    assert {"check", "bulk_check", "authorized_users", "get_user_permissions"} <= set(PDP_ROUTES)
    assert {"get_user_tenants", "check_url", "check_all_tenants"} <= set(PDP_ROUTES)
    assert all(SECRET.encode() in answer.body for answer in UNDECODABLE.values())
