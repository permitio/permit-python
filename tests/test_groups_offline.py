"""Offline tests for permit.api.groups (PER-16677).

Every public method is called through the async and the blocking client, and the test
checks the request it puts on the wire (method, path, query string, headers and JSON
body) and the model the response parses into. Every request is served by a local
``pytest_httpserver`` and the API context is pre-populated, so no API key and no
``/v2/api-key/scope`` lookup are needed.
"""

import asyncio
import inspect
from collections.abc import Callable
from operator import attrgetter
from typing import Any, NamedTuple

import pytest
from pydantic.v1 import BaseModel, ValidationError
from pytest_httpserver import HTTPServer, RequestHandler
from werkzeug import Request

from permit import Permit
from permit.api.groups import GroupsApi
from permit.api.models import (
    GroupAddRole,
    GroupAssignment,
    GroupCreate,
    GroupRead,
    GroupReadSchema,
    PaginatedResultGroupReadSchema,
)
from permit.config import PermitConfig
from permit.exceptions import (
    PermitAlreadyExistsError,
    PermitApiError,
    PermitContextError,
    PermitNotFoundError,
)
from permit.sync import Permit as SyncPermit
from tests.utils import ORG, PROJECT, SCHEMA, Call, call, sent

GROUPS = f"{SCHEMA}/groups"
GROUP_ID = "00000000-0000-4000-8000-000000000010"
USER_ID = "00000000-0000-4000-8000-000000000011"
DEFAULT_PAGE = [("page", "1"), ("per_page", "100")]
SECOND_PAGE = [("page", "2"), ("per_page", "10")]

GROUP_SCHEMA = {
    "id": GROUP_ID,
    "group_resource_type_key": "group",
    "group_instance_key": "engineering",
    "group_tenant": "default",
}
GROUP_READ = {
    "group_resource_type_key": "group",
    "group_instance_key": "engineering",
    "group_tenant": "default",
    "assigned_roles": ["document:readme#editor", "group:engineering#member"],
    "users": [USER_ID],
}
GROUP_PAGE = {"data": [GROUP_SCHEMA], "total_count": 1, "page_count": 1}

NEW_GROUP = {"group_instance_key": "engineering", "group_tenant": "default"}
ROLE = {
    "role": "editor",
    "resource": "document",
    "resource_instance": "readme",
    "tenant": "default",
}
MEMBER_GROUP = {"group_instance_key": "leads"}


class Case(NamedTuple):
    """One SDK call and the request it must send.

    ``response`` is the JSON the server answers with, or None for an empty 204;
    ``model`` is what it parses into, or None when the method returns nothing.
    """

    call: Call
    method: str
    path: str
    query: list[tuple[str, str]]
    body: Any
    response: dict[str, Any] | None
    model: type[BaseModel] | None


