"""Offline wire tests for ``permit.check_all_tenants()`` (PER-20717).

``check_all_tenants()`` asks the PDP's ``/allowed/all-tenants`` route in which tenants a user
may perform an action on a resource. It sends the query ``check()`` sends for the same
arguments, and the PDP answers ``{"allowed_tenants": [...]}``: one decision per tenant, each
with the tenant it was made in. Only a container PDP serves the route: the cloud PDP answers
404, which the SDK raises as an error that says so and names the alternative.

The SDK reads the answer as ``check()`` reads a decision, and fails closed: an answer it cannot
read raises, and never comes back as a partial or an empty list.

Each call goes through the async and the blocking client, each closed once the call
returns. Every request is served by a local ``pytest_httpserver``, so no API key or PDP is
needed. Timeouts are tested with every other request in
``tests/test_request_timeouts_offline.py``.
"""

import asyncio
import inspect
import json
from operator import attrgetter
from typing import Any

import pytest
from pydantic.v1 import ValidationError
from pytest_httpserver import HTTPServer

from permit import Permit, TenantDetails
from permit.config import PermitConfig
from permit.enforcement.enforcer import Enforcer
from permit.exceptions import PermitConnectionError
from permit.sync import Permit as SyncPermit
from tests.utils import JSON_HEADERS, Call, call, sent, sent_headers

FLAVOURS = ["async", "sync"]
ALL_TENANTS = "/allowed/all-tenants"
CHECK = "/allowed"
DOCS_LINK = (
    "https://docs.permit.io/sdk/python/quickstart-python/"
    "#2-setup-your-pdp-policy-decision-point-container"
)
ATTRIBUTES = {"department": "eng", "level": 3}
# The tenant the default multi_tenancy settings give a resource without one. A resource given
# as a type alone is sent with a null key, as check() sends it.
DEFAULT_TENANT = {"tenant": "default", "context": {"tenant": "default"}}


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


def entry(key: str, *, allow: object = True, **tenant: object) -> dict[str, Any]:
    """One entry of the PDP's answer, as the container PDP sends it."""
    return {
        "allow": allow,
        "result": allow,
        "query": {"user": {"key": "alice"}, "action": "read"},
        "debug": {"rbac": {"allow": allow}},
        "tenant": {"key": key, **tenant},
    }


def answer(*entries: object) -> dict[str, Any]:
    return {"allowed_tenants": list(entries)}


def raise_from(
    httpserver: HTTPServer, config: PermitConfig, flavour: str, target: Call
) -> PermitConnectionError:
    """Call ``target``, which must raise PermitConnectionError after exactly one request."""
    with pytest.raises(PermitConnectionError) as raised:
        invoke(config, flavour, target)

    assert len(httpserver.log) == 1
    return raised.value


QUERY = call("check_all_tenants", "alice", "read", "document")


# --- the request -------------------------------------------------------------------------


# The argument forms check() takes, and the body each sends.
REQUESTS = {
    "user-key-resource-type": (
        call("check_all_tenants", "alice", "read", "document"),
        {
            "user": {"key": "alice"},
            "action": "read",
            "resource": {"type": "document", "key": None, **DEFAULT_TENANT},
            "context": {},
        },
    ),
    "resource-type-and-key": (
        call("check_all_tenants", "alice", "read", "document:readme"),
        {
            "user": {"key": "alice"},
            "action": "read",
            "resource": {"type": "document", "key": "readme", **DEFAULT_TENANT},
            "context": {},
        },
    ),
    "user-dict-resource-dict": (
        call(
            "check_all_tenants",
            {"key": "alice", "email": "alice@example.com", "attributes": ATTRIBUTES},
            "edit",
            {"type": "document", "key": "readme", "attributes": {"owner": "bob"}},
        ),
        {
            "user": {"key": "alice", "email": "alice@example.com", "attributes": ATTRIBUTES},
            "action": "edit",
            "resource": {
                "type": "document",
                "key": "readme",
                "attributes": {"owner": "bob"},
                **DEFAULT_TENANT,
            },
            "context": {},
        },
    ),
    # Sent as given: the PDP decides in each tenant in turn, whatever the resource names.
    "resource-tenant": (
        call("check_all_tenants", "alice", "read", {"type": "document", "tenant": "t1"}),
        {
            "user": {"key": "alice"},
            "action": "read",
            "resource": {"type": "document", "tenant": "t1", "context": {"tenant": "t1"}},
            "context": {},
        },
    ),
    "context": (
        call("check_all_tenants", "alice", "read", "document", {"ip": "10.0.0.1"}),
        {
            "user": {"key": "alice"},
            "action": "read",
            "resource": {"type": "document", "key": None, **DEFAULT_TENANT},
            "context": {"ip": "10.0.0.1"},
        },
    ),
    "keywords": (
        call(
            "check_all_tenants",
            user="alice",
            action="read",
            resource="document",
            context={"ip": "10.0.0.1"},
        ),
        {
            "user": {"key": "alice"},
            "action": "read",
            "resource": {"type": "document", "key": None, **DEFAULT_TENANT},
            "context": {"ip": "10.0.0.1"},
        },
    ),
}


