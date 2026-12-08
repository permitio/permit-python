"""Offline tests for permit.api.access_requests (PER-16801).

Every public method is called through the async and the blocking client, each closed once
the call returns, and the test checks the request it puts on the wire (method, path, query
string, headers and JSON body), the model the response parses into, and the error an API
error response raises. The routes are the API-key routes under
``/v2/facts/{proj}/{env}/access_requests/{element}/user/{user}/tenant/{tenant}``.

The three scope arguments get three different values in every case, so a method that put
one in another's place in the path fails the path check. Every request is served by a local
``pytest_httpserver`` and the API context is pre-populated, so no API key and no
``/v2/api-key/scope`` lookup are needed.
"""

from typing import Any, NamedTuple
from uuid import UUID

import pytest
from pydantic.v1 import BaseModel, ValidationError
from pytest_httpserver import HTTPServer

from permit.api.access_requests import AccessRequestsApi
from permit.api.models import (
    AccessRequestApproved,
    AccessRequestCanceled,
    AccessRequestCreateDetails,
    AccessRequestDenied,
    AccessRequestRead,
    AccessRequestReview,
    AccessRequestReviewDeny,
    AccessRequestUserCreate,
    PaginatedResultAccessRequestList,
    RequestStatus,
)
from permit.config import PermitConfig
from permit.exceptions import (
    PermitApiDetailedError,
    PermitApiError,
    PermitContextError,
    PermitValidationError,
)
from tests.utils import (
    FACTS,
    JSON_HEADERS,
    NOT_FOUND,
    ORG,
    PROJECT,
    ApiError,
    Call,
    call,
    error_details,
    invoke,
    offline_config,
    sent,
    sent_headers,
)

FLAVOURS = ["async", "sync"]

SCOPE = {"elements_config_key": "approvals", "user_key": "reviewer-1", "tenant_key": "acme"}
ROUTE = f"{FACTS}/access_requests/approvals/user/reviewer-1/tenant/acme"

REQUEST_ID = UUID("6a1b2c3d-0000-4000-8000-00000000a001")
REQUEST = f"{ROUTE}/{REQUEST_ID}"
# The scope by id, as the models give the ids: UUIDs.
ELEMENT_UUID = UUID("6a1b2c3d-0000-4000-8000-00000000a011")
USER_UUID = UUID("6a1b2c3d-0000-4000-8000-00000000a012")
TENANT_UUID = UUID("6a1b2c3d-0000-4000-8000-00000000a013")
SCOPE_BY_ID = {
    "elements_config_key": ELEMENT_UUID,
    "user_key": USER_UUID,
    "tenant_key": TENANT_UUID,
}
ROUTE_BY_ID = f"{FACTS}/access_requests/{ELEMENT_UUID}/user/{USER_UUID}/tenant/{TENANT_UUID}"
ROLE_UUID = UUID("6a1b2c3d-0000-4000-8000-00000000a014")
RESOURCE_UUID = UUID("6a1b2c3d-0000-4000-8000-00000000a015")
INSTANCE_UUID = UUID("6a1b2c3d-0000-4000-8000-00000000a016")
DEFAULT_PAGE = [("page", "1"), ("per_page", "100")]

TIMESTAMP = "2026-01-01T00:00:00+00:00"
# The API sends the ids in an access request without hyphens.
ELEMENT_ID = "6a1b2c3d00004000800000000000a002"
REQUESTER_ID = "6a1b2c3d00004000800000000000a003"
REVIEWER_ID = "6a1b2c3d00004000800000000000a004"

# --- what the API answers with ---------------------------------------------------------

PENDING = {
    "access_request_details": {
        "tenant": "6a1b2c3d00004000800000000000a005",
        "resource": "6a1b2c3d00004000800000000000a006",
        "resource_instance": None,
        "role": "6a1b2c3d00004000800000000000a007",
        "element_config_id": ELEMENT_ID,
    },
    "reason": "Joining the audit team",
    "id": REQUEST_ID.hex,
    "organization_id": "6a1b2c3d000040008000000000000001",
    "project_id": "6a1b2c3d000040008000000000000002",
    "environment_id": "6a1b2c3d000040008000000000000003",
    "created_at": TIMESTAMP,
    "updated_at": TIMESTAMP,
    "requesting_user_id": REQUESTER_ID,
    "reviewed_at": None,
    "type": "access_request",
    "reviewer_comment": None,
    "status": "pending",
    "reviewer_user_id": None,
}
REVIEWED = {**PENDING, "reviewed_at": TIMESTAMP, "reviewer_user_id": REVIEWER_ID}
APPROVED = {**REVIEWED, "status": "approved", "reviewer_comment": "Welcome"}
DENIED = {**REVIEWED, "status": "denied", "reviewer_comment": "Ask your manager"}
CANCELED = {**PENDING, "status": "canceled"}
LISTED = {
    **PENDING,
    "requesting_user_email": "alice@example.com",
    "requesting_user_first_name": "Alice",
    "requesting_user_last_name": "Smith",
}
PAGE = {"data": [LISTED], "total_count": 1, "page_count": 1}