CASES = {
    "list": Case(
        call=call("list"),
        method="GET",
        path=f"{GROUPS}/direct",
        query=DEFAULT_PAGE,
        body=None,
        response=GROUP_PAGE,
        model=PaginatedResultGroupReadSchema,
    ),
    "list-page": Case(
        call=call("list", page=2, per_page=10),
        method="GET",
        path=f"{GROUPS}/direct",
        query=SECOND_PAGE,
        body=None,
        response=GROUP_PAGE,
        model=PaginatedResultGroupReadSchema,
    ),
    "get": Case(
        call=call("get", "engineering"),
        method="GET",
        path=f"{GROUPS}/direct/engineering",
        query=[],
        body=None,
        response=GROUP_SCHEMA,
        model=GroupReadSchema,
    ),
    "create": Case(
        call=call("create", GroupCreate(**NEW_GROUP)),
        method="POST",
        path=GROUPS,
        query=[],
        body=NEW_GROUP,
        response=GROUP_READ,
        model=GroupRead,
    ),
    "create-dict": Case(
        call=call("create", NEW_GROUP),
        method="POST",
        path=GROUPS,
        query=[],
        body=NEW_GROUP,
        response=GROUP_READ,
        model=GroupRead,
    ),
    "delete": Case(
        call=call("delete", "group:engineering"),
        method="DELETE",
        path=f"{GROUPS}/group:engineering",
        query=[],
        body=None,
        response=None,
        model=None,
    ),
    "assign_user": Case(
        call=call("assign_user", "engineering", "alice", "default"),
        method="PUT",
        path=f"{GROUPS}/engineering/users/alice",
        query=[],
        body={"tenant": "default"},
        response=GROUP_READ,
        model=GroupRead,
    ),
    "assign_user-keywords": Case(
        call=call("assign_user", group_instance_key=GROUP_ID, user_key=USER_ID, tenant="t-2"),
        method="PUT",
        path=f"{GROUPS}/{GROUP_ID}/users/{USER_ID}",
        query=[],
        body={"tenant": "t-2"},
        response=GROUP_READ,
        model=GroupRead,
    ),
    "remove_user": Case(
        call=call("remove_user", "group:engineering", "alice", "default"),
        method="DELETE",
        path=f"{GROUPS}/group:engineering/users/alice",
        query=[],
        body={"tenant": "default"},
        response=None,
        model=None,
    ),
    "assign_role": Case(
        call=call("assign_role", "engineering", GroupAddRole(**ROLE)),
        method="POST",
        path=f"{GROUPS}/engineering/roles",
        query=[],
        body=ROLE,
        response=GROUP_READ,
        model=GroupRead,
    ),
    "assign_role-dict": Case(
        call=call("assign_role", "engineering", ROLE),
        method="POST",
        path=f"{GROUPS}/engineering/roles",
        query=[],
        body=ROLE,
        response=GROUP_READ,
        model=GroupRead,
    ),
    "remove_role": Case(
        call=call("remove_role", "engineering", GroupAddRole(**ROLE)),
        method="DELETE",
        path=f"{GROUPS}/engineering/roles",
        query=[],
        body=ROLE,
        response=None,
        model=None,
    ),
    "remove_role-dict": Case(
        call=call("remove_role", "engineering", ROLE),
        method="DELETE",
        path=f"{GROUPS}/engineering/roles",
        query=[],
        body=ROLE,
        response=None,
        model=None,
    ),
    "assign_group": Case(
        call=call("assign_group", "engineering", GroupAssignment(**MEMBER_GROUP)),
        method="PUT",
        path=f"{GROUPS}/engineering/assign_group",
        query=[],
        body=MEMBER_GROUP,
        response=GROUP_READ,
        model=GroupRead,
    ),
    "assign_group-dict": Case(
        call=call("assign_group", "engineering", MEMBER_GROUP),
        method="PUT",
        path=f"{GROUPS}/engineering/assign_group",
        query=[],
        body=MEMBER_GROUP,
        response=GROUP_READ,
        model=GroupRead,
    ),
    "remove_group": Case(
        call=call("remove_group", "engineering", GroupAssignment(**MEMBER_GROUP)),
        method="DELETE",
        path=f"{GROUPS}/engineering/assign_group",
        query=[],
        body=MEMBER_GROUP,
        response=None,
        model=None,
    ),
    "remove_group-dict": Case(
        call=call("remove_group", "engineering", MEMBER_GROUP),
        method="DELETE",
        path=f"{GROUPS}/engineering/assign_group",
        query=[],
        body=MEMBER_GROUP,
        response=None,
        model=None,
    ),
}

# The case named after each method, for the error tests.
BASIC_CASES = {name: case for name, case in CASES.items() if name == case.call.path}

# A model argument given as a dict that misses a required field, for each method that
# takes one.
INVALID_DICTS = {
    "create": call("create", {"group_tenant": "default"}),
    "assign_role": call("assign_role", "engineering", {"role": "editor", "tenant": "default"}),
    "remove_role": call("remove_role", "engineering", {"role": "editor", "tenant": "default"}),
    "assign_group": call("assign_group", "engineering", {}),
    "remove_group": call("remove_group", "engineering", {}),
}


class KeyArgument(NamedTuple):
    """An argument that a method puts in its URL path.

    ``call`` builds the method's call with a given key in that argument, and ``path`` is
    the path it sends, ``{}`` standing for the key.
    """

    name: str
    call: Callable[[str], Call]
    path: str