@pytest.mark.parametrize("flavour", FLAVOURS)
@pytest.mark.parametrize(("target", "body"), REQUESTS.values(), ids=REQUESTS.keys())
def test_check_all_tenants_posts_the_user_action_resource_and_context_to_the_pdp(
    httpserver: HTTPServer,
    config: PermitConfig,
    target: Call,
    body: dict[str, Any],
    flavour: str,
) -> None:
    httpserver.expect_request(ALL_TENANTS, method="POST").respond_with_json(answer())

    invoke(config, flavour, target)

    assert [sent(request) for request, _ in httpserver.log] == [
        {"method": "POST", "path": ALL_TENANTS, "query": [], "body": body}
    ]
    assert [sent_headers(request) for request, _ in httpserver.log] == [JSON_HEADERS]


@pytest.mark.parametrize(("target", "_body"), REQUESTS.values(), ids=REQUESTS.keys())
def test_check_all_tenants_sends_the_query_check_sends_for_the_same_arguments(
    httpserver: HTTPServer, config: PermitConfig, target: Call, _body: object
) -> None:
    httpserver.expect_request(ALL_TENANTS, method="POST").respond_with_json(answer())
    httpserver.expect_request(CHECK, method="POST").respond_with_json({"allow": True})

    invoke(config, "async", target)
    invoke(config, "async", call("check", *target.args, **target.kwargs))

    [(all_tenants, _), (check, _)] = httpserver.log
    assert (all_tenants.path, check.path) == (ALL_TENANTS, CHECK)
    assert sent(all_tenants)["body"] == sent(check)["body"]


async def test_check_all_tenants_merges_the_query_context_over_the_context_store(
    httpserver: HTTPServer, config: PermitConfig
) -> None:
    enforcer = Enforcer(config)
    enforcer.context_store.add({"region": "eu", "flags": {"a": 1}})
    httpserver.expect_request(ALL_TENANTS, method="POST").respond_with_json(answer())

    await enforcer.check_all_tenants("alice", "read", "document", {"flags": {"b": 2}})

    assert [sent(request)["body"]["context"] for request, _ in httpserver.log] == [
        {"region": "eu", "flags": {"a": 1, "b": 2}}
    ]
    assert enforcer.context_store.get_derived_context({}) == {"region": "eu", "flags": {"a": 1}}


@pytest.mark.parametrize("flavour", FLAVOURS)
@pytest.mark.parametrize(
    "user", [{"attributes": ATTRIBUTES}, {"key": None}], ids=["no-key", "null-key"]
)
def test_check_all_tenants_rejects_a_user_without_a_key_before_sending(
    httpserver: HTTPServer, config: PermitConfig, user: dict[str, Any], flavour: str
) -> None:
    with pytest.raises(ValidationError):
        invoke(config, flavour, call("check_all_tenants", user, "read", "document"))

    assert httpserver.log == []


# --- the answer --------------------------------------------------------------------------


@pytest.mark.parametrize("flavour", FLAVOURS)
def test_check_all_tenants_returns_each_allowed_tenant_with_its_key_and_attributes(
    httpserver: HTTPServer, config: PermitConfig, flavour: str
) -> None:
    httpserver.expect_request(ALL_TENANTS, method="POST").respond_with_json(
        answer(
            entry("t2", attributes={"tier": "gold", "region": {"name": "eu"}}),
            entry("t1", attributes={}),
            {"allow": True, "tenant": {"key": "t3"}},
        )
    )

    tenants = invoke(config, flavour, QUERY)

    assert tenants == [
        TenantDetails(key="t2", attributes={"tier": "gold", "region": {"name": "eu"}}),
        TenantDetails(key="t1", attributes={}),
        TenantDetails(key="t3", attributes={}),
    ]
    assert isinstance(tenants, list)
    assert [type(tenant) for tenant in tenants] == [TenantDetails] * 3


