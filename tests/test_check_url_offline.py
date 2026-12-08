"""Offline wire tests for ``permit.check_url()`` (PER-16737).

``check_url()`` asks the PDP's ``/allowed_url`` route whether a user may send an HTTP request
to a URL. The PDP finds the URL mapping rule that matches the method and URL, and decides on
the resource and action the rule names. Only a container PDP serves the route: the cloud PDP
answers 404, which the SDK raises as an error that says so.

Each call goes through the async and the blocking client, each closed once the call
returns, and the tests check the request it puts on the wire (method, path, query string,
headers and JSON body) and the error each failure raises. How the SDK reads the PDP's 200
answer is tested with ``check()``'s in ``tests/test_pdp_answers_offline.py``. Every request
is served by a local ``pytest_httpserver``, so no API key or PDP is needed.
"""

import asyncio
import inspect
from operator import attrgetter
from typing import Any, NamedTuple

import pytest
from pydantic.v1 import ValidationError
from pytest_httpserver import HTTPServer

from permit import Permit
from permit.config import PermitConfig
from permit.enforcement.enforcer import Enforcer
from permit.exceptions import PermitConnectionError
from permit.sync import Permit as SyncPermit
from tests.utils import JSON_HEADERS, Call, call, sent, sent_headers

FLAVOURS = ["async", "sync"]
ALLOWED_URL = "/allowed_url"
URL = "https://app.example.com/documents/readme?tab=history"
ATTRIBUTES = {"department": "eng", "level": 3}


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


class Case(NamedTuple):
    """One check_url() call and the JSON body it must send."""

    call: Call
    body: dict[str, Any]


CASES = {
    "user-key": Case(
        call("check_url", "alice", "GET", URL, "t1"),
        {
            "user": {"key": "alice"},
            "http_method": "GET",
            "url": URL,
            "tenant": "t1",
            "context": {},
        },
    ),
    # The PDP compares methods case-insensitively, so the SDK sends the method as given.
    "lower-case-method": Case(
        call("check_url", "alice", "delete", URL, "t1"),
        {
            "user": {"key": "alice"},
            "http_method": "delete",
            "url": URL,
            "tenant": "t1",
            "context": {},
        },
    ),
    "user-dict": Case(
        call(
            "check_url",
            {
                "key": "alice",
                "email": "alice@example.com",
                "first_name": "Alice",
                "attributes": ATTRIBUTES,
            },
            "POST",
            URL,
            "t1",
        ),
        {
            "user": {
                "key": "alice",
                "email": "alice@example.com",
                "first_name": "Alice",
                "attributes": ATTRIBUTES,
            },
            "http_method": "POST",
            "url": URL,
            "tenant": "t1",
            "context": {},
        },
    ),
    "context": Case(
        call("check_url", "alice", "GET", URL, "t1", {"ip": "10.0.0.1"}),
        {
            "user": {"key": "alice"},
            "http_method": "GET",
            "url": URL,
            "tenant": "t1",
            "context": {"ip": "10.0.0.1"},
        },
    ),
    # No default tenant stands in for the one given, even an empty one, whatever the
    # configuration's multi_tenancy settings: the PDP decides on the tenant the call names.
    "empty-tenant": Case(
        call("check_url", "alice", "GET", URL, ""),
        {"user": {"key": "alice"}, "http_method": "GET", "url": URL, "tenant": "", "context": {}},
    ),
    "keywords": Case(
        call("check_url", user="alice", http_method="PUT", url=URL, tenant="t1", context=None),
        {
            "user": {"key": "alice"},
            "http_method": "PUT",
            "url": URL,
            "tenant": "t1",
            "context": {},
        },
    ),
}


@pytest.mark.parametrize("flavour", FLAVOURS)
@pytest.mark.parametrize("case", CASES.values(), ids=CASES.keys())
def test_check_url_posts_the_user_method_url_tenant_and_context_to_the_pdp(
    httpserver: HTTPServer, config: PermitConfig, case: Case, flavour: str
) -> None:
    httpserver.expect_request(ALLOWED_URL, method="POST").respond_with_json({"allow": True})

    assert invoke(config, flavour, case.call) is True

    assert [sent(request) for request, _ in httpserver.log] == [
        {"method": "POST", "path": ALLOWED_URL, "query": [], "body": case.body}
    ]
    assert [sent_headers(request) for request, _ in httpserver.log] == [JSON_HEADERS]


@pytest.mark.parametrize("flavour", FLAVOURS)
def test_check_url_returns_false_for_a_url_no_mapping_rule_matches(
    httpserver: HTTPServer, config: PermitConfig, flavour: str
) -> None:
    """The PDP answers ``allow: false`` with its reason when no URL mapping rule matches."""
    httpserver.expect_request(ALLOWED_URL, method="POST").respond_with_json(
        {
            "allow": False,
            "result": False,
            "debug": {"reason": "Matched mapping rule not found for the requested URL"},
        }
    )

    assert invoke(config, flavour, call("check_url", "alice", "GET", URL, "t1")) is False


