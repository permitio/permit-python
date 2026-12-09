"""Offline tests for permit.elements.login_as() (PER-16177, PER-16801).

It is called through the async and the blocking client, each closed once the call returns,
and the test checks the request it puts on the wire (method, path, query string, headers
and JSON body), what the response parses into, that ``repr()`` and ``str()`` of the
response leave out the credentials it carries, and that the API's error response raises
the matching ``PermitApiError``. Every request is served by a local ``pytest_httpserver``
and the API context is pre-populated, so no API key and no ``/v2/api-key/scope`` lookup
are needed.
"""

import asyncio
import inspect
from collections.abc import Mapping
from typing import Any
from uuid import UUID

import pytest
from pytest_httpserver import HTTPServer

from permit import Permit
from permit.api.elements import EmbeddedLoginRequestOutput, UserLoginAsResponse
from permit.config import PermitConfig
from permit.exceptions import PermitApiError
from permit.sync import Permit as SyncPermit
from tests.utils import JSON_HEADERS, NOT_FOUND, sent, sent_headers

FLAVOURS = ["async", "sync"]
LOGIN_AS = "/v2/auth/elements_login_as"
USER_ID = "01234567-89ab-cdef-0123-456789abcdef"
TENANT_ID = "fedcba98-7654-3210-fedc-ba9876543210"
TICKET: dict[str, Any] = {"redirect_url": "https://app.example.com/login?token=abc", "token": "abc"}

# The API's answer with, without, and with a null element_bearer_token, the token of the
# private-browsing login, and the value the response's field then holds.
BEARER_TICKETS: dict[str, tuple[Mapping[str, Any], str | None]] = {
    "sent": ({**TICKET, "element_bearer_token": "elements-bearer"}, "elements-bearer"),
    "absent": (TICKET, None),
    "null": ({**TICKET, "element_bearer_token": None}, None),
}

# Every value below that completes a login holds SECRET. The redirect URL does too: opening
# it logs the user in.
SECRET = "s3cr3t-sentinel"
SECRET_TICKET: dict[str, Any] = {
    "redirect_url": f"https://api.example.com/v2/auth/login_elements?token={SECRET}-login",
    "token": f"{SECRET}-login",
    "element_bearer_token": f"{SECRET}-bearer",
}

# The ids login_as() is called with, and the ids it sends: a UUID in its canonical
# hyphenated form, not UUID.hex.
IDS: dict[str, tuple[str | UUID, str | UUID, dict[str, str]]] = {
    "keys": ("alice", "acme", {"user_id": "alice", "tenant_id": "acme"}),
    "uuids": (UUID(USER_ID), UUID(TENANT_ID), {"user_id": USER_ID, "tenant_id": TENANT_ID}),
}


async def _login_as_async(
    config: PermitConfig, user: str | UUID, tenant: str | UUID
) -> UserLoginAsResponse:
    async with Permit(config) as permit:
        return await permit.elements.login_as(user, tenant)


def login_as(
    config: PermitConfig, flavour: str, user: str | UUID, tenant: str | UUID
) -> UserLoginAsResponse:
    """Call ``permit.elements.login_as()`` on a new async or blocking client, then close it."""
    if flavour == "async":
        return asyncio.run(_login_as_async(config, user, tenant))
    with SyncPermit(config) as permit:
        result = permit.elements.login_as(user, tenant)
    assert not inspect.isawaitable(result)
    return result


@pytest.mark.parametrize("flavour", FLAVOURS)
@pytest.mark.parametrize(("user", "tenant", "body"), IDS.values(), ids=IDS.keys())
def test_login_as_request_and_response(
    *,
    httpserver: HTTPServer,
    config: PermitConfig,
    user: str | UUID,
    tenant: str | UUID,
    body: dict[str, str],
    flavour: str,
) -> None:
    """The response gets ``content``, which holds the redirect URL for a header login."""
    httpserver.expect_request(LOGIN_AS, method="POST").respond_with_json(TICKET)

    result = login_as(config, flavour, user, tenant)

    assert [sent(request) for request, _ in httpserver.log] == [
        {"method": "POST", "path": LOGIN_AS, "query": [], "body": body}
    ]
    assert [sent_headers(request) for request, _ in httpserver.log] == [JSON_HEADERS]
    assert type(result) is UserLoginAsResponse
    assert result == UserLoginAsResponse(**TICKET, content={"url": TICKET["redirect_url"]})


@pytest.mark.parametrize("flavour", FLAVOURS)
def test_login_as_raises_the_api_error_for_an_unknown_user(
    httpserver: HTTPServer, config: PermitConfig, flavour: str
) -> None:
    httpserver.expect_request(LOGIN_AS, method="POST").respond_with_json(
        NOT_FOUND.body, status=NOT_FOUND.status
    )

    with pytest.raises(PermitApiError) as raised:
        login_as(config, flavour, "alice", "acme")

    assert type(raised.value) is NOT_FOUND.raises
    assert raised.value.status_code == NOT_FOUND.status
    assert raised.value.details == NOT_FOUND.body
    assert len(httpserver.log) == 1


@pytest.mark.parametrize("flavour", FLAVOURS)
@pytest.mark.parametrize(("answer", "bearer"), BEARER_TICKETS.values(), ids=BEARER_TICKETS.keys())
def test_login_as_returns_the_element_bearer_token(
    *,
    httpserver: HTTPServer,
    config: PermitConfig,
    answer: Mapping[str, Any],
    bearer: str | None,
    flavour: str,
) -> None:
    """``element_bearer_token`` is a field of the response, None when the API sends none."""
    httpserver.expect_request(LOGIN_AS, method="POST").respond_with_json(answer)

    result = login_as(config, flavour, "alice", "acme")

    assert result.element_bearer_token == bearer
    assert result == UserLoginAsResponse(**answer, content={"url": TICKET["redirect_url"]})


@pytest.mark.parametrize("flavour", FLAVOURS)
def test_login_as_response_repr_leaves_out_the_credentials(
    httpserver: HTTPServer, config: PermitConfig, flavour: str
) -> None:
    """``repr()`` and ``str()`` leave out the tokens, the redirect URL and ``content``.

    They stay readable as attributes, and in ``dict()``, for the login route to return.
    """
    httpserver.expect_request(LOGIN_AS, method="POST").respond_with_json(SECRET_TICKET)

    result = login_as(config, flavour, "alice", "acme")

    for shown in (repr(result), str(result)):
        assert SECRET not in shown
        assert "error_code=None" in shown
    assert result.token == SECRET_TICKET["token"]
    assert result.element_bearer_token == SECRET_TICKET["element_bearer_token"]
    assert result.redirect_url == SECRET_TICKET["redirect_url"]
    assert result.content == {"url": SECRET_TICKET["redirect_url"]}
    assert result.dict() == {
        **SECRET_TICKET,
        "error": None,
        "error_code": None,
        "extra": None,
        "content": {"url": SECRET_TICKET["redirect_url"]},
    }


def test_login_ticket_repr_leaves_out_the_credentials() -> None:
    """The model ``permit.api.elements_login_as()`` is typed to return hides them too."""
    ticket = EmbeddedLoginRequestOutput(**SECRET_TICKET)

    assert SECRET not in repr(ticket)
    assert SECRET not in str(ticket)
    assert ticket.element_bearer_token == SECRET_TICKET["element_bearer_token"]
