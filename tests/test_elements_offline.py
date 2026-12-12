"""Offline tests for permit.elements (PER-16177, PER-16801).

``login_as()`` logs a user into Permit Elements with the API key. The other 14 methods act as
the user of an Elements login on the access requests and operation approvals of an element,
under ``/v2/elements/{proj}/{env}/config/{element}/...``. They send the user's Elements token,
never the API key, in the ``Authorization`` header.

Every method is called through the async and the blocking client, each closed once the call
returns, and the test checks the request it puts on the wire (method, path, query string,
headers and JSON body) and the model the response parses into. For ``login_as()``, other
tests check that ``repr()`` and ``str()`` of the response leave out the credentials it
carries, and that the API's error response raises the matching ``PermitApiError``. For the
Elements-route methods, other tests check that the token never shows in the SDK's log
records, in the exceptions it raises or on the client, and that the arguments are checked
before anything is sent, on every method; and what an error status, a malformed 2xx answer,
a project context, ``proxy_facts_via_pdp`` and an element key to percent-encode do, which
every method handles in the same shared code, on one method of each collection. A timeout
and the shared connection are checked on every method at once.

Requests are served by a local ``pytest_httpserver``, or by a ``KeepAliveServer`` where the
connections matter, and the API context is pre-populated, so no ``/v2/api-key/scope`` lookup
is needed, except in the test of that lookup.
"""

import asyncio
import inspect
import traceback
from collections.abc import Iterator, Mapping
from concurrent.futures import ThreadPoolExecutor
from typing import Any, NamedTuple
from uuid import UUID

import pydantic
import pytest
from loguru import logger
from pydantic import BaseModel, ValidationError
from pytest_httpserver import HTTPServer
from werkzeug import Request

from permit import Permit
from permit.api.access_requests import ScopeKey
from permit.api.base import BasePermitApi, SimpleHttpClient
from permit.api.elements import (
    ElementsApi,
    ElementsToken,
    EmbeddedLoginRequestOutput,
    UserLoginAsResponse,
)
from permit.api.models import (
    AccessRequestApproved,
    AccessRequestCanceled,
    AccessRequestCreateDetails,
    AccessRequestDenied,
    AccessRequestRead,
    AccessRequestReview,
    AccessRequestReviewDeny,
    AccessRequestUserCreate,
    OperationApprovalApproved,
    OperationApprovalCanceled,
    OperationApprovalCreateDetails,
    OperationApprovalDenied,
    OperationApprovalRead,
    OperationApprovalReview,
    OperationApprovalUserCreate,
    PaginatedResultAccessRequestList,
    PaginatedResultOperationApprovalList,
    RequestStatus,
)
from permit.config import LoggerConfig, PermitConfig
from permit.exceptions import (
    PermitApiDetailedError,
    PermitApiError,
    PermitConnectionError,
    PermitContextError,
    PermitValidationError,
)
from permit.sync import Permit as SyncPermit
from permit.utils.sdk_logger import MIN_SECRET_LENGTH, REDACTED, sdk_logger
from tests.keepalive_server import KeepAliveServer, ServedRequest
from tests.utils import (
    ENVIRONMENT,
    JSON_HEADERS,
    NOT_FOUND,
    ORG,
    PROJECT,
    ApiError,
    Call,
    call,
    error_details,
    offline_config,
    sent,
    sent_headers,
)

FLAVOURS = ["async", "sync"]


async def _invoke_async(config: PermitConfig, target: Call) -> object:
    async with Permit(config) as permit:
        return await getattr(permit.elements, target.path)(*target.args, **target.kwargs)


def invoke(config: PermitConfig, flavour: str, target: Call) -> object:
    """Call ``permit.elements.<target.path>`` on a new async or blocking client, then close it.

    ``flavour`` is "async" for ``permit.Permit`` or "sync" for ``permit.sync.Permit``.
    """
    if flavour == "async":
        return asyncio.run(_invoke_async(config, target))
    with SyncPermit(config) as permit:
        result = getattr(permit.elements, target.path)(*target.args, **target.kwargs)
    assert not inspect.isawaitable(result)
    return result


# --- login_as() ------------------------------------------------------------------------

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


def login_as(
    config: PermitConfig, flavour: str, user: str | UUID, tenant: str | UUID
) -> UserLoginAsResponse:
    """Call ``permit.elements.login_as()`` on a new async or blocking client, then close it."""
    result = invoke(config, flavour, call("login_as", user, tenant))
    assert type(result) is UserLoginAsResponse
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
    assert result.model_dump() == {
        **SECRET_TICKET,
        "error": None,
        "error_code": None,
        "extra": None,
        "content": {"url": SECRET_TICKET["redirect_url"]},
    }


def test_login_ticket_repr_leaves_out_the_credentials() -> None:
    """``EmbeddedLoginRequestOutput``, which ``UserLoginAsResponse`` extends, hides them too."""
    ticket = EmbeddedLoginRequestOutput(**SECRET_TICKET)

    assert SECRET not in repr(ticket)
    assert SECRET not in str(ticket)
    assert ticket.element_bearer_token == SECRET_TICKET["element_bearer_token"]


# --- the Elements-route methods --------------------------------------------------------

# An Elements token as elements_login_as returns it, long enough for the SDK to redact.
TOKEN = "permit_elements_permit_login_9f2c4e7a1b3d5f60"
ELEMENTS = f"/v2/elements/{PROJECT}/{ENVIRONMENT}/config"
# The headers the SDK sets on an Elements-route request: the token, and never the API key.
ELEMENTS_HEADERS: dict[str, str | None] = {
    "Authorization": f"Bearer {TOKEN}",
    "Content-Type": "application/json",
    "X-Wait-Timeout": None,
    "X-Timeout-Policy": None,
}

ACCESS = {"elements_config_key": "approvals", "elements_token": TOKEN}
ACCESS_ROUTE = f"{ELEMENTS}/approvals/access_requests"
APPROVAL = {"elements_config_key": "operations", "elements_token": TOKEN}
APPROVAL_ROUTE = f"{ELEMENTS}/operations/operation_approval"