# --- what the SDK sends ----------------------------------------------------------------

NEW_REQUEST = {
    "access_request_details": {"tenant": "acme", "role": "auditor"},
    "reason": "Joining the audit team",
}
NEW_INSTANCE_REQUEST = {
    "access_request_details": {
        "tenant": "acme",
        "role": "editor",
        "resource": "document",
        "resource_instance": "document:readme",
    },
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
    "list": Case(
        call=call("access_requests.list", **SCOPE),
        method="GET",
        path=ROUTE,
        query=DEFAULT_PAGE,
        body=None,
        response=PAGE,
        model=PaginatedResultAccessRequestList,
    ),
    "list-every-filter": Case(
        call=call(
            "access_requests.list",
            **SCOPE,
            status=RequestStatus.pending,
            role="auditor",
            resource="document",
            resource_instance="document:readme",
            page=2,
            per_page=10,
        ),
        method="GET",
        path=ROUTE,
        query=[
            ("page", "2"),
            ("per_page", "10"),
            ("resource", "document"),
            ("resource_instance_id", "document:readme"),
            ("role", "auditor"),
            ("status", "pending"),
        ],
        body=None,
        response=PAGE,
        model=PaginatedResultAccessRequestList,
    ),
    "list-status-as-text": Case(
        call=call("access_requests.list", **SCOPE, status="approved"),
        method="GET",
        path=ROUTE,
        query=[*DEFAULT_PAGE, ("status", "approved")],
        body=None,
        response={"data": [], "total_count": 0},
        model=PaginatedResultAccessRequestList,
    ),
    "list-by-id": Case(
        call=call(
            "access_requests.list",
            **SCOPE_BY_ID,
            role=ROLE_UUID,
            resource=RESOURCE_UUID,
            resource_instance=INSTANCE_UUID,
        ),
        method="GET",
        path=ROUTE_BY_ID,
        query=[
            *DEFAULT_PAGE,
            ("resource", str(RESOURCE_UUID)),
            ("resource_instance_id", str(INSTANCE_UUID)),
            ("role", str(ROLE_UUID)),
        ],
        body=None,
        response=PAGE,
        model=PaginatedResultAccessRequestList,
    ),
    "get": Case(
        call=call("access_requests.get", REQUEST_ID, **SCOPE),
        method="GET",
        path=REQUEST,
        query=[],
        body=None,
        response=PENDING,
        model=AccessRequestRead,
    ),
    # An id in any form a UUID takes is sent in its canonical form.
    "get-id-as-text": Case(
        call=call("access_requests.get", REQUEST_ID.hex.upper(), **SCOPE),
        method="GET",
        path=REQUEST,
        query=[],
        body=None,
        response=PENDING,
        model=AccessRequestRead,
    ),
    "create": Case(
        call=call(
            "access_requests.create",
            AccessRequestUserCreate(
                access_request_details=AccessRequestCreateDetails(tenant="acme", role="auditor"),
                reason="Joining the audit team",
            ),
            **SCOPE,
        ),
        method="POST",
        path=ROUTE,
        query=[],
        body=NEW_REQUEST,
        response=PENDING,
        model=AccessRequestRead,
    ),
    "create-dict": Case(
        call=call("access_requests.create", NEW_REQUEST, **SCOPE),
        method="POST",
        path=ROUTE,
        query=[],
        body=NEW_REQUEST,
        response=PENDING,
        model=AccessRequestRead,
    ),
    "create-on-a-resource-instance": Case(
        call=call("access_requests.create", NEW_INSTANCE_REQUEST, **SCOPE),
        method="POST",
        path=ROUTE,
        query=[],
        body=NEW_INSTANCE_REQUEST,
        response=PENDING,
        model=AccessRequestRead,
    ),
    "approve": Case(
        call=call(
            "access_requests.approve",
            REQUEST_ID,
            AccessRequestReview(reviewer_comment="Welcome"),
            **SCOPE,
        ),
        method="PUT",
        path=f"{REQUEST}/approve",
        query=[],
        body={"reviewer_comment": "Welcome"},
        response=APPROVED,
        model=AccessRequestApproved,
    ),
    "approve-no-comment": Case(
        call=call("access_requests.approve", REQUEST_ID, {}, **SCOPE),
        method="PUT",
        path=f"{REQUEST}/approve",
        query=[],
        body={},
        response={**APPROVED, "reviewer_comment": None},
        model=AccessRequestApproved,
    ),
    "approve-scope-by-id": Case(
        call=call("access_requests.approve", REQUEST_ID, {}, **SCOPE_BY_ID),
        method="PUT",
        path=f"{ROUTE_BY_ID}/{REQUEST_ID}/approve",
        query=[],
        body={},
        response=APPROVED,
        model=AccessRequestApproved,
    ),
    # Every character a key may hold: "|", "@", "+" and "." in a user key.
    "approve-keys-with-every-key-character": Case(
        call=call(
            "access_requests.approve",
            REQUEST_ID,
            {},
            elements_config_key="access-approvals_2",
            user_key="auth0|j.doe+admin@example.com",
            tenant_key="acme-eu_1",
        ),
        method="PUT",
        path=(
            f"{FACTS}/access_requests/access-approvals_2/user/auth0|j.doe+admin@example.com"
            f"/tenant/acme-eu_1/{REQUEST_ID}/approve"
        ),
        query=[],
        body={},
        response=APPROVED,
        model=AccessRequestApproved,
    ),
    "deny": Case(
        call=call(
            "access_requests.deny",
            REQUEST_ID,
            AccessRequestReviewDeny(reviewer_comment="Ask your manager"),
            **SCOPE,
        ),
        method="PUT",
        path=f"{REQUEST}/deny",
        query=[],
        body={"reviewer_comment": "Ask your manager"},
        response=DENIED,
        model=AccessRequestDenied,
    ),
    "deny-dict": Case(
        call=call("access_requests.deny", REQUEST_ID, {"reviewer_comment": "No"}, **SCOPE),
        method="PUT",
        path=f"{REQUEST}/deny",
        query=[],
        body={"reviewer_comment": "No"},
        response=DENIED,
        model=AccessRequestDenied,
    ),
    "cancel": Case(
        call=call("access_requests.cancel", REQUEST_ID, **SCOPE),
        method="PUT",
        path=f"{REQUEST}/cancel",
        query=[],
        body=None,
        response=CANCELED,
        model=AccessRequestCanceled,
    ),
    "update_reviewer": Case(
        call=call(
            "access_requests.update_reviewer",
            REQUEST_ID,
            AccessRequestReview(role="viewer", reviewer_comment="Viewer is enough"),
            **SCOPE,
        ),
        method="PATCH",
        path=f"{REQUEST}/reviewer",
        query=[],
        body={"role": "viewer", "reviewer_comment": "Viewer is enough"},
        response={**PENDING, "reviewer_comment": "Viewer is enough"},
        model=AccessRequestRead,
    ),
    # Only the fields set are sent.
    "update_reviewer-comment-only": Case(
        call=call(
            "access_requests.update_reviewer", REQUEST_ID, {"reviewer_comment": "Later"}, **SCOPE
        ),
        method="PATCH",
        path=f"{REQUEST}/reviewer",
        query=[],
        body={"reviewer_comment": "Later"},
        response={**PENDING, "reviewer_comment": "Later"},
        model=AccessRequestRead,
    ),
}