@pytest.mark.parametrize("flavour", FLAVOURS)
def test_check_all_tenants_returns_an_empty_list_when_the_user_is_allowed_in_no_tenant(
    httpserver: HTTPServer, config: PermitConfig, flavour: str
) -> None:
    httpserver.expect_request(ALL_TENANTS, method="POST").respond_with_json(answer())

    assert invoke(config, flavour, QUERY) == []


@pytest.mark.parametrize("flavour", FLAVOURS)
def test_check_all_tenants_leaves_out_a_tenant_the_pdp_answers_allow_false_for(
    httpserver: HTTPServer, config: PermitConfig, flavour: str
) -> None:
    """The PDP's own policy lists allowed tenants only, but its schema has room for a deny."""
    httpserver.expect_request(ALL_TENANTS, method="POST").respond_with_json(
        answer(entry("t1", allow=False), entry("t2"), entry("t3", allow=False))
    )

    assert invoke(config, flavour, QUERY) == [TenantDetails(key="t2", attributes={})]


# 200 answers the SDK cannot read, and what the error says is wrong with each.
NO_LIST = 'the answer is not a JSON object with an "allowed_tenants" list'
NOT_A_TENANT_DECISION = (
    'is not a JSON object whose "allow" is true or false and whose "tenant" is a JSON object '
    'with a "key"'
)


def unreadable_entry(position: int, entries: int) -> str:
    return f'the answer\'s "allowed_tenants" entry {position} of {entries} {NOT_A_TENANT_DECISION}'


MALFORMED = {
    "body-list": ([entry("t1")], NO_LIST),
    "body-null": (None, NO_LIST),
    "body-string": ("allowed_tenants", NO_LIST),
    "empty-object": ({}, NO_LIST),
    "allowed-tenants-null": ({"allowed_tenants": None}, NO_LIST),
    "allowed-tenants-object": ({"allowed_tenants": entry("t1")}, NO_LIST),
    # The policy engine's own shape, which the PDP unwraps.
    "result-wrapper": ({"result": answer(entry("t1"))}, NO_LIST),
    "entry-string": (answer("t1"), unreadable_entry(1, 1)),
    "entry-without-allow": (answer({"tenant": {"key": "t1"}}), unreadable_entry(1, 1)),
    "allow-string": (answer(entry("t1", allow="true")), unreadable_entry(1, 1)),
    "allow-number": (answer(entry("t1", allow=1)), unreadable_entry(1, 1)),
    "allow-null": (answer(entry("t1", allow=None)), unreadable_entry(1, 1)),
    "entry-without-tenant": (answer({"allow": True}), unreadable_entry(1, 1)),
    "tenant-string": (answer({"allow": True, "tenant": "t1"}), unreadable_entry(1, 1)),
    "tenant-without-key": (
        answer({"allow": True, "tenant": {"attributes": {}}}),
        unreadable_entry(1, 1),
    ),
    "tenant-key-null": (answer({"allow": True, "tenant": {"key": None}}), unreadable_entry(1, 1)),
    "tenant-attributes-list": (answer(entry("t1", attributes=["tier"])), unreadable_entry(1, 1)),
    # One unreadable entry fails the whole answer: no partial list comes back.
    "valid-then-malformed": (
        answer(entry("t1"), entry("t2"), {"allow": True}),
        unreadable_entry(3, 3),
    ),
    "malformed-allow-false": (answer(entry("t1"), {"allow": False}), unreadable_entry(2, 2)),
}


@pytest.mark.parametrize("flavour", FLAVOURS)
@pytest.mark.parametrize(("body", "problem"), MALFORMED.values(), ids=MALFORMED.keys())
def test_an_answer_check_all_tenants_cannot_read_raises_a_connection_error(
    *,
    httpserver: HTTPServer,
    config: PermitConfig,
    body: object,
    problem: str,
    flavour: str,
) -> None:
    httpserver.expect_request(ALL_TENANTS, method="POST").respond_with_json(body)

    error = raise_from(httpserver, config, flavour, QUERY)

    assert str(error) == (
        f"permit.check_all_tenants() got status 200 from the PDP at {config.pdp}, but "
        f"{problem}, so the SDK cannot read an answer from it.\n"
        f"Response body: {body!r}\n"
        "Check that the PDP URL points at a Permit PDP, and that nothing in between, such as a "
        "proxy, rewrites its answers.\n"
        f"Read more about setting up the PDP at {DOCS_LINK}"
    )
    assert error.original_error is None