REQUEST_ID = UUID("6a1b2c3d-0000-4000-8000-00000000b001")
APPROVAL_ID = UUID("6a1b2c3d-0000-4000-8000-00000000b101")
ELEMENT_UUID = UUID("6a1b2c3d-0000-4000-8000-00000000b011")
TENANT_UUID = UUID("6a1b2c3d-0000-4000-8000-00000000b012")
ROLE_UUID = UUID("6a1b2c3d-0000-4000-8000-00000000b013")
RESOURCE_UUID = UUID("6a1b2c3d-0000-4000-8000-00000000b014")
INSTANCE_UUID = UUID("6a1b2c3d-0000-4000-8000-00000000b015")
DEFAULT_PAGE = [("page", "1"), ("per_page", "100")]

TIMESTAMP = "2026-01-01T00:00:00+00:00"
# The API sends the ids in a request without hyphens.
REQUESTER_ID = "6a1b2c3d00004000800000000000b003"
REVIEWER_ID = "6a1b2c3d00004000800000000000b004"
COMMON = {
    "organization_id": "6a1b2c3d000040008000000000000001",
    "project_id": "6a1b2c3d000040008000000000000002",
    "environment_id": "6a1b2c3d000040008000000000000003",
    "created_at": TIMESTAMP,
    "updated_at": TIMESTAMP,
    "requesting_user_id": REQUESTER_ID,
    "reviewed_at": None,
    "reviewer_comment": None,
    "status": "pending",
    "reviewer_user_id": None,
}
REQUESTER = {
    "requesting_user_email": "alice@example.com",
    "requesting_user_first_name": "Alice",
    "requesting_user_last_name": "Smith",
}
REVIEWED = {"reviewed_at": TIMESTAMP, "reviewer_user_id": REVIEWER_ID}

# --- what the API answers with ---------------------------------------------------------

PENDING = {
    **COMMON,
    "access_request_details": {
        "tenant": "6a1b2c3d00004000800000000000b005",
        "resource": "6a1b2c3d00004000800000000000b006",
        "resource_instance": None,
        "role": "6a1b2c3d00004000800000000000b007",
        "element_config_id": "6a1b2c3d00004000800000000000b002",
    },
    "reason": "Joining the audit team",
    "id": REQUEST_ID.hex,
    "type": "access_request",
}
APPROVED = {**PENDING, **REVIEWED, "status": "approved", "reviewer_comment": "Welcome"}
DENIED = {**PENDING, **REVIEWED, "status": "denied", "reviewer_comment": "Ask your manager"}
CANCELED = {**PENDING, "status": "canceled"}
PAGE = {"data": [{**PENDING, **REQUESTER}], "total_count": 1, "page_count": 1}

APPROVAL_PENDING = {
    **COMMON,
    "access_request_details": {
        "tenant": "6a1b2c3d00004000800000000000b105",
        "resource": "6a1b2c3d00004000800000000000b106",
        "resource_instance": "6a1b2c3d00004000800000000000b107",
        "element_config_id": "6a1b2c3d00004000800000000000b102",
    },
    "reason": "Publish the release notes",
    "id": APPROVAL_ID.hex,
    "type": "operation_approval",
}
APPROVAL_APPROVED = {
    **APPROVAL_PENDING,
    **REVIEWED,
    "status": "approved",
    "reviewer_comment": "Go ahead",
}
APPROVAL_DENIED = {
    **APPROVAL_PENDING,
    **REVIEWED,
    "status": "denied",
    "reviewer_comment": "Not this week",
}
APPROVAL_CANCELED = {**APPROVAL_PENDING, "status": "canceled"}
APPROVAL_PAGE = {
    "data": [
        {**APPROVAL_PENDING, **REQUESTER, "resource_key": "document", "resource_instance_key": "x"}
    ],
    "total_count": 1,
    "page_count": 1,
}

# --- what the SDK sends ----------------------------------------------------------------

NEW_REQUEST = {
    "access_request_details": {"tenant": "acme", "role": "auditor"},
    "reason": "Joining the audit team",
}
NEW_APPROVAL = {
    "access_request_details": {
        "tenant": "acme",
        "resource": "document",
        "resource_instance": "readme",
    },
    "reason": "Publish the release notes",
}


class Case(NamedTuple):
    """One SDK call and the one request it must send.

    ``response`` is the JSON the server answers with, which parses into ``model``.
    """

    call: Call
    method: str
    path: str
    query: list[tuple[str, str]]
    body: Any
    response: dict[str, Any]
    model: type[BaseModel]

    @property
    def request(self) -> dict[str, Any]:
        """The request, as ``tests.utils.sent()`` shows it."""
        return {"method": self.method, "path": self.path, "query": self.query, "body": self.body}