KEY_ARGUMENTS = {
    "get": KeyArgument("group_instance_key", lambda key: call("get", key), f"{GROUPS}/direct/{{}}"),
    "delete": KeyArgument("group_instance_key", lambda key: call("delete", key), f"{GROUPS}/{{}}"),
    "assign_user-group": KeyArgument(
        "group_instance_key",
        lambda key: call("assign_user", key, "alice", "default"),
        f"{GROUPS}/{{}}/users/alice",
    ),
    "assign_user-user": KeyArgument(
        "user_key",
        lambda key: call("assign_user", "engineering", key, "default"),
        f"{GROUPS}/engineering/users/{{}}",
    ),
    "remove_user-group": KeyArgument(
        "group_instance_key",
        lambda key: call("remove_user", key, "alice", "default"),
        f"{GROUPS}/{{}}/users/alice",
    ),
    "remove_user-user": KeyArgument(
        "user_key",
        lambda key: call("remove_user", "engineering", key, "default"),
        f"{GROUPS}/engineering/users/{{}}",
    ),
    "assign_role": KeyArgument(
        "group_instance_key", lambda key: call("assign_role", key, ROLE), f"{GROUPS}/{{}}/roles"
    ),
    "remove_role": KeyArgument(
        "group_instance_key", lambda key: call("remove_role", key, ROLE), f"{GROUPS}/{{}}/roles"
    ),
    "assign_group": KeyArgument(
        "group_instance_key",
        lambda key: call("assign_group", key, MEMBER_GROUP),
        f"{GROUPS}/{{}}/assign_group",
    ),
    "remove_group": KeyArgument(
        "group_instance_key",
        lambda key: call("remove_group", key, MEMBER_GROUP),
        f"{GROUPS}/{{}}/assign_group",
    ),
}


class SegmentKey(NamedTuple):
    """A key, and the path segment it must be sent as, which the server decodes to the key."""

    key: str
    segment: str


SEGMENT_KEYS = {
    # "/", "..", "?", "#" and "%" each change a URL's path or query when sent as they are.
    "reserved": SegmentKey("a/../b?c#d%2F", "a%2F..%2Fb%3Fc%23d%252F"),
    # ":" and "@" are sent as they are, so "<type>:<key>" forms and emails stay readable.
    "type-and-email": SegmentKey("team:alice@example.com", "team:alice@example.com"),
}

# Keys that no encoding keeps in their place in a URL path.
UNSENDABLE_KEYS = {"empty": "", "dot": ".", "dot-dot": ".."}


def invoke(config: PermitConfig, flavour: str, target: Call) -> object:
    """Call ``permit.api.groups.<target.path>`` on the async or the blocking client."""
    permit = Permit(config) if flavour == "async" else SyncPermit(config)
    method = attrgetter(f"api.groups.{target.path}")(permit)
    result = method(*target.args, **target.kwargs)
    if flavour == "async":
        return asyncio.run(result)
    assert not inspect.isawaitable(result)
    return result


def sent_headers(request: Request) -> dict[str, str | None]:
    return {name: request.headers.get(name) for name in ("Authorization", "Content-Type")}


def test_every_public_method_has_a_case() -> None:
    public = {
        name
        for name, value in vars(GroupsApi).items()
        if not name.startswith("_") and callable(value)
    }

    assert {case.call.path for case in CASES.values()} == public
    assert set(BASIC_CASES) == public
    assert len(public) == 10
    assert {argument.call("key").path for argument in KEY_ARGUMENTS.values()} == public - {
        "list",
        "create",
    }


def respond(handler: RequestHandler, case: Case) -> None:
    """Answer with ``case.response``, or with an empty 204 when it is None."""
    if case.response is None:
        handler.respond_with_data("", status=204)
    else:
        handler.respond_with_json(case.response)


@pytest.mark.parametrize("flavour", ["async", "sync"])
@pytest.mark.parametrize("case", CASES.values(), ids=CASES.keys())
def test_request_and_response(
    httpserver: HTTPServer, config: PermitConfig, case: Case, flavour: str
) -> None:
    respond(httpserver.expect_request(case.path, method=case.method), case)

    result = invoke(config, flavour, case.call)

    assert [sent(request) for request, _ in httpserver.log] == [
        {"method": case.method, "path": case.path, "query": case.query, "body": case.body}
    ]
    assert [sent_headers(request) for request, _ in httpserver.log] == [
        {"Authorization": "Bearer test-token", "Content-Type": "application/json"}
    ]
    if case.model is None:
        assert result is None
    else:
        assert type(result) is case.model
        assert result == case.model.parse_obj(case.response)