@pytest.mark.parametrize("flavour", FLAVOURS)
@pytest.mark.parametrize(
    ("body", "content_type", "problem"),
    [
        # aiohttp reads an empty body as null.
        ("", "application/json", NO_LIST),
        ('{"allowed_tenants": [', "application/json", "the answer is not valid JSON"),
        (
            json.dumps(answer(entry("t1"))),
            "text/html",
            "the answer is labelled text/html, not JSON",
        ),
    ],
    ids=["empty", "truncated", "html"],
)
def test_a_body_that_is_not_json_raises_a_connection_error(
    *,
    httpserver: HTTPServer,
    config: PermitConfig,
    body: str,
    content_type: str,
    problem: str,
    flavour: str,
) -> None:
    httpserver.expect_request(ALL_TENANTS, method="POST").respond_with_data(
        body, status=200, content_type=content_type
    )

    error = raise_from(httpserver, config, flavour, QUERY)

    assert str(error).startswith(
        f"permit.check_all_tenants() got status 200 from the PDP at {config.pdp}, but "
        f"{problem}, so the SDK cannot read an answer from it.\n"
    )


# --- error statuses ----------------------------------------------------------------------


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
    """The cloud PDP does not serve /allowed/all-tenants and answers 404 for it.

    Away from the cloud PDP's address, a proxy in front of a container PDP may answer so too.
    The error names get_user_permissions() as what a hosted PDP answers instead.
    """
    httpserver.expect_request(ALL_TENANTS, method="POST").respond_with_data(
        body, status=404, content_type=content_type
    )

    error = raise_from(httpserver, config, flavour, QUERY)

    assert str(error) == (
        f"permit.check_all_tenants() got status code 404 from the PDP at {config.pdp} for "
        "/allowed/all-tenants, which only the container PDP serves; the cloud PDP answers 404 "
        f"for it. If {config.pdp} is a container PDP, check that no proxy or gateway in front "
        "of it drops /allowed/all-tenants. Otherwise:\n"
        "Point the SDK's `pdp` setting at a container PDP to use it. On a hosted PDP, such as "
        "the cloud PDP, call permit.get_user_permissions() with no `tenants` filter instead: "
        "it lists the user's permissions in every tenant.\n"
        f"Read more about setting up the PDP at {DOCS_LINK}"
    )
    assert error.original_error is None


@pytest.mark.parametrize("flavour", FLAVOURS)
@pytest.mark.parametrize(
    ("status", "body", "shown"),
    [
        (500, {"detail": "policy engine unavailable"}, "{'detail': 'policy engine unavailable'}"),
        (
            502,
            {"detail": "OPA request failed (status: 500)"},
            "{'detail': 'OPA request failed (status: 500)'}",
        ),
        (504, "OPA request timed out", "OPA request timed out"),
        (401, "Invalid PDP API Key", "Invalid PDP API Key"),
        (
            422,
            {"detail": [{"loc": ["body", "action"], "msg": "field required"}]},
            "{'detail': [{'loc': ['body', 'action'], 'msg': 'field required'}]}",
        ),
    ],
    ids=["500", "502", "504-plain-text", "401-plain-text", "422"],
)
def test_an_error_status_raises_a_connection_error_with_the_status_and_body(
    *,
    httpserver: HTTPServer,
    config: PermitConfig,
    status: int,
    body: object,
    shown: str,
    flavour: str,
) -> None:
    handler = httpserver.expect_request(ALL_TENANTS, method="POST")
    if isinstance(body, str):
        handler.respond_with_data(body, status=status, content_type="text/plain")
    else:
        handler.respond_with_json(body, status=status)

    error = raise_from(httpserver, config, flavour, QUERY)

    assert str(error) == (
        f"permit.check_all_tenants() got status code {status} from the PDP at {config.pdp}.\n"
        f"Response body: {shown}\n"
        f"Read more about setting up the PDP at {DOCS_LINK}"
    )
    assert error.original_error is None


@pytest.mark.parametrize("flavour", FLAVOURS)
def test_check_all_tenants_raises_a_connection_error_when_the_pdp_is_unreachable(
    config: PermitConfig, flavour: str
) -> None:
    config.pdp = "http://localhost:1"

    with pytest.raises(
        PermitConnectionError, match="cannot connect to the PDP container"
    ) as raised:
        invoke(config, flavour, QUERY)

    assert raised.value.original_error is not None