CASES = {
    "list_access_requests": Case(
        call("list_access_requests", **ACCESS),
        "GET",
        ACCESS_ROUTE,
        DEFAULT_PAGE,
        None,
        PAGE,
        PaginatedResultAccessRequestList,
    ),
    "list_access_requests-every-filter": Case(
        call(
            "list_access_requests",
            **ACCESS,
            status=RequestStatus.pending,
            tenant="acme",
            role="auditor",
            resource="document",
            resource_instance="readme",
            page=2,
            per_page=10,
        ),
        "GET",
        ACCESS_ROUTE,
        [
            ("page", "2"),
            ("per_page", "10"),
            ("resource", "document"),
            ("resource_instance_id", "readme"),
            ("role", "auditor"),
            ("status", "pending"),
            ("tenant", "acme"),
        ],
        None,
        PAGE,
        PaginatedResultAccessRequestList,
    ),
    "list_access_requests-by-id": Case(
        call(
            "list_access_requests",
            elements_config_key=ELEMENT_UUID,
            elements_token=TOKEN,
            tenant=TENANT_UUID,
            role=ROLE_UUID,
            resource=RESOURCE_UUID,
            resource_instance=INSTANCE_UUID,
        ),
        "GET",
        f"{ELEMENTS}/{ELEMENT_UUID}/access_requests",
        [
            *DEFAULT_PAGE,
            ("resource", str(RESOURCE_UUID)),
            ("resource_instance_id", str(INSTANCE_UUID)),
            ("role", str(ROLE_UUID)),
            ("tenant", str(TENANT_UUID)),
        ],
        None,
        {"data": [], "total_count": 0},
        PaginatedResultAccessRequestList,
    ),
    "get_access_request": Case(
        call("get_access_request", REQUEST_ID, **ACCESS),
        "GET",
        f"{ACCESS_ROUTE}/{REQUEST_ID}",
        [],
        None,
        PENDING,
        AccessRequestRead,
    ),
    # An id in any form a UUID takes is sent in its canonical form.
    "get_access_request-id-as-text": Case(
        call("get_access_request", REQUEST_ID.hex.upper(), **ACCESS),
        "GET",
        f"{ACCESS_ROUTE}/{REQUEST_ID}",
        [],
        None,
        PENDING,
        AccessRequestRead,
    ),
    "create_access_request": Case(
        call(
            "create_access_request",
            AccessRequestUserCreate(
                access_request_details=AccessRequestCreateDetails(tenant="acme", role="auditor"),
                reason="Joining the audit team",
            ),
            **ACCESS,
        ),
        "POST",
        ACCESS_ROUTE,
        [],
        NEW_REQUEST,
        PENDING,
        AccessRequestRead,
    ),
    "create_access_request-dict": Case(
        call("create_access_request", NEW_REQUEST, **ACCESS),
        "POST",
        ACCESS_ROUTE,
        [],
        NEW_REQUEST,
        PENDING,
        AccessRequestRead,
    ),
    "approve_access_request": Case(
        call(
            "approve_access_request",
            REQUEST_ID,
            AccessRequestReview(reviewer_comment="Welcome"),
            **ACCESS,
        ),
        "PUT",
        f"{ACCESS_ROUTE}/{REQUEST_ID}/approve",
        [],
        {"reviewer_comment": "Welcome"},
        APPROVED,
        AccessRequestApproved,
    ),
    "approve_access_request-no-comment": Case(
        call("approve_access_request", REQUEST_ID, {}, **ACCESS),
        "PUT",
        f"{ACCESS_ROUTE}/{REQUEST_ID}/approve",
        [],
        {},
        {**APPROVED, "reviewer_comment": None},
        AccessRequestApproved,
    ),
    "deny_access_request": Case(
        call(
            "deny_access_request",
            REQUEST_ID,
            AccessRequestReviewDeny(reviewer_comment="Ask your manager"),
            **ACCESS,
        ),
        "PUT",
        f"{ACCESS_ROUTE}/{REQUEST_ID}/deny",
        [],
        {"reviewer_comment": "Ask your manager"},
        DENIED,
        AccessRequestDenied,
    ),
    "cancel_access_request": Case(
        call("cancel_access_request", REQUEST_ID, **ACCESS),
        "PUT",
        f"{ACCESS_ROUTE}/{REQUEST_ID}/cancel",
        [],
        None,
        CANCELED,
        AccessRequestCanceled,
    ),
    "update_access_request_reviewer": Case(
        call(
            "update_access_request_reviewer",
            REQUEST_ID,
            AccessRequestReview(role="viewer", reviewer_comment="Viewer is enough"),
            **ACCESS,
        ),
        "PATCH",
        f"{ACCESS_ROUTE}/{REQUEST_ID}/reviewer",
        [],
        {"role": "viewer", "reviewer_comment": "Viewer is enough"},
        {**PENDING, "reviewer_comment": "Viewer is enough"},
        AccessRequestRead,
    ),
    # Only the fields set are sent.
    "update_access_request_reviewer-comment-only": Case(
        call("update_access_request_reviewer", REQUEST_ID, {"reviewer_comment": "Later"}, **ACCESS),
        "PATCH",
        f"{ACCESS_ROUTE}/{REQUEST_ID}/reviewer",
        [],
        {"reviewer_comment": "Later"},
        {**PENDING, "reviewer_comment": "Later"},
        AccessRequestRead,
    ),
    "list_operation_approvals": Case(
        call("list_operation_approvals", **APPROVAL),
        "GET",
        APPROVAL_ROUTE,
        DEFAULT_PAGE,
        None,
        APPROVAL_PAGE,
        PaginatedResultOperationApprovalList,
    ),
    # The operation-approval route names its instance filter "resource_instance".
    "list_operation_approvals-every-filter": Case(
        call(
            "list_operation_approvals",
            **APPROVAL,
            status=RequestStatus.approved,
            resource="document",
            resource_instance="readme",
            page=3,
            per_page=5,
        ),
        "GET",
        APPROVAL_ROUTE,
        [
            ("page", "3"),
            ("per_page", "5"),
            ("resource", "document"),
            ("resource_instance", "readme"),
            ("status", "approved"),
        ],
        None,
        APPROVAL_PAGE,
        PaginatedResultOperationApprovalList,
    ),
    "list_operation_approvals-by-id": Case(
        call(
            "list_operation_approvals",
            elements_config_key=ELEMENT_UUID,
            elements_token=TOKEN,
            resource=RESOURCE_UUID,
            resource_instance=INSTANCE_UUID,
        ),
        "GET",
        f"{ELEMENTS}/{ELEMENT_UUID}/operation_approval",
        [
            *DEFAULT_PAGE,
            ("resource", str(RESOURCE_UUID)),
            ("resource_instance", str(INSTANCE_UUID)),
        ],
        None,
        {"data": [], "total_count": 0},
        PaginatedResultOperationApprovalList,
    ),
    "get_operation_approval": Case(
        call("get_operation_approval", APPROVAL_ID, **APPROVAL),
        "GET",
        f"{APPROVAL_ROUTE}/{APPROVAL_ID}",
        [],
        None,
        APPROVAL_PENDING,
        OperationApprovalRead,
    ),
    "create_operation_approval": Case(
        call(
            "create_operation_approval",
            OperationApprovalUserCreate(
                access_request_details=OperationApprovalCreateDetails(
                    tenant="acme", resource="document", resource_instance="readme"
                ),
                reason="Publish the release notes",
            ),
            **APPROVAL,
        ),
        "POST",
        APPROVAL_ROUTE,
        [],
        NEW_APPROVAL,
        APPROVAL_PENDING,
        OperationApprovalRead,
    ),
    "create_operation_approval-no-instance": Case(
        call(
            "create_operation_approval",
            {"access_request_details": {"tenant": "acme", "resource": "document"}},
            **APPROVAL,
        ),
        "POST",
        APPROVAL_ROUTE,
        [],
        {"access_request_details": {"tenant": "acme", "resource": "document"}},
        APPROVAL_PENDING,
        OperationApprovalRead,
    ),
    "approve_operation_approval": Case(
        call(
            "approve_operation_approval",
            APPROVAL_ID,
            OperationApprovalReview(reviewer_comment="Go ahead"),
            **APPROVAL,
        ),
        "PUT",
        f"{APPROVAL_ROUTE}/{APPROVAL_ID}/approve",
        [],
        {"reviewer_comment": "Go ahead"},
        APPROVAL_APPROVED,
        OperationApprovalApproved,
    ),
    "approve_operation_approval-no-comment": Case(
        call("approve_operation_approval", APPROVAL_ID, {}, **APPROVAL),
        "PUT",
        f"{APPROVAL_ROUTE}/{APPROVAL_ID}/approve",
        [],
        {},
        {**APPROVAL_APPROVED, "reviewer_comment": None},
        OperationApprovalApproved,
    ),
    "deny_operation_approval": Case(
        call(
            "deny_operation_approval",
            APPROVAL_ID,
            {"reviewer_comment": "Not this week"},
            **APPROVAL,
        ),
        "PUT",
        f"{APPROVAL_ROUTE}/{APPROVAL_ID}/deny",
        [],
        {"reviewer_comment": "Not this week"},
        APPROVAL_DENIED,
        OperationApprovalDenied,
    ),
    "cancel_operation_approval": Case(
        call("cancel_operation_approval", APPROVAL_ID, **APPROVAL),
        "PUT",
        f"{APPROVAL_ROUTE}/{APPROVAL_ID}/cancel",
        [],
        None,
        APPROVAL_CANCELED,
        OperationApprovalCanceled,
    ),
    "update_operation_approval_reviewer": Case(
        call(
            "update_operation_approval_reviewer",
            APPROVAL_ID,
            {"reviewer_comment": "Checking with the owner"},
            **APPROVAL,
        ),
        "PATCH",
        f"{APPROVAL_ROUTE}/{APPROVAL_ID}/reviewer",
        [],
        {"reviewer_comment": "Checking with the owner"},
        {**APPROVAL_PENDING, "reviewer_comment": "Checking with the owner"},
        OperationApprovalRead,
    ),
}