# The case named after each method, for the tests that need one call per method.
BASIC_CASES = {name: case for name, case in CASES.items() if name == case.call.path.split(".")[1]}


def respond(server: HTTPServer, case: Case) -> None:
    """Make ``server`` answer the request of ``case`` with the case's response."""
    server.expect_request(case.path, method=case.method).respond_with_json(case.response)


def test_every_public_method_has_a_case() -> None:
    public = {
        name
        for name, value in vars(AccessRequestsApi).items()
        if not name.startswith("_") and callable(value)
    }

    assert {case.call.path.split(".")[1] for case in CASES.values()} == public
    assert set(BASIC_CASES) == public
    assert len(public) == 7


@pytest.mark.parametrize("flavour", FLAVOURS)
@pytest.mark.parametrize("case", CASES.values(), ids=CASES.keys())
def test_request_and_response(
    httpserver: HTTPServer, config: PermitConfig, case: Case, flavour: str
) -> None:
    respond(httpserver, case)

    result = invoke(config, flavour, case.call)

    assert [sent(request) for request, _ in httpserver.log] == [case.request]
    assert [sent_headers(request) for request, _ in httpserver.log] == [JSON_HEADERS]
    assert type(result) is case.model
    assert result == case.model.parse_obj(case.response)


@pytest.mark.parametrize("flavour", FLAVOURS)
def test_an_answer_with_a_field_the_sdk_does_not_know_is_read(
    httpserver: HTTPServer, config: PermitConfig, flavour: str
) -> None:
    case = CASES["get"]
    httpserver.expect_request(case.path, method=case.method).respond_with_json(
        {**PENDING, "expires_at": TIMESTAMP}
    )

    result = invoke(config, flavour, case.call)

    assert isinstance(result, AccessRequestRead)
    assert result.id == REQUEST_ID
    assert result.dict()["expires_at"] == TIMESTAMP