async def test_check_url_merges_the_query_context_over_the_context_store(
    httpserver: HTTPServer, config: PermitConfig
) -> None:
    enforcer = Enforcer(config)
    enforcer.context_store.add({"region": "eu", "flags": {"a": 1}})
    httpserver.expect_request(ALLOWED_URL, method="POST").respond_with_json({"allow": True})

    await enforcer.check_url("alice", "GET", URL, "t1", {"flags": {"b": 2}})

    assert [sent(request)["body"]["context"] for request, _ in httpserver.log] == [
        {"region": "eu", "flags": {"a": 1, "b": 2}}
    ]
    assert enforcer.context_store.get_derived_context({}) == {"region": "eu", "flags": {"a": 1}}


@pytest.mark.parametrize("flavour", FLAVOURS)
@pytest.mark.parametrize(
    ("body", "content_type"),
    [("", None), ('{"detail": "Not Found"}', "application/json")],
    ids=["empty", "json"],
)
def test_a_pdp_answering_404_raises_a_connection_error_that_asks_for_a_container_pdp(
    *,
    httpserver: HTTPServer,
    config: PermitConfig,
    body: str,
    content_type: str | None,
    flavour: str,
) -> None:
    """The cloud PDP does not serve /allowed_url and answers 404 for it.

    Away from the cloud PDP's address, a proxy in front of a container PDP may answer so too.
    """
    httpserver.expect_request(ALLOWED_URL, method="POST").respond_with_data(
        body, status=404, content_type=content_type
    )

    with pytest.raises(PermitConnectionError) as raised:
        invoke(config, flavour, call("check_url", "alice", "GET", URL, "t1"))

    assert str(raised.value) == (
        f"permit.check_url() got status code 404 from the PDP at {config.pdp} for "
        "/allowed_url, which only the container PDP serves; the cloud PDP answers 404 for "
        f"it. If {config.pdp} is a container PDP, check that no proxy or gateway in front of "
        "it drops /allowed_url. Otherwise:\n"
        "Point the SDK's `pdp` setting at a container PDP to use it.\n"
        "Read more about setting up the PDP at "
        "https://docs.permit.io/sdk/python/quickstart-python/"
        "#2-setup-your-pdp-policy-decision-point-container"
    )
    assert raised.value.original_error is None
    assert len(httpserver.log) == 1


@pytest.mark.parametrize("flavour", FLAVOURS)
@pytest.mark.parametrize(
    ("status", "answer", "shown"),
    [
        (
            422,
            {"detail": [{"loc": ["body", "url"], "msg": "invalid or missing URL scheme"}]},
            (
                "Response body: {'detail': [{'loc': ['body', 'url'], "
                "'msg': 'invalid or missing URL scheme'}]}"
            ),
        ),
        (401, "Invalid PDP API Key", "Response body: Invalid PDP API Key"),
        (500, {"detail": "policy engine unavailable"}, "{'detail': 'policy engine unavailable'}"),
    ],
    ids=["422-relative-url", "401-plain-text", "500"],
)
def test_an_error_status_raises_a_connection_error_with_the_status_and_body(
    *,
    httpserver: HTTPServer,
    config: PermitConfig,
    status: int,
    answer: object,
    shown: str,
    flavour: str,
) -> None:
    handler = httpserver.expect_request(ALLOWED_URL, method="POST")
    if isinstance(answer, str):
        handler.respond_with_data(answer, status=status, content_type="text/plain")
    else:
        handler.respond_with_json(answer, status=status)

    with pytest.raises(PermitConnectionError) as raised:
        invoke(config, flavour, call("check_url", "alice", "GET", "/documents/readme", "t1"))

    message = str(raised.value)
    assert f"permit.check_url() got status code {status} from the PDP at {config.pdp}" in message
    assert shown in message
    assert raised.value.original_error is None
    assert len(httpserver.log) == 1


@pytest.mark.parametrize("flavour", FLAVOURS)
def test_check_url_raises_a_connection_error_when_the_pdp_is_unreachable(
    config: PermitConfig, flavour: str
) -> None:
    config.pdp = "http://localhost:1"

    with pytest.raises(
        PermitConnectionError, match="cannot connect to the PDP container"
    ) as raised:
        invoke(config, flavour, call("check_url", "alice", "GET", URL, "t1"))

    assert raised.value.original_error is not None


@pytest.mark.parametrize("flavour", FLAVOURS)
@pytest.mark.parametrize(
    "user", [{"attributes": ATTRIBUTES}, {"key": None}], ids=["no-key", "null-key"]
)
def test_check_url_rejects_a_user_without_a_key_before_sending(
    httpserver: HTTPServer, config: PermitConfig, user: dict[str, Any], flavour: str
) -> None:
    with pytest.raises(ValidationError):
        invoke(config, flavour, call("check_url", user, "GET", URL, "t1"))

    assert httpserver.log == []