@pytest.mark.parametrize("flavour", ["async", "sync"])
@pytest.mark.parametrize("key", SEGMENT_KEYS.values(), ids=SEGMENT_KEYS.keys())
@pytest.mark.parametrize("argument", KEY_ARGUMENTS.values(), ids=KEY_ARGUMENTS.keys())
def test_a_key_is_sent_as_one_path_segment(
    httpserver: HTTPServer,
    config: PermitConfig,
    argument: KeyArgument,
    key: SegmentKey,
    flavour: str,
) -> None:
    target = argument.call(key.key)
    case = BASIC_CASES[target.path]
    respond(httpserver.expect_request(argument.path.format(key.key), method=case.method), case)

    invoke(config, flavour, target)

    # RAW_URI is the request target as sent; request.path is already decoded.
    assert [request.environ["RAW_URI"] for request, _ in httpserver.log] == [
        argument.path.format(key.segment)
    ]


@pytest.mark.parametrize("flavour", ["async", "sync"])
@pytest.mark.parametrize("key", UNSENDABLE_KEYS.values(), ids=UNSENDABLE_KEYS.keys())
@pytest.mark.parametrize("argument", KEY_ARGUMENTS.values(), ids=KEY_ARGUMENTS.keys())
def test_an_empty_or_dot_key_is_refused_before_sending(
    httpserver: HTTPServer, config: PermitConfig, argument: KeyArgument, key: str, flavour: str
) -> None:
    with pytest.raises(ValueError, match=f"^{argument.name} must not be") as refused:
        invoke(config, flavour, argument.call(key))

    assert type(refused.value) is ValueError
    assert httpserver.log == []


class ApiError(NamedTuple):
    """An error status, the error code the API sends with it, and what the SDK raises."""

    status: int
    error_code: str
    raises: type[PermitApiError]


API_ERRORS = {
    "404": ApiError(404, "NOT_FOUND", PermitNotFoundError),
    "409": ApiError(409, "DUPLICATE_ENTITY", PermitAlreadyExistsError),
}


@pytest.mark.parametrize("flavour", ["async", "sync"])
@pytest.mark.parametrize("error", API_ERRORS.values(), ids=API_ERRORS.keys())
@pytest.mark.parametrize("case", BASIC_CASES.values(), ids=BASIC_CASES.keys())
def test_an_api_error_raises_the_matching_permit_api_error(
    httpserver: HTTPServer, config: PermitConfig, case: Case, error: ApiError, flavour: str
) -> None:
    detail = {
        "id": "request-1",
        "title": f"status {error.status}",
        "error_code": error.error_code,
        "message": f"status {error.status}",
    }
    httpserver.expect_request(case.path, method=case.method).respond_with_json(
        detail, status=error.status
    )

    with pytest.raises(PermitApiError) as raised:
        invoke(config, flavour, case.call)

    assert type(raised.value) is error.raises
    assert raised.value.status_code == error.status
    assert raised.value.details == detail
    assert len(httpserver.log) == 1


@pytest.mark.parametrize("flavour", ["async", "sync"])
@pytest.mark.parametrize("case", BASIC_CASES.values(), ids=BASIC_CASES.keys())
def test_a_project_context_is_refused_before_sending(
    httpserver: HTTPServer, config: PermitConfig, case: Case, flavour: str
) -> None:
    """A project-level key needs the SDK's API context set to an environment first."""
    config.api_context._save_api_key_accessible_scope(org=ORG, project=PROJECT)
    config.api_context.set_project_level_context(ORG, PROJECT)

    with pytest.raises(PermitContextError):
        invoke(config, flavour, case.call)

    assert httpserver.log == []


@pytest.mark.parametrize("flavour", ["async", "sync"])
@pytest.mark.parametrize("target", INVALID_DICTS.values(), ids=INVALID_DICTS.keys())
def test_an_invalid_dict_is_rejected_before_sending(
    httpserver: HTTPServer, config: PermitConfig, target: Call, flavour: str
) -> None:
    with pytest.raises(ValidationError):
        invoke(config, flavour, target)

    assert httpserver.log == []