# The case named after each method, for the tests that need one call per method.
BASIC_CASES = {name: case for name, case in CASES.items() if name == case.call.path}
# One method of each collection, a GET and a PUT, for the tests of what every method does in
# the same shared code: the route of the element, and the request and its answer.
SHARED_PATH_CASES = {
    name: BASIC_CASES[name] for name in ("list_access_requests", "approve_operation_approval")
}


def respond(server: HTTPServer, case: Case) -> None:
    """Make ``server`` answer the request of ``case`` with the case's response."""
    server.expect_request(case.path, method=case.method).respond_with_json(case.response)


def authorizations(request: Request) -> list[str]:
    """Every ``Authorization`` header the request carries."""
    return request.headers.getlist("Authorization")


def test_every_public_method_has_a_case() -> None:
    public = {
        name
        for name, value in vars(ElementsApi).items()
        if not name.startswith("_") and callable(value) and name != "login_as"
    }

    assert {case.call.path for case in CASES.values()} == public
    assert set(BASIC_CASES) == public
    assert len(public) == 14


@pytest.mark.parametrize("flavour", FLAVOURS)
@pytest.mark.parametrize("case", CASES.values(), ids=CASES.keys())
def test_request_and_response(
    httpserver: HTTPServer, config: PermitConfig, case: Case, flavour: str
) -> None:
    """The request carries the user's token as its one credential, and never the API key."""
    respond(httpserver, case)

    result = invoke(config, flavour, case.call)

    assert [sent(request) for request, _ in httpserver.log] == [case.request]
    assert [sent_headers(request) for request, _ in httpserver.log] == [ELEMENTS_HEADERS]
    assert [authorizations(request) for request, _ in httpserver.log] == [[f"Bearer {TOKEN}"]]
    assert type(result) is case.model
    assert result == case.model.model_validate(case.response)


# Every character a key may hold: "|", which is percent-encoded, and "@", "+" and ".".
ENCODED_KEY = "ops|eu+1@acme.io"
ENCODED_SEGMENT = "ops%7Ceu+1@acme.io"


@pytest.mark.parametrize("flavour", FLAVOURS)
@pytest.mark.parametrize("case", SHARED_PATH_CASES.values(), ids=SHARED_PATH_CASES.keys())
def test_the_element_key_is_sent_percent_encoded(
    httpserver: HTTPServer, config: PermitConfig, case: Case, flavour: str
) -> None:
    kwargs = {**case.call.kwargs, "elements_config_key": ENCODED_KEY}
    element = case.call.kwargs["elements_config_key"]
    path = case.path.replace(f"/config/{element}/", f"/config/{ENCODED_KEY}/")
    httpserver.expect_request(path, method=case.method).respond_with_json(case.response)

    invoke(config, flavour, call(case.call.path, *case.call.args, **kwargs))

    [(request, _)] = httpserver.log
    raw_path = request.environ["RAW_URI"].partition("?")[0]
    assert raw_path == case.path.replace(f"/config/{element}/", f"/config/{ENCODED_SEGMENT}/")


@pytest.mark.parametrize("flavour", FLAVOURS)
def test_an_answer_with_a_field_the_sdk_does_not_know_is_read(
    httpserver: HTTPServer, config: PermitConfig, flavour: str
) -> None:
    case = CASES["get_operation_approval"]
    httpserver.expect_request(case.path, method=case.method).respond_with_json(
        {**APPROVAL_PENDING, "expires_at": TIMESTAMP}
    )

    result = invoke(config, flavour, case.call)

    assert isinstance(result, OperationApprovalRead)
    assert result.id == APPROVAL_ID
    assert result.model_dump()["expires_at"] == TIMESTAMP


# The scope the API key's lookup answers with.
ORG_UUID = "6a1b2c3d-0000-4000-8000-0000000000a1"
PROJECT_UUID = "6a1b2c3d-0000-4000-8000-0000000000a2"
ENV_UUID = "6a1b2c3d-0000-4000-8000-0000000000a3"


