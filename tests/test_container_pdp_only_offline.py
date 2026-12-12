"""Offline tests for the routes only the container PDP serves (PER-16340).

The hosted cloud PDP serves the decision routes, ``/user-tenants`` among them, and
``/health``. It answers 404, with an empty body, for the routes it does not serve: the
``/local`` routes of ``permit.pdp_api``, and the ``/facts`` routes that the facts methods of
``permit.api`` call with ``proxy_facts_via_pdp`` on. The SDK raises that 404 as an error
that names the route and says it needs the container PDP, and keeps its usual error for a
404 that is a real "not found": a container PDP's, which has a JSON body, or the API's,
which a container PDP's ``/facts`` routes pass on. A client created with
``proxy_facts_via_pdp`` on and the cloud PDP as its ``pdp`` warns, at the line that created
it. ``get_user_tenants()`` raises a 404 for ``/user-tenants`` as any other error status of
the PDP, even from the cloud PDP's address.

Each call goes through the async and the blocking client, each closed once the call
returns. Every request is served by a local ``pytest_httpserver`` and the API context is
pre-populated, so no API key and no ``/v2/api-key/scope`` lookup are needed.
"""

import asyncio
import gc
import inspect
import os
import re
import runpy
import socket
import subprocess
import sys
import traceback
import warnings
import weakref
from collections.abc import Callable, Iterator
from operator import attrgetter
from pathlib import Path
from typing import Any, Literal

import aiohttp
import pytest
from pytest_httpserver import HTTPServer
from werkzeug import Request, Response

from permit import Permit, PermitConnectionError
from permit.config import PermitConfig
from permit.exceptions import PermitApiError, PermitNotFoundError
from permit.sync import Permit as SyncPermit
from permit.utils.cloud_pdp import container_pdp_only_message
from permit.utils.sdk_logger import REDACTED
from tests.facts_methods import CASES, NEW_USER, Case, on_pdp, page
from tests.utils import (
    CLOUD_PDP_URL,
    JSON_HEADERS,
    Call,
    call,
    close_client,
    invoke_permit,
    sent,
    sent_headers,
)

FLAVOURS = ["async", "sync"]
CLOUD_PDP_HOST = "cloudpdp.api.permit.io"
DOCS_LINK = "https://docs.permit.io/sdk/python/quickstart-python/#2-setup-your-pdp-policy-decision-point-container"
USE_A_CONTAINER_PDP = "Point the SDK's `pdp` setting at a container PDP to use it."
USE_A_CONTAINER_PDP_FOR_FACTS = (
    "Point the SDK's `pdp` setting at a container PDP to use it, or turn proxy_facts_via_pdp "
    "off to send facts to the Permit REST API."
)


def container_pdp_only(route: str, pdp_url: str, advice: str) -> str:
    """The message of the error for the cloud PDP's 404 for ``route``, at its address."""
    return (
        f"The SDK got status code 404 from the PDP at {pdp_url}: only the container PDP "
        f"serves {route}, and the cloud PDP does not.\n"
        f"{advice}\n"
        f"Read more about setting up the PDP at {DOCS_LINK}"
    )


def container_pdp_only_elsewhere(route: str, pdp_url: str, advice: str) -> str:
    """The message of the error for a 404 like the cloud PDP's, from another address.

    A container PDP serves ``route``, so a 404 for it from ``pdp_url`` is the cloud PDP's
    under another address, or that of a proxy or gateway in front of a container PDP.
    """
    return (
        f"The SDK got status code 404 from the PDP at {pdp_url} for {route}, which only the "
        f"container PDP serves; the cloud PDP answers 404 for it. If {pdp_url} is a container "
        f"PDP, check that no proxy or gateway in front of it drops {route}. Otherwise:\n"
        f"{advice}\n"
        f"Read more about setting up the PDP at {DOCS_LINK}"
    )