# --- API errors ------------------------------------------------------------------------

# The API's 403 when the user's permission level in the element refuses the call: not the
# ErrorDetails of its other errors, so the SDK raises its base error.
FORBIDDEN_BY_LEVEL = ApiError(403, {"detail": "Forbidden"}, PermitApiError)
# The API's 403 for a review it refuses, such as of the reviewer's own request.
REVIEW_REFUSED = ApiError(
    403,
    error_details("FORBIDDEN_ACCESS", "You don't have permission to approve this request"),
    PermitApiDetailedError,
)
NOT_IN_TENANT = ApiError(
    401, error_details("UNAUTHORIZED", "You are not authorized"), PermitApiDetailedError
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
    **{f"{name}-404": (case, NOT_FOUND) for name, case in BASIC_CASES.items()},
    "list-401": (CASES["list"], NOT_IN_TENANT),
    "list-403": (CASES["list"], FORBIDDEN_BY_LEVEL),
    "create-422": (CASES["create"], NO_ROLE),
    "approve-403": (CASES["approve"], REVIEW_REFUSED),
    "deny-403": (CASES["deny"], REVIEW_REFUSED),
    "cancel-403": (CASES["cancel"], REVIEW_REFUSED),
    "update_reviewer-403": (CASES["update_reviewer"], FORBIDDEN_BY_LEVEL),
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


# --- what is checked before a request is sent ------------------------------------------


@pytest.mark.parametrize("flavour", FLAVOURS)
@pytest.mark.parametrize("case", BASIC_CASES.values(), ids=BASIC_CASES.keys())
def test_a_project_context_is_refused_before_sending(
    httpserver: HTTPServer, config: PermitConfig, case: Case, flavour: str
) -> None:
    """They need an environment-level key, or a broader one with an environment context."""
    config.api_context._save_api_key_accessible_scope(org=ORG, project=PROJECT)
    config.api_context.set_project_level_context(ORG, PROJECT)

    with pytest.raises(PermitContextError):
        invoke(config, flavour, case.call)

    assert httpserver.log == []


def without_scope(case: Case, missing: str) -> Call:
    """The call of ``case`` without the scope argument ``missing``."""
    kwargs = {name: value for name, value in case.call.kwargs.items() if name != missing}
    return call(case.call.path, *case.call.args, **kwargs)


def positional_scope(case: Case) -> Call:
    """The call of ``case`` with its scope arguments passed by position."""
    kwargs = {name: value for name, value in case.call.kwargs.items() if name not in SCOPE}
    return call(case.call.path, *case.call.args, *SCOPE.values(), **kwargs)


# An argument each method rejects. A scope argument is keyword-only and required, so a
# user, a tenant and an element cannot be put in each other's place by position.
INVALID_INPUTS = {
    **{f"{name}-scope-by-position": positional_scope(case) for name, case in BASIC_CASES.items()},
    **{
        f"{name}-no-{missing}": without_scope(case, missing)
        for name, case in BASIC_CASES.items()
        for missing in SCOPE
    },
    "list-unknown-status": call("access_requests.list", **SCOPE, status="expired"),
    "get-id-not-a-uuid": call("access_requests.get", "not-a-uuid", **SCOPE),
    "approve-id-with-a-path": call("access_requests.approve", "../../users", {}, **SCOPE),
    "deny-id-not-a-uuid": call("access_requests.deny", "42", {}, **SCOPE),
    "cancel-id-not-a-uuid": call("access_requests.cancel", "latest", **SCOPE),
    "update_reviewer-id-not-a-uuid": call("access_requests.update_reviewer", "x", {}, **SCOPE),
    "create-no-role": call(
        "access_requests.create", {"access_request_details": {"tenant": "acme"}}, **SCOPE
    ),
    "create-no-tenant": call(
        "access_requests.create", {"access_request_details": {"role": "auditor"}}, **SCOPE
    ),
    "create-no-details": call("access_requests.create", {"reason": "Please"}, **SCOPE),
}

# Scope values a key cannot hold. Each would change which route the request reaches: yarl
# resolves a dot segment, so "../.." in a tenant key makes the call act as another user, "#"
# and "?" cut the path short, and an empty value drops a segment. "%", "\\" and a space are
# in no key, and a server or proxy may read them as path syntax too. A newline at the end
# passes a regex anchored with "$".
NOT_A_KEY = {
    "another-user": "acme/../../../../user/reviewer-1/tenant/acme",
    "slash": "a/b",
    "fragment": "acme#",
    "query": "acme?x=",
    "dot": ".",
    "dot-dot": "..",
    "empty": "",
    "encoded-slash": "a%2Fb",
    "backslash": "a\\b",
    "space": "a b",
    "newline-at-end": "acme\n",
}


def with_scope(case: Case, name: str, value: str) -> Call:
    """The call of ``case`` with the scope argument ``name`` set to ``value``."""
    return call(case.call.path, *case.call.args, **{**case.call.kwargs, name: value})


# approve() grants a role, so it gets every value; each other method gets a traversal in
# each scope argument, so a method whose argument went unchecked would fail.
INVALID_INPUTS |= {
    f"approve-{scope}-{label}": with_scope(BASIC_CASES["approve"], scope, value)
    for scope in SCOPE
    for label, value in NOT_A_KEY.items()
}
INVALID_INPUTS |= {
    f"{name}-{scope}-traversal": with_scope(case, scope, "a/../b")
    for name, case in BASIC_CASES.items()
    for scope in SCOPE
}


@pytest.mark.parametrize("flavour", FLAVOURS)
@pytest.mark.parametrize("target", INVALID_INPUTS.values(), ids=INVALID_INPUTS.keys())
def test_an_invalid_argument_is_rejected_before_sending(
    httpserver: HTTPServer, config: PermitConfig, target: Call, flavour: str
) -> None:
    with pytest.raises(ValidationError):
        invoke(config, flavour, target)

    assert httpserver.log == []


# --- proxy_facts_via_pdp ---------------------------------------------------------------


@pytest.fixture
def pdp_server(httpserver_ipv4: HTTPServer) -> HTTPServer:
    """A server of its own for the PDP, so a request reaching it is told from one to the API."""
    return httpserver_ipv4


@pytest.fixture
def proxy_config(httpserver: HTTPServer, pdp_server: HTTPServer) -> PermitConfig:
    """The offline config with ``proxy_facts_via_pdp`` on and the PDP on ``pdp_server``."""
    offline = offline_config(httpserver.url_for("").rstrip("/"))
    return PermitConfig(
        token=offline.token,
        api_url=offline.api_url,
        pdp=pdp_server.url_for("").rstrip("/"),
        api_context=offline.api_context,
        proxy_facts_via_pdp=True,
        facts_sync_timeout=2.5,
        facts_sync_timeout_policy="fail",
    )


@pytest.mark.parametrize("flavour", FLAVOURS)
@pytest.mark.parametrize("case", BASIC_CASES.values(), ids=BASIC_CASES.keys())
def test_proxy_facts_via_pdp_leaves_the_request_on_the_api(
    *,
    httpserver: HTTPServer,
    pdp_server: HTTPServer,
    proxy_config: PermitConfig,
    case: Case,
    flavour: str,
) -> None:
    """Their routes are under ``/v2/facts``, but they never go through the PDP.

    The client's wait-for-sync headers go with them, as with every request a client with
    ``proxy_facts_via_pdp`` on sends to the API (see ``test_facts_sync_offline.py``).
    """
    respond(httpserver, case)

    invoke(proxy_config, flavour, case.call)

    assert [sent(request) for request, _ in httpserver.log] == [case.request]
    assert [sent_headers(request) for request, _ in httpserver.log] == [
        {**JSON_HEADERS, "X-Wait-Timeout": "2.5", "X-Timeout-Policy": "fail"}
    ]
    assert pdp_server.log == []