@pytest.mark.parametrize("flavour", FLAVOURS)
def test_the_api_key_only_looks_up_the_environment(httpserver: HTTPServer, flavour: str) -> None:
    """Without a resolved context, the SDK asks the API key's scope for the environment.

    That lookup is the one request that carries the API key; the Elements route then gets
    the user's token alone.
    """
    url = httpserver.url_for("").rstrip("/")
    config = PermitConfig(token="test-api-key-0123456789", api_url=url, pdp=url)
    httpserver.expect_request("/v2/api-key/scope", method="GET").respond_with_json(
        {"organization_id": ORG_UUID, "project_id": PROJECT_UUID, "environment_id": ENV_UUID}
    )
    route = f"/v2/elements/{PROJECT_UUID}/{ENV_UUID}/config/approvals/access_requests"
    httpserver.expect_request(route, method="GET").respond_with_json(PAGE)

    invoke(config, flavour, call("list_access_requests", **ACCESS))

    assert [(request.path, authorizations(request)) for request, _ in httpserver.log] == [
        ("/v2/api-key/scope", ["Bearer test-api-key-0123456789"]),
        (route, [f"Bearer {TOKEN}"]),
    ]


# --- API errors ------------------------------------------------------------------------

# The API's 401 for a token that is not a valid login: not the ErrorDetails of its other
# errors, so the SDK raises its base error.
NOT_A_LOGIN = ApiError(401, {"detail": "Invalid credentials"}, PermitApiError)
REFUSED = ApiError(
    403,
    error_details("FORBIDDEN_ACCESS", "You don't have permission to approve this request"),
    PermitApiDetailedError,
)
NO_ROLE = ApiError(
    422,
    {
        "detail": [
            {
                "loc": ["body", "access_request_details", "role"],
                "msg": "Field required",
                "type": "missing",
            }
        ]
    },
    PermitValidationError,
)

ERROR_CASES = {
    **{f"{name}-401": (case, NOT_A_LOGIN) for name, case in SHARED_PATH_CASES.items()},
    **{f"{name}-403": (case, REFUSED) for name, case in SHARED_PATH_CASES.items()},
    **{f"{name}-404": (case, NOT_FOUND) for name, case in SHARED_PATH_CASES.items()},
    "create_access_request-422": (CASES["create_access_request"], NO_ROLE),
    "create_operation_approval-422": (CASES["create_operation_approval"], NO_ROLE),
}


@pytest.mark.parametrize("flavour", FLAVOURS)
@pytest.mark.parametrize(("case", "error"), ERROR_CASES.values(), ids=ERROR_CASES.keys())
def test_an_api_error_raises_the_matching_permit_api_error(
    httpserver: HTTPServer, config: PermitConfig, case: Case, error: ApiError, flavour: str
) -> None:
    httpserver.expect_request(case.path, method=case.method).respond_with_json(
        error.body, status=error.status
    )

    with pytest.raises(PermitApiError) as raised:
        invoke(config, flavour, case.call)

    assert type(raised.value) is error.raises
    assert raised.value.status_code == error.status
    assert raised.value.details == error.body
    assert [sent(request) for request, _ in httpserver.log] == [case.request]


@pytest.mark.parametrize("flavour", FLAVOURS)
@pytest.mark.parametrize("case", SHARED_PATH_CASES.values(), ids=SHARED_PATH_CASES.keys())
def test_a_server_error_raises_a_permit_api_error(
    httpserver: HTTPServer, config: PermitConfig, case: Case, flavour: str
) -> None:
    """A 500 with the plain-text body a server sends for an unhandled error."""
    httpserver.expect_request(case.path, method=case.method).respond_with_data(
        "Internal Server Error", status=500, content_type="text/plain"
    )

    with pytest.raises(PermitApiError) as raised:
        invoke(config, flavour, case.call)

    assert type(raised.value) is PermitApiError
    assert raised.value.status_code == 500
    assert raised.value.details == {"details": "Internal Server Error"}


# --- malformed 2xx answers -------------------------------------------------------------


@pytest.mark.parametrize("flavour", FLAVOURS)
@pytest.mark.parametrize("case", SHARED_PATH_CASES.values(), ids=SHARED_PATH_CASES.keys())
def test_a_2xx_answer_that_is_not_the_model_raises(
    httpserver: HTTPServer, config: PermitConfig, case: Case, flavour: str
) -> None:
    httpserver.expect_request(case.path, method=case.method).respond_with_json({"id": "x"})

    with pytest.raises(ValidationError):
        invoke(config, flavour, case.call)


@pytest.mark.parametrize("flavour", FLAVOURS)
@pytest.mark.parametrize("case", SHARED_PATH_CASES.values(), ids=SHARED_PATH_CASES.keys())
def test_a_2xx_answer_labelled_json_that_is_not_json_raises(
    httpserver: HTTPServer, config: PermitConfig, case: Case, flavour: str
) -> None:
    httpserver.expect_request(case.path, method=case.method).respond_with_data(
        '{"data": [', content_type="application/json"
    )

    with pytest.raises(PermitApiError) as raised:
        invoke(config, flavour, case.call)

    assert raised.value.status_code == 200
    assert raised.value.details == {"details": '{"data": ['}


@pytest.mark.parametrize("flavour", FLAVOURS)
@pytest.mark.parametrize("case", SHARED_PATH_CASES.values(), ids=SHARED_PATH_CASES.keys())
def test_a_2xx_answer_that_is_not_labelled_json_raises(
    httpserver: HTTPServer, config: PermitConfig, case: Case, flavour: str
) -> None:
    """Such as a proxy's sign-in page."""
    httpserver.expect_request(case.path, method=case.method).respond_with_data(
        "<html>Sign in</html>", content_type="text/html"
    )

    with pytest.raises(PermitConnectionError):
        invoke(config, flavour, case.call)


# --- timeouts --------------------------------------------------------------------------

TIMEOUT = 1
# Long past the timeout: the client's timeout, not the server, ends each request.
SERVER_DELAY = 8.0