@pytest.fixture
def cloud_pdp_url(pdp_server: HTTPServer, monkeypatch: pytest.MonkeyPatch) -> str:
    """A cloud PDP address whose host resolves to ``pdp_server``, on its port."""
    # aiohttp resolves names with socket.getaddrinfo unless aiodns is installed.
    assert aiohttp.resolver.DefaultResolver is aiohttp.ThreadedResolver, (
        "aiohttp resolves names without socket.getaddrinfo here; uninstall aiodns"
    )
    resolve = socket.getaddrinfo

    def resolve_the_cloud_pdp_locally(
        host: bytes | str | None, *args: Any, **kwargs: Any
    ) -> list[Any]:
        return resolve("127.0.0.1" if host == CLOUD_PDP_HOST else host, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", resolve_the_cloud_pdp_locally)
    return f"http://{CLOUD_PDP_HOST}:{pdp_server.port}"


# --- get_user_tenants(), which the cloud PDP serves -----------------------------------


@pytest.mark.parametrize("flavour", FLAVOURS)
def test_get_user_tenants_raises_the_cloud_pdps_empty_404_with_its_status_and_body(
    pdp_server: HTTPServer, split_config: PermitConfig, cloud_pdp_url: str, flavour: str
) -> None:
    """The cloud PDP serves /user-tenants (PER-17941), so no 404 for it asks for a container."""
    split_config.pdp = cloud_pdp_url
    pdp_server.expect_request("/user-tenants", method="POST").respond_with_data("", status=404)

    with pytest.raises(PermitConnectionError) as raised:
        invoke_permit(split_config, flavour, call("get_user_tenants", "alice"))

    assert str(raised.value) == (
        "permit.get_user_tenants() got an unexpected status code: 404 from the PDP at "
        f"{cloud_pdp_url}.\n"
        "Response body: <empty error body>\n"
        f"Read more about setting up the PDP at {DOCS_LINK}"
    )
    assert len(pdp_server.log) == 1


# --- facts through the PDP ------------------------------------------------------------


# The facts methods that send their request to the PDP with proxy_facts_via_pdp on: all but
# tenants.create_user(), which always goes to the API.
PDP_CASES = {name: case for name, case in CASES.items() if on_pdp(case)}


@pytest.mark.parametrize("flavour", FLAVOURS)
@pytest.mark.parametrize("case", PDP_CASES.values(), ids=PDP_CASES.keys())
def test_a_facts_method_raises_the_cloud_pdp_404_as_an_api_error_that_asks_for_a_container_pdp(
    *,
    httpserver: HTTPServer,
    pdp_server: HTTPServer,
    split_config: PermitConfig,
    case: Case,
    flavour: str,
) -> None:
    split_config.proxy_facts_via_pdp = True
    pdp_server.expect_request(case.path, method=case.method).respond_with_data("", status=404)

    with pytest.raises(PermitApiError) as raised:
        invoke_permit(split_config, flavour, case.call)

    message = container_pdp_only_elsewhere(
        f"{case.method} {case.path}", split_config.pdp, USE_A_CONTAINER_PDP_FOR_FACTS
    )
    assert type(raised.value) is PermitApiError
    assert str(raised.value) == message
    assert raised.value.message == message
    assert raised.value.details == {"details": "", "message": message}
    assert raised.value.status_code == 404
    assert [sent(request) for request, _ in pdp_server.log] == [case.request]
    assert [sent_headers(request) for request, _ in pdp_server.log] == [JSON_HEADERS]
    assert httpserver.log == []


NOT_FOUND_DETAILS = {
    "id": "request-1",
    "title": "The requested data was not found",
    "error_code": "NOT_FOUND",
    "message": "Tenant with key 'acme' was not found.",
}


@pytest.mark.parametrize("flavour", FLAVOURS)
@pytest.mark.parametrize(
    "case",
    [CASES["tenants.delete"], CASES["users.update"]],
    ids=["tenants.delete", "users.update"],
)
def test_the_apis_404_through_a_container_pdp_keeps_its_not_found_error(
    *,
    httpserver: HTTPServer,
    pdp_server: HTTPServer,
    split_config: PermitConfig,
    case: Case,
    flavour: str,
) -> None:
    """A container PDP's /facts routes pass on the API's 404 for an object that is missing."""
    split_config.proxy_facts_via_pdp = True
    pdp_server.expect_request(case.path, method=case.method).respond_with_json(
        NOT_FOUND_DETAILS, status=404
    )

    with pytest.raises(PermitApiError) as raised:
        invoke_permit(split_config, flavour, case.call)

    assert type(raised.value) is PermitNotFoundError
    assert str(raised.value) == (
        "The requested data was not found (NOT_FOUND)\n"
        "Tenant with key 'acme' was not found.\n"
        "For more information: https://permit-io.slack.com/ssb/redirect (Request ID: request-1)"
    )
    assert raised.value.details == NOT_FOUND_DETAILS
    assert len(pdp_server.log) == 1
    assert httpserver.log == []


# A route of each kind that only the container PDP serves, and a call that requests it.
container_pdp_only_routes = pytest.mark.parametrize(
    ("proxy_facts_via_pdp", "method", "path", "target"),
    [
        (True, "POST", "/facts/users", CASES["users.create"].call),
        (False, "GET", "/local/role_assignments", call("pdp_api.role_assignments.list")),
    ],
    ids=["facts", "pdp_api"],
)


@pytest.mark.parametrize("flavour", FLAVOURS)
@container_pdp_only_routes
def test_a_container_pdps_own_404_keeps_the_api_error_it_raised(
    *,
    pdp_server: HTTPServer,
    split_config: PermitConfig,
    proxy_facts_via_pdp: bool,
    method: str,
    path: str,
    target: Call,
    flavour: str,
) -> None:
    """A container PDP answers a route it does not serve with a JSON 404."""
    split_config.proxy_facts_via_pdp = proxy_facts_via_pdp
    pdp_server.expect_request(path, method=method).respond_with_json(
        {"detail": "Not Found"}, status=404
    )

    with pytest.raises(PermitApiError) as raised:
        invoke_permit(split_config, flavour, target)

    assert type(raised.value) is PermitApiError
    assert str(raised.value) == "404 API Error: {'detail': 'Not Found'}"
    assert raised.value.details == {"detail": "Not Found"}


@pytest.mark.parametrize("flavour", FLAVOURS)
@container_pdp_only_routes
def test_a_404_whose_body_is_only_whitespace_keeps_the_api_error_it_raised(
    *,
    pdp_server: HTTPServer,
    split_config: PermitConfig,
    proxy_facts_via_pdp: bool,
    method: str,
    path: str,
    target: Call,
    flavour: str,
) -> None:
    """Only a 404 with no body at all is the cloud PDP's, away from its address."""
    split_config.proxy_facts_via_pdp = proxy_facts_via_pdp
    pdp_server.expect_request(path, method=method).respond_with_data(
        " \n", status=404, content_type="text/plain"
    )

    with pytest.raises(PermitApiError) as raised:
        invoke_permit(split_config, flavour, target)

    assert type(raised.value) is PermitApiError
    assert str(raised.value) == "404 API Error: {'details': ' \\n'}"
    assert raised.value.details == {"details": " \n"}
    assert len(pdp_server.log) == 1


@pytest.mark.parametrize("flavour", FLAVOURS)
def test_the_apis_empty_404_keeps_its_api_error_with_proxy_facts_via_pdp_off(
    httpserver: HTTPServer, pdp_server: HTTPServer, split_config: PermitConfig, flavour: str
) -> None:
    """Only the PDP's container-only routes read an empty 404 as the cloud PDP's."""
    path = "/v2/facts/test-project/test-env/users"
    httpserver.expect_request(path, method="POST").respond_with_data("", status=404)

    with pytest.raises(PermitApiError) as raised:
        invoke_permit(split_config, flavour, CASES["users.create"].call)

    assert type(raised.value) is PermitApiError
    assert str(raised.value) == "404 API Error: {'details': ''}"
    assert [sent(request) for request, _ in httpserver.log] == [
        {"method": "POST", "path": path, "query": [], "body": NEW_USER}
    ]
    assert pdp_server.log == []


# --- permit.pdp_api -------------------------------------------------------------------


LOCAL_ROLE_ASSIGNMENTS = "/local/role_assignments"


@pytest.mark.parametrize("flavour", FLAVOURS)
def test_pdp_api_raises_the_cloud_pdp_404_as_an_api_error_that_asks_for_a_container_pdp(
    httpserver: HTTPServer, pdp_server: HTTPServer, split_config: PermitConfig, flavour: str
) -> None:
    pdp_server.expect_request(LOCAL_ROLE_ASSIGNMENTS, method="GET").respond_with_data(
        "", status=404
    )

    with pytest.raises(PermitApiError) as raised:
        invoke_permit(
            split_config, flavour, call("pdp_api.role_assignments.list", user_key="alice")
        )

    message = container_pdp_only_elsewhere(
        f"GET {LOCAL_ROLE_ASSIGNMENTS}", split_config.pdp, USE_A_CONTAINER_PDP
    )
    assert type(raised.value) is PermitApiError
    assert str(raised.value) == message
    assert raised.value.details == {"details": "", "message": message}
    assert [sent(request) for request, _ in pdp_server.log] == [
        {
            "method": "GET",
            "path": LOCAL_ROLE_ASSIGNMENTS,
            "query": list(page(user="alice")),
            "body": None,
        }
    ]
    assert [sent_headers(request) for request, _ in pdp_server.log] == [JSON_HEADERS]
    assert httpserver.log == []


@pytest.mark.parametrize("flavour", FLAVOURS)
@pytest.mark.parametrize("status", [401, 500])
def test_another_empty_error_status_keeps_the_api_error_it_raised(
    pdp_server: HTTPServer, split_config: PermitConfig, status: int, flavour: str
) -> None:
    pdp_server.expect_request(LOCAL_ROLE_ASSIGNMENTS).respond_with_data("", status=status)

    with pytest.raises(PermitApiError) as raised:
        invoke_permit(split_config, flavour, call("pdp_api.role_assignments.list"))

    assert type(raised.value) is PermitApiError
    assert str(raised.value) == f"{status} API Error: {{'details': ''}}"


@pytest.mark.parametrize("flavour", FLAVOURS)
def test_any_404_from_the_cloud_pdps_host_asks_for_a_container_pdp(
    pdp_server: HTTPServer, split_config: PermitConfig, cloud_pdp_url: str, flavour: str
) -> None:
    """At the cloud PDP's address, a 404 with a body counts as the cloud PDP's too."""
    split_config.pdp = cloud_pdp_url
    pdp_server.expect_request(LOCAL_ROLE_ASSIGNMENTS).respond_with_data(
        '{"detail": "Not Found"}', status=404, content_type="application/json"
    )

    with pytest.raises(PermitApiError) as raised:
        invoke_permit(split_config, flavour, call("pdp_api.role_assignments.list"))

    message = container_pdp_only(
        f"GET {LOCAL_ROLE_ASSIGNMENTS}", cloud_pdp_url, USE_A_CONTAINER_PDP
    )
    assert type(raised.value) is PermitApiError
    assert str(raised.value) == message
    assert raised.value.details == {"details": '{"detail": "Not Found"}', "message": message}
    assert len(pdp_server.log) == 1


@pytest.mark.parametrize("flavour", FLAVOURS)
def test_the_cloud_pdps_404_in_a_charset_that_is_not_a_text_encoding_asks_for_a_container_pdp(
    pdp_server: HTTPServer, split_config: PermitConfig, cloud_pdp_url: str, flavour: str
) -> None:
    """Its body is read as UTF-8, rather than raise Python's LookupError (PER-18023)."""
    split_config.pdp = cloud_pdp_url
    pdp_server.expect_request(LOCAL_ROLE_ASSIGNMENTS).respond_with_data(
        '{"detail": "Not Found"}', status=404, content_type="application/json; charset=base64"
    )

    with pytest.raises(PermitApiError) as raised:
        invoke_permit(split_config, flavour, call("pdp_api.role_assignments.list"))

    message = container_pdp_only(
        f"GET {LOCAL_ROLE_ASSIGNMENTS}", cloud_pdp_url, USE_A_CONTAINER_PDP
    )
    assert type(raised.value) is PermitApiError
    assert str(raised.value) == message
    assert raised.value.details == {"details": '{"detail": "Not Found"}', "message": message}
    assert len(pdp_server.log) == 1


# --- redaction ------------------------------------------------------------------------


# Long enough for the SDK to redact it: it leaves keys shorter than 12 characters alone.
ECHOED_KEY = "permit_key_container_pdp_only_0123456789abcdef"


def not_found_echoing_the_key(request: Request) -> Response:
    """A 404 whose body echoes the ``Authorization`` header the request was sent with."""
    return Response(f"no such route, key: {request.headers['Authorization']}", status=404)


@pytest.mark.parametrize("flavour", FLAVOURS)
@pytest.mark.parametrize(
    ("target", "method", "path", "advice"),
    [
        (
            call("pdp_api.role_assignments.list"),
            "GET",
            LOCAL_ROLE_ASSIGNMENTS,
            USE_A_CONTAINER_PDP,
        ),
        (CASES["users.create"].call, "POST", "/facts/users", USE_A_CONTAINER_PDP_FOR_FACTS),
    ],
    ids=["pdp_api", "facts"],
)
def test_the_cloud_pdp_404_error_holds_no_key_its_body_echoes(
    *,
    pdp_server: HTTPServer,
    split_config: PermitConfig,
    cloud_pdp_url: str,
    target: Call,
    method: str,
    path: str,
    advice: str,
    flavour: str,
) -> None:
    split_config.token = ECHOED_KEY
    split_config.pdp = cloud_pdp_url
    split_config.proxy_facts_via_pdp = True
    pdp_server.expect_request(path, method=method).respond_with_handler(not_found_echoing_the_key)

    with (
        pytest.warns(UserWarning, match="^proxy_facts_via_pdp is on"),
        pytest.raises(PermitApiError) as raised,
    ):
        invoke_permit(split_config, flavour, target)

    message = container_pdp_only(f"{method} {path}", cloud_pdp_url, advice)
    assert type(raised.value) is PermitApiError
    assert str(raised.value) == message
    assert raised.value.details == {
        "details": f"no such route, key: Bearer {REDACTED}",
        "message": message,
    }
    assert ECHOED_KEY not in repr(raised.value.details)
    assert len(pdp_server.log) == 1


@pytest.mark.parametrize(
    ("pdp_url", "expected"),
    [
        (CLOUD_PDP_URL, container_pdp_only),
        ("http://pdp.example.com:7766", container_pdp_only_elsewhere),
    ],
    ids=["cloud-pdp", "elsewhere"],
)
def test_the_error_message_leaves_out_the_pdp_urls_user_and_password(
    pdp_url: str, expected: Callable[[str, str, str], str]
) -> None:
    """The message for an address with a user and password, which aiohttp never sends to."""
    message = container_pdp_only_message(
        "The SDK", "/allowed_url", pdp_url.replace("://", "://proxy-user:proxy-password@")
    )

    assert message == expected("/allowed_url", pdp_url, USE_A_CONTAINER_PDP)


@pytest.mark.parametrize("flavour", FLAVOURS)
def test_the_warning_hides_a_pdp_url_with_credentials(config: PermitConfig, flavour: str) -> None:
    config.pdp = CLOUD_PDP_URL.replace("://", "://proxy-user:proxy-password@")
    config.proxy_facts_via_pdp = True

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        client = create(config, flavour)
    close_client(client)

    assert [str(w.message) for w in caught] == [
        facts_proxied_to_the_cloud_pdp("<url with credentials hidden>")
    ]


# --- docstrings -----------------------------------------------------------------------


# The facts methods that send their request to the PDP's /facts routes with
# proxy_facts_via_pdp on, and those that always go to the Permit REST API.
FACTS_METHODS = [f"api.{name}" for name in PDP_CASES]
API_ONLY = [f"api.{name}" for name, case in CASES.items() if not on_pdp(case)]
FACTS_NOTE = (
    "Container PDP only with ``proxy_facts_via_pdp`` on: the request then goes to the PDP's "
    "``/facts`` routes, which the cloud PDP does not serve. It answers 404, which this method "
    "raises as a ``PermitApiError`` that says so."
)
NOTES = {
    **dict.fromkeys(FACTS_METHODS, FACTS_NOTE),
    "pdp_api.role_assignments.list": (
        "Container PDP only: the cloud PDP does not serve ``/local/role_assignments``. It "
        "answers 404, which this method raises as a ``PermitApiError`` that says so."
    ),
    "check_url": (
        "Container PDP only: the cloud PDP does not serve this query. It answers 404, which "
        "this method raises as a ``PermitConnectionError`` that says so."
    ),
    "check_all_tenants": (
        "Container PDP only: the cloud PDP does not serve this query. It answers 404, which "
        "this method raises as a ``PermitConnectionError`` that says so."
    ),
}


@pytest.fixture(params=FLAVOURS)
def client(request: pytest.FixtureRequest, config: PermitConfig) -> Iterator[Permit]:
    """An async or a blocking client, whose methods are only read, closed after the test."""
    if request.param == "async":
        permit = Permit(config)
        yield permit
        asyncio.run(permit.close())
    else:
        with SyncPermit(config) as blocking:
            yield blocking


def docstring(client: Permit, path: str) -> str:
    """The docstring of ``client.<path>``, with each run of whitespace made one space."""
    return " ".join((inspect.getdoc(attrgetter(path)(client)) or "").split())


@pytest.mark.parametrize("path", NOTES.keys())
def test_a_container_pdp_only_method_says_so_in_its_docstring(client: Permit, path: str) -> None:
    assert NOTES[path] in docstring(client, path)


@pytest.mark.parametrize("path", API_ONLY)
def test_a_facts_api_method_that_always_goes_to_the_api_does_not_say_container_pdp_only(
    client: Permit, path: str
) -> None:
    assert "Container PDP only" not in docstring(client, path)


def test_get_user_tenants_does_not_say_container_pdp_only(client: Permit) -> None:
    """The cloud PDP serves its query too (PER-17941)."""
    assert "Container PDP only" not in docstring(client, "get_user_tenants")


# --- the warning at creation ----------------------------------------------------------


def facts_proxied_to_the_cloud_pdp(pdp_url: str) -> str:
    return (
        "proxy_facts_via_pdp is on, so the facts methods of permit.api send their requests to "
        f"the PDP's /facts routes, but pdp is the cloud PDP ({pdp_url}), which does not serve "
        "them: each of those requests will fail with status code 404.\n"
        f"{USE_A_CONTAINER_PDP_FOR_FACTS}\n"
        f"Read more about setting up the PDP at {DOCS_LINK}"
    )


def create(config: PermitConfig, flavour: str) -> Permit:
    return Permit(config) if flavour == "async" else SyncPermit(config)


def caught_as_issued(caught: list[warnings.WarningMessage]) -> list[tuple[Any, ...]]:
    return [(w.category, str(w.message), w.filename, w.lineno) for w in caught]


@pytest.mark.parametrize("flavour", FLAVOURS)
def test_a_client_that_proxies_facts_to_the_cloud_pdp_warns_at_the_line_that_created_it(
    config: PermitConfig, flavour: str
) -> None:
    config.pdp = CLOUD_PDP_URL
    config.proxy_facts_via_pdp = True

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        line = sys._getframe().f_lineno + 1
        client = Permit(config) if flavour == "async" else SyncPermit(config)
    close_client(client)

    assert caught_as_issued(caught) == [
        (UserWarning, facts_proxied_to_the_cloud_pdp(CLOUD_PDP_URL), __file__, line)
    ]


@pytest.mark.parametrize("flavour", FLAVOURS)
def test_a_filter_for_the_module_that_created_the_client_applies_to_the_warning(
    config: PermitConfig, flavour: str
) -> None:
    """The warning belongs to the creating module, as one `warnings.warn` issued there would."""
    config.pdp = CLOUD_PDP_URL
    config.proxy_facts_via_pdp = True

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("ignore")
        warnings.filterwarnings("always", category=UserWarning, module=re.escape(__name__))
        close_client(create(config, flavour))

    assert [str(w.message) for w in caught] == [facts_proxied_to_the_cloud_pdp(CLOUD_PDP_URL)]


@pytest.mark.parametrize("flavour", FLAVOURS)
@pytest.mark.parametrize(
    ("pdp", "proxy_facts_via_pdp"),
    [("http://localhost:7766", True), (CLOUD_PDP_URL, False), ("http://localhost:7766", False)],
    ids=["container-pdp", "proxy-off", "container-pdp-proxy-off"],
)
def test_no_warning_without_both_the_facts_proxy_and_the_cloud_pdp(
    *, config: PermitConfig, pdp: str, proxy_facts_via_pdp: bool, flavour: str
) -> None:
    config.pdp = pdp
    config.proxy_facts_via_pdp = proxy_facts_via_pdp

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        client = create(config, flavour)
    close_client(client)

    assert caught == []


@pytest.mark.parametrize("flavour", FLAVOURS)
@pytest.mark.parametrize(
    "pdp", ["HTTPS://CloudPDP.API.permit.io:443/v1/", "http://cloudpdp.api.permit.io:7766"]
)
def test_any_address_on_the_cloud_pdps_host_warns(
    config: PermitConfig, pdp: str, flavour: str
) -> None:
    """The address's scheme, port, path and letter case do not matter, only its host."""
    config.pdp = pdp
    config.proxy_facts_via_pdp = True

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        client = create(config, flavour)
    close_client(client)

    assert [(w.category, str(w.message)) for w in caught] == [
        (UserWarning, facts_proxied_to_the_cloud_pdp(pdp))
    ]


@pytest.mark.parametrize("flavour", FLAVOURS)
@pytest.mark.parametrize(
    "pdp",
    [
        "http://localhost:7766/cloudpdp.api.permit.io",
        "https://cloudpdp.api.permit.io.example.com",
        "https://example.com/?pdp=cloudpdp.api.permit.io",
        "cloudpdp.api.permit.io",
        "http://[::1",
    ],
)
def test_an_address_on_another_host_does_not_warn(
    config: PermitConfig, pdp: str, flavour: str
) -> None:
    """Nor does one with no host, or one that cannot be parsed."""
    config.pdp = pdp
    config.proxy_facts_via_pdp = True

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        client = create(config, flavour)
    close_client(client)

    assert caught == []


@pytest.mark.parametrize("flavour", FLAVOURS)
@pytest.mark.parametrize(("action", "shown"), [("always", 2), ("default", 1)])
def test_each_creation_warns_and_the_default_filter_shows_it_once_per_line(
    config: PermitConfig, action: Literal["always", "default"], shown: int, flavour: str
) -> None:
    config.pdp = CLOUD_PDP_URL
    config.proxy_facts_via_pdp = True

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter(action)
        for _ in range(2):
            close_client(create(config, flavour))

    assert len(caught) == shown


@pytest.mark.parametrize("flavour", FLAVOURS)
def test_a_wait_for_sync_client_does_not_warn_again(config: PermitConfig, flavour: str) -> None:
    config.pdp = CLOUD_PDP_URL
    config.proxy_facts_via_pdp = True
    with pytest.warns(UserWarning, match="^proxy_facts_via_pdp is on"):
        client = create(config, flavour)

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        with client.wait_for_sync(timeout=1.0) as waiting:
            assert waiting is not client
    close_client(client)

    assert caught == []


@pytest.mark.parametrize("flavour", FLAVOURS)
def test_a_client_created_by_code_with_no_module_spec_warns_once(
    tmp_path: Path, config: PermitConfig, flavour: str
) -> None:
    """runpy.run_path() runs a file whose globals hold neither ``__spec__`` nor ``__loader__``."""
    config.pdp = CLOUD_PDP_URL
    config.proxy_facts_via_pdp = True
    script = tmp_path / "script.py"
    script.write_text("client = Client(config)\n")
    client_class = Permit if flavour == "async" else SyncPermit

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        namespace = runpy.run_path(
            str(script), init_globals={"Client": client_class, "config": config}
        )
    close_client(namespace["client"])

    assert caught_as_issued(caught) == [
        (UserWarning, facts_proxied_to_the_cloud_pdp(CLOUD_PDP_URL), str(script), 1)
    ]


# A value of this module's globals, which the place a client is created at holds, to attribute
# the warning as warnings.warn would.
GLOBAL_OF_THE_CREATING_MODULE = "a_value_only_this_module_holds_5c1f0e"


@pytest.mark.parametrize("flavour", FLAVOURS)
def test_a_traceback_of_the_warning_as_an_error_shows_no_global_of_the_creating_module(
    config: PermitConfig, flavour: str
) -> None:
    """With warnings as errors, the warning raises from the client's ``__init__``.

    A traceback that shows each frame's values, as loguru's and pytest's can, shows where the
    client was created, not the values of the creating module's globals.
    """
    config.pdp = CLOUD_PDP_URL
    config.proxy_facts_via_pdp = True
    client_class = Permit if flavour == "async" else SyncPermit

    with warnings.catch_warnings():
        warnings.simplefilter("error")
        with pytest.raises(UserWarning) as raised:
            client_class(config)

    shown = "".join(
        traceback.TracebackException.from_exception(raised.value, capture_locals=True).format()
    )
    assert f"_CallSite(filename={__file__!r}, lineno=" in shown
    assert GLOBAL_OF_THE_CREATING_MODULE not in shown


NO_CALLER_SCRIPT = f"""\
import atexit

from permit import Permit, PermitConfig

config = PermitConfig(token="test-token", pdp={CLOUD_PDP_URL!r}, proxy_facts_via_pdp=True)
# At exit, the interpreter calls the class from C, with no Python frame above it.
atexit.register(Permit, config)
"""


def test_a_client_created_with_no_python_caller_warns_where_warnings_warn_would() -> None:
    """C code can create a client with no Python frame above it, as it calls an atexit hook.

    ``warnings.warn`` blames ``<sys>``, line 0, when it has no frame to blame, and so does the
    warning at creation instead of failing.
    """
    env = {
        name: value
        for name, value in os.environ.items()
        if name not in ("PYTHONWARNINGS", "PYTHONDEVMODE")
    }
    env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1])

    result = subprocess.run(
        [sys.executable, "-c", NO_CALLER_SCRIPT],
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert result.stderr.startswith("<sys>:0: UserWarning: proxy_facts_via_pdp is on"), (
        result.stderr
    )


def test_a_subclass_warns_at_the_line_that_created_it(config: PermitConfig) -> None:
    class Subclass(Permit):
        def __init__(self, config: PermitConfig) -> None:
            super().__init__(config)

    config.pdp = CLOUD_PDP_URL
    config.proxy_facts_via_pdp = True

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        line = sys._getframe().f_lineno + 1
        client = Subclass(config)
    close_client(client)

    assert [(w.filename, w.lineno) for w in caught] == [(__file__, line)]


@pytest.mark.parametrize("flavour", FLAVOURS)
@pytest.mark.parametrize("proxy_facts_via_pdp", [True, False], ids=["warns", "does-not-warn"])
def test_finding_the_line_that_created_a_client_leaves_nothing_that_holds_it(
    *, config: PermitConfig, proxy_facts_via_pdp: bool, flavour: str
) -> None:
    """Reference counting alone frees a new client: no frame is left in a reference cycle."""
    config.pdp = CLOUD_PDP_URL
    config.proxy_facts_via_pdp = proxy_facts_via_pdp
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", UserWarning)
        client = create(config, flavour)
    freed = weakref.ref(client)

    gc.disable()
    try:
        del client
        assert freed() is None
    finally:
        gc.enable()


@pytest.mark.parametrize("flavour", FLAVOURS)
def test_facts_through_the_cloud_pdps_host_warn_then_ask_for_a_container_pdp(
    pdp_server: HTTPServer, split_config: PermitConfig, cloud_pdp_url: str, flavour: str
) -> None:
    """At the cloud PDP's address, a 404 with a body counts as the cloud PDP's too."""
    split_config.pdp = cloud_pdp_url
    split_config.proxy_facts_via_pdp = True
    pdp_server.expect_request("/facts/users", method="POST").respond_with_data(
        '{"detail": "Not Found"}', status=404, content_type="application/json"
    )

    with (
        pytest.warns(UserWarning, match="^proxy_facts_via_pdp is on") as caught,
        pytest.raises(PermitApiError) as raised,
    ):
        invoke_permit(split_config, flavour, CASES["users.create"].call)

    assert [str(w.message) for w in caught] == [facts_proxied_to_the_cloud_pdp(cloud_pdp_url)]
    message = container_pdp_only("POST /facts/users", cloud_pdp_url, USE_A_CONTAINER_PDP_FOR_FACTS)
    assert type(raised.value) is PermitApiError
    assert str(raised.value) == message
    assert [sent(request) for request, _ in pdp_server.log] == [CASES["users.create"].request]