@pytest.fixture
def stalling_server() -> Iterator[KeepAliveServer]:
    """A server that answers every Elements route, but only long after ``TIMEOUT``."""
    with KeepAliveServer() as server:
        for case in BASIC_CASES.values():
            server.respond(case.path, case.response, delay=SERVER_DELAY)
        yield server


def stalling_config(server: KeepAliveServer) -> PermitConfig:
    offline = offline_config(server.url)
    return PermitConfig(
        token=offline.token,
        api_url=offline.api_url,
        pdp=offline.pdp,
        api_context=offline.api_context,
        api_timeout=TIMEOUT,
    )


async def _call_all_async(config: PermitConfig) -> list[BaseException]:
    async with Permit(config) as permit:
        calls = [
            getattr(permit.elements, case.call.path)(*case.call.args, **case.call.kwargs)
            for case in BASIC_CASES.values()
        ]
        results = await asyncio.gather(*calls, return_exceptions=True)
    return [result for result in results if isinstance(result, BaseException)]


def _call_all_sync(config: PermitConfig) -> list[BaseException]:
    def one(permit: SyncPermit, case: Case) -> BaseException | None:
        try:
            getattr(permit.elements, case.call.path)(*case.call.args, **case.call.kwargs)
        except Exception as error:
            return error
        return None

    with SyncPermit(config) as permit, ThreadPoolExecutor(len(BASIC_CASES)) as pool:
        results = list(pool.map(lambda case: one(permit, case), BASIC_CASES.values()))
    return [result for result in results if result is not None]


@pytest.mark.parametrize("flavour", FLAVOURS)
def test_a_request_past_api_timeout_raises_a_permit_connection_error(
    stalling_server: KeepAliveServer, flavour: str
) -> None:
    """Every method at once, so the timeouts run out together."""
    config = stalling_config(stalling_server)

    errors = asyncio.run(_call_all_async(config)) if flavour == "async" else _call_all_sync(config)

    assert len(errors) == len(BASIC_CASES)
    for error in errors:
        assert isinstance(error, PermitConnectionError)
        assert isinstance(error, asyncio.TimeoutError)
        assert f"timed out after {TIMEOUT} s" in str(error)
        assert "/v2/elements/" in str(error)
        assert TOKEN not in "".join(traceback.format_exception(error))
    assert sorted((r.method, r.path) for r in stalling_server.requests) == sorted(
        (case.method, case.path) for case in BASIC_CASES.values()
    )


# --- the token never shows -------------------------------------------------------------


@pytest.fixture
def debug_records() -> Iterator[list[str]]:
    """Every record the SDK logs, from DEBUG up, the SDK's log settings put back after."""
    saved = vars(sdk_logger).copy()
    records: list[str] = []
    sink_id = logger.add(records.append, level="DEBUG", format="{message}")
    yield records
    logger.remove(sink_id)
    vars(sdk_logger).update(saved)
    # A client created with logging on turns loguru's switch for the package back on when an
    # earlier one turned it off; the SDK's settings above say it is off again.
    if saved["_disabled_package"]:
        logger.disable("permit")


def debug_config(httpserver: HTTPServer) -> PermitConfig:
    offline = offline_config(httpserver.url_for("").rstrip("/"))
    return PermitConfig(
        token=offline.token,
        api_url=offline.api_url,
        pdp=offline.pdp,
        api_context=offline.api_context,
        log=LoggerConfig(enable=True, level="debug"),
    )


def shown(error: BaseException) -> str:
    """Everything an application could print of ``error``."""
    text = "".join(traceback.format_exception(error)) + repr(error) + str(error)
    if isinstance(error, PermitApiError):
        text += repr(error.details) + repr(error.response.request_info)
    return text


@pytest.mark.parametrize("flavour", FLAVOURS)
@pytest.mark.parametrize("case", BASIC_CASES.values(), ids=BASIC_CASES.keys())
def test_the_token_is_not_logged_nor_in_the_error_of_a_refused_call(
    *,
    httpserver: HTTPServer,
    debug_records: list[str],
    case: Case,
    flavour: str,
) -> None:
    """The worst case: the API's 401 echoes the ``Authorization`` header back."""
    httpserver.expect_request(case.path, method=case.method).respond_with_json(
        {"detail": f"Invalid credentials: Bearer {TOKEN}"}, status=401
    )

    with pytest.raises(PermitApiError) as raised:
        invoke(debug_config(httpserver), flavour, case.call)

    assert raised.value.details == {"detail": f"Invalid credentials: Bearer {REDACTED}"}
    assert TOKEN not in shown(raised.value)
    assert any(f"{case.method} {case.path}" in record for record in debug_records)
    assert [record for record in debug_records if TOKEN in record] == []
    # Registered for the call only: the SDK's registered secrets do not grow per call.
    assert sdk_logger.scrub(TOKEN) == TOKEN


@pytest.mark.parametrize("flavour", FLAVOURS)
def test_a_token_of_the_shortest_length_taken_is_sent_and_redacted(
    httpserver: HTTPServer, debug_records: list[str], flavour: str
) -> None:
    """``MIN_SECRET_LENGTH`` characters: the SDK redacts every token it sends."""
    shortest = TOKEN[-MIN_SECRET_LENGTH:]
    case = CASES["cancel_access_request"]
    httpserver.expect_request(case.path, method=case.method).respond_with_json(
        {"detail": f"Invalid credentials: Bearer {shortest}"}, status=401
    )

    with pytest.raises(PermitApiError) as raised:
        invoke(debug_config(httpserver), flavour, with_kwargs(case, elements_token=shortest))

    assert [authorizations(request) for request, _ in httpserver.log] == [[f"Bearer {shortest}"]]
    assert raised.value.details == {"detail": f"Invalid credentials: Bearer {REDACTED}"}
    assert shortest not in shown(raised.value)
    assert [record for record in debug_records if shortest in record] == []


@pytest.mark.parametrize("flavour", FLAVOURS)
def test_the_token_is_not_logged_nor_in_the_error_of_an_unreadable_answer(
    httpserver: HTTPServer, debug_records: list[str], flavour: str
) -> None:
    """The SDK logs the body of a 2xx answer it cannot read at ERROR, and raises it."""
    case = CASES["create_operation_approval"]
    httpserver.expect_request(case.path, method=case.method).respond_with_data(
        f'{{"token": "{TOKEN}"', content_type="application/json"
    )

    with pytest.raises(PermitApiError) as raised:
        invoke(debug_config(httpserver), flavour, case.call)

    assert TOKEN not in shown(raised.value)
    assert REDACTED in str(raised.value)
    assert any(REDACTED in record for record in debug_records)
    assert [record for record in debug_records if TOKEN in record] == []


def held_by(elements: BasePermitApi) -> list[object]:
    """``permit.elements`` and what it holds: its config, sessions and HTTP clients."""
    held: list[object] = [elements, *vars(elements).values()]
    return held + [vars(value) for value in held if isinstance(value, SimpleHttpClient)]


async def _held_after_async(config: PermitConfig, target: Call) -> list[object]:
    async with Permit(config) as permit:
        await getattr(permit.elements, target.path)(*target.args, **target.kwargs)
        return held_by(permit.elements)


@pytest.mark.parametrize("flavour", FLAVOURS)
def test_the_client_keeps_no_token(
    httpserver: HTTPServer, config: PermitConfig, flavour: str
) -> None:
    case = CASES["approve_access_request"]
    respond(httpserver, case)

    if flavour == "async":
        held = asyncio.run(_held_after_async(config, case.call))
    else:
        with SyncPermit(config) as permit:
            getattr(permit.elements, case.call.path)(*case.call.args, **case.call.kwargs)
            held = held_by(permit.elements)

    assert [sent_headers(request) for request, _ in httpserver.log] == [ELEMENTS_HEADERS]
    for value in held:
        assert TOKEN not in repr(value)
        assert TOKEN not in repr(getattr(value, "__dict__", None))


@pytest.mark.parametrize("flavour", FLAVOURS)
@pytest.mark.parametrize(
    "target",
    [
        call("get_access_request", "not-a-uuid", **ACCESS),
        call(
            "approve_operation_approval",
            APPROVAL_ID,
            {},
            **{**APPROVAL, "elements_config_key": "a/b"},
        ),
        call("list_operation_approvals", **{**APPROVAL, "elements_token": f"{TOKEN} x"}),
        call("cancel_access_request", REQUEST_ID, **{**ACCESS, "elements_token": f"{TOKEN}\n"}),
    ],
    ids=["bad-id", "bad-element", "token-with-a-space", "token-with-a-newline"],
)
def test_a_refused_argument_does_not_show_the_token(
    httpserver: HTTPServer, config: PermitConfig, target: Call, flavour: str
) -> None:
    with pytest.raises(ValidationError) as raised:
        invoke(config, flavour, target)

    assert TOKEN not in shown(raised.value)
    assert httpserver.log == []


# --- what is checked before a request is sent ------------------------------------------


@pytest.mark.parametrize("flavour", FLAVOURS)
@pytest.mark.parametrize("case", SHARED_PATH_CASES.values(), ids=SHARED_PATH_CASES.keys())
def test_a_project_context_is_refused_before_sending(
    httpserver: HTTPServer, config: PermitConfig, case: Case, flavour: str
) -> None:
    """The path names the environment, so the context must be one."""
    config.api_context._save_api_key_accessible_scope(org=ORG, project=PROJECT)
    config.api_context.set_project_level_context(ORG, PROJECT)

    with pytest.raises(PermitContextError):
        invoke(config, flavour, case.call)

    assert httpserver.log == []


def with_kwargs(case: Case, **changes: Any) -> Call:
    """The call of ``case`` with ``changes`` to its keyword arguments."""
    kwargs = {**case.call.kwargs, **changes}
    return call(case.call.path, *case.call.args, **kwargs)


def without(case: Case, missing: str) -> Call:
    """The call of ``case`` without the keyword argument ``missing``."""
    kwargs = {name: value for name, value in case.call.kwargs.items() if name != missing}
    return call(case.call.path, *case.call.args, **kwargs)


def positional_scope(case: Case) -> Call:
    """The call of ``case`` with the element and the token passed by position."""
    scope = [case.call.kwargs["elements_config_key"], case.call.kwargs["elements_token"]]
    kwargs = {
        name: value
        for name, value in case.call.kwargs.items()
        if name not in ("elements_config_key", "elements_token")
    }
    return call(case.call.path, *case.call.args, *scope, **kwargs)


# Values a token cannot hold: an HTTP header value would split, or carry nothing, or the SDK
# would not redact it. Each but the empty one is as long as a token, or one character short.
NOT_A_TOKEN = {
    "empty": "",
    "one-character-short": TOKEN[: MIN_SECRET_LENGTH - 1],
    "space": f"{TOKEN} x",
    "newline-at-end": f"{TOKEN}\n",
    "carriage-return": f"{TOKEN}\rx",
    "tab": f"{TOKEN}\tx",
    "non-ascii": f"{TOKEN}ö",
}

INVALID_INPUTS = {
    **{f"{name}-scope-by-position": positional_scope(case) for name, case in BASIC_CASES.items()},
    **{
        f"{name}-no-{missing}": without(case, missing)
        for name, case in BASIC_CASES.items()
        for missing in ("elements_config_key", "elements_token")
    },
    **{
        f"{name}-element-traversal": with_kwargs(case, elements_config_key="a/../b")
        for name, case in BASIC_CASES.items()
    },
    **{
        f"{name}-token-with-a-space": with_kwargs(case, elements_token=f"{TOKEN} x")
        for name, case in BASIC_CASES.items()
    },
    **{
        f"approve_access_request-token-{label}": with_kwargs(
            BASIC_CASES["approve_access_request"], elements_token=value
        )
        for label, value in NOT_A_TOKEN.items()
    },
    "list_access_requests-unknown-status": with_kwargs(
        BASIC_CASES["list_access_requests"], status="expired"
    ),
    "list_operation_approvals-unknown-status": with_kwargs(
        BASIC_CASES["list_operation_approvals"], status="expired"
    ),
    "get_access_request-id-not-a-uuid": call("get_access_request", "latest", **ACCESS),
    "approve_access_request-id-with-a-path": call(
        "approve_access_request", "../../users", {}, **ACCESS
    ),
    "deny_access_request-id-not-a-uuid": call("deny_access_request", "42", {}, **ACCESS),
    "cancel_access_request-id-not-a-uuid": call("cancel_access_request", "x", **ACCESS),
    "update_access_request_reviewer-id-not-a-uuid": call(
        "update_access_request_reviewer", "x", {}, **ACCESS
    ),
    "get_operation_approval-id-not-a-uuid": call("get_operation_approval", "x", **APPROVAL),
    "approve_operation_approval-id-with-a-path": call(
        "approve_operation_approval", "../x", {}, **APPROVAL
    ),
    "deny_operation_approval-id-not-a-uuid": call("deny_operation_approval", "x", {}, **APPROVAL),
    "cancel_operation_approval-id-not-a-uuid": call("cancel_operation_approval", "x", **APPROVAL),
    "update_operation_approval_reviewer-id-not-a-uuid": call(
        "update_operation_approval_reviewer", "x", {}, **APPROVAL
    ),
    "create_access_request-no-role": call(
        "create_access_request", {"access_request_details": {"tenant": "acme"}}, **ACCESS
    ),
    "create_operation_approval-no-resource": call(
        "create_operation_approval", {"access_request_details": {"tenant": "acme"}}, **APPROVAL
    ),
}


@pytest.mark.parametrize("flavour", FLAVOURS)
@pytest.mark.parametrize("target", INVALID_INPUTS.values(), ids=INVALID_INPUTS.keys())
def test_an_invalid_argument_is_rejected_before_sending(
    httpserver: HTTPServer, config: PermitConfig, target: Call, flavour: str
) -> None:
    with pytest.raises(ValidationError):
        invoke(config, flavour, target)

    assert httpserver.log == []


# ScopeKey and ElementsToken are documented types, so an application may use them in a model or
# a validated function of its own, which matches patterns with pydantic's default engine.
NOT_A_SCOPE_KEY = {
    "empty": "",
    "dot": ".",
    "two-dots": "..",
    "traversal": "a/../b",
    "newline-at-end": "element\n",
    "space": "an element",
}
NOT_A_SCOPE = {
    **{f"element-{label}": (value, TOKEN) for label, value in NOT_A_SCOPE_KEY.items()},
    **{f"token-{label}": ("element", value) for label, value in NOT_A_TOKEN.items()},
}


def _consumers_of_the_argument_types() -> list[Any]:
    """A model and a validated function of an application's, with pydantic's default settings."""

    class Request(BaseModel):
        element: ScopeKey
        token: ElementsToken

    @pydantic.validate_call
    def handle(element: ScopeKey, token: ElementsToken) -> tuple[object, object]:
        return element, token

    return [lambda element, token: Request(element=element, token=token), handle]


def test_an_application_takes_the_argument_types_in_its_own_model_and_function() -> None:
    element_id = UUID("6a1b2c3d-0000-4000-8000-0000000000a1")
    request, handle = _consumers_of_the_argument_types()

    assert request("element-1", TOKEN).model_dump() == {"element": "element-1", "token": TOKEN}
    assert handle(element_id, TOKEN) == (element_id, TOKEN)


@pytest.mark.parametrize(("element", "token"), NOT_A_SCOPE.values(), ids=NOT_A_SCOPE.keys())
def test_an_application_model_and_function_refuse_what_the_sdk_refuses(
    element: str, token: str
) -> None:
    for consume in _consumers_of_the_argument_types():
        with pytest.raises(ValidationError):
            consume(element, token)


# --- where the requests go -------------------------------------------------------------


@pytest.mark.parametrize("flavour", FLAVOURS)
@pytest.mark.parametrize("case", SHARED_PATH_CASES.values(), ids=SHARED_PATH_CASES.keys())
def test_proxy_facts_via_pdp_leaves_the_request_on_the_api(
    *, httpserver: HTTPServer, httpserver_ipv4: HTTPServer, case: Case, flavour: str
) -> None:
    """Without the wait-for-sync headers, which only facts writes take."""
    offline = offline_config(httpserver.url_for("").rstrip("/"))
    config = PermitConfig(
        token=offline.token,
        api_url=offline.api_url,
        pdp=httpserver_ipv4.url_for("").rstrip("/"),
        api_context=offline.api_context,
        proxy_facts_via_pdp=True,
        facts_sync_timeout=2.5,
        facts_sync_timeout_policy="fail",
    )
    respond(httpserver, case)

    invoke(config, flavour, case.call)

    assert [sent(request) for request, _ in httpserver.log] == [case.request]
    assert [sent_headers(request) for request, _ in httpserver.log] == [ELEMENTS_HEADERS]
    assert httpserver_ipv4.log == []


def authorization(request: ServedRequest) -> str | None:
    return next(
        (value for name, value in request.headers.items() if name.lower() == "authorization"),
        None,
    )


@pytest.mark.parametrize(
    "client_class", [pytest.param(Permit, id="async"), pytest.param(SyncPermit, id="sync")]
)
async def test_the_calls_share_the_client_connection_to_the_api(
    client_class: type[Permit],
) -> None:
    """The client's one session per event loop sends them, as it does every API request."""
    with KeepAliveServer() as server:
        server.respond(LOGIN_AS, {"redirect_url": "http://e.test/login"})
        for case in BASIC_CASES.values():
            server.respond(case.path, case.response)
        # The server tells requests apart by path alone, and a list and a create share one:
        # an answer that parses as either.
        server.respond(ACCESS_ROUTE, {**PENDING, "data": [], "total_count": 0})
        server.respond(APPROVAL_ROUTE, {**APPROVAL_PENDING, "data": [], "total_count": 0})
        permit = client_class(offline_config(server.url))
        try:
            for name in ("login_as", *BASIC_CASES):
                if name == "login_as":
                    result = permit.elements.login_as("alice", "acme")
                else:
                    target = BASIC_CASES[name].call
                    result = getattr(permit.elements, name)(*target.args, **target.kwargs)
                if inspect.isawaitable(result):
                    await result
        finally:
            closed = permit.close()
            if inspect.isawaitable(closed):
                await closed

        assert (len(server.requests), server.opened) == (1 + len(BASIC_CASES), 1)
        assert [authorization(request) for request in server.requests] == [
            "Bearer test-token",
            *[f"Bearer {TOKEN}"] * len(BASIC_CASES),
        ]
