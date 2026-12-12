"""Offline tests for the removal of the flat methods of ``permit.api`` in permit 4.0 (PER-20795).

permit 3.x deprecated the flat methods, such as ``permit.api.get_user()``, each with a warning
that named its replacement; permit 4.0 removes them. Reading one raises AttributeError on both
clients, and the replacement, given what the flat method was given, sends the request the flat
method sent and returns the model it returned. Every request is served by a local
``pytest_httpserver`` and the API context is pre-populated, so no API key and no
``/v2/api-key/scope`` lookup are needed.
"""

import asyncio
import copy
import inspect
from operator import attrgetter
from typing import Any, NamedTuple

import pytest
from pytest_httpserver import HTTPServer

from permit import Permit
from permit.api.api_client import PermitApiClient
from permit.api.elements import UserLoginAsResponse
from permit.api.models import (
    ResourceCreate,
    ResourceRead,
    ResourceUpdate,
    RoleAssignmentRead,
    RoleCreate,
    RoleRead,
    RoleUpdate,
    TenantCreate,
    TenantRead,
    TenantUpdate,
    UserCreate,
    UserRead,
)
from permit.api.sync_api_client import SyncPermitApiClient
from permit.config import PermitConfig
from permit.sync import Permit as SyncPermit
from tests.utils import FACTS, SCHEMA, Call, call

TIMESTAMP = "2024-01-01T00:00:00+00:00"
IDS = {
    "id": "00000000-0000-4000-8000-000000000001",
    "organization_id": "00000000-0000-4000-8000-000000000002",
    "project_id": "00000000-0000-4000-8000-000000000003",
    "environment_id": "00000000-0000-4000-8000-000000000004",
}


def user(key: str) -> dict[str, Any]:
    return {
        **IDS,
        "key": key,
        "email": f"{key}@example.com",
        "created_at": TIMESTAMP,
        "updated_at": TIMESTAMP,
    }


def role(key: str) -> dict[str, Any]:
    return {
        **IDS,
        "key": key,
        "name": key.title(),
        "created_at": TIMESTAMP,
        "updated_at": TIMESTAMP,
    }


def tenant(key: str) -> dict[str, Any]:
    return {
        **IDS,
        "key": key,
        "name": key.title(),
        "created_at": TIMESTAMP,
        "updated_at": TIMESTAMP,
        "last_action_at": TIMESTAMP,
    }


def resource(key: str) -> dict[str, Any]:
    return {
        **IDS,
        "key": key,
        "name": key.title(),
        "created_at": TIMESTAMP,
        "updated_at": TIMESTAMP,
    }


def assignment() -> dict[str, Any]:
    return {
        **IDS,
        "user": "user-1",
        "role": "admin",
        "tenant": "tenant-1",
        "user_id": "00000000-0000-4000-8000-000000000005",
        "role_id": "00000000-0000-4000-8000-000000000006",
        "tenant_id": "00000000-0000-4000-8000-000000000007",
        "created_at": TIMESTAMP,
    }


LOGIN = {"redirect_url": "https://app.example.com/login?token=abc", "token": "abc"}


class RemovedMethod(NamedTuple):
    """A flat method permit 4.0 removed, the replacement its 3.x warning named, and its request.

    ``replacement`` holds the arguments the flat method took, in the replacement's form.
    ``response`` is the JSON the server answers with, or None for an empty 204; ``model`` is
    what it parses into.
    """

    removed: str
    replacement: Call
    request: tuple[str, str]
    response: dict[str, Any] | list[dict[str, Any]] | None
    model: type | None


NEW_USER: dict[str, Any] = {"key": "user-1", "email": "user-1@example.com"}
NEW_TENANT: dict[str, Any] = {"key": "tenant-1", "name": "Tenant 1"}
TENANT_CHANGES: dict[str, Any] = {"name": "Renamed", "description": None}
NEW_ROLE: dict[str, Any] = {"key": "admin", "name": "Admin", "permissions": ["document:read"]}
ROLE_CHANGES: dict[str, Any] = {"description": "Administrators"}
NEW_RESOURCE: dict[str, Any] = {"key": "document", "name": "Document", "actions": {"read": {}}}
RESOURCE_CHANGES: dict[str, Any] = {"name": "Doc"}
ASSIGNMENT: dict[str, Any] = {"user": "user-1", "role": "admin", "tenant": "tenant-1"}

# The replacements that take a model or a dict have one case with each.
CASES = [
    RemovedMethod(
        removed="get_user",
        replacement=call("permit.api.users.get", "user-1"),
        request=("GET", f"{FACTS}/users/user-1"),
        response=user("user-1"),
        model=UserRead,
    ),
    RemovedMethod(
        removed="get_role",
        replacement=call("permit.api.roles.get", "admin"),
        request=("GET", f"{SCHEMA}/roles/admin"),
        response=role("admin"),
        model=RoleRead,
    ),
    RemovedMethod(
        removed="get_tenant",
        replacement=call("permit.api.tenants.get", "tenant-1"),
        request=("GET", f"{FACTS}/tenants/tenant-1"),
        response=tenant("tenant-1"),
        model=TenantRead,
    ),
    RemovedMethod(
        removed="get_assigned_roles",
        replacement=call(
            "permit.api.users.get_assigned_roles", "user-1", tenant="tenant-1", page=2, per_page=10
        ),
        request=("GET", f"{FACTS}/role_assignments"),
        response=[assignment()],
        model=RoleAssignmentRead,
    ),
    RemovedMethod(
        removed="get_resource",
        replacement=call("permit.api.resources.get", "document"),
        request=("GET", f"{SCHEMA}/resources/document"),
        response=resource("document"),
        model=ResourceRead,
    ),
    RemovedMethod(
        removed="list_roles",
        replacement=call("permit.api.roles.list", page=2, per_page=10),
        request=("GET", f"{SCHEMA}/roles"),
        response=[role("admin"), role("viewer")],
        model=RoleRead,
    ),
    RemovedMethod(
        removed="sync_user",
        replacement=call("permit.api.users.sync", NEW_USER),
        request=("PUT", f"{FACTS}/users/user-1"),
        response=user("user-1"),
        model=UserRead,
    ),
    RemovedMethod(
        removed="sync_user",
        replacement=call("permit.api.users.sync", UserCreate(**NEW_USER)),
        request=("PUT", f"{FACTS}/users/user-1"),
        response=user("user-1"),
        model=UserRead,
    ),
    RemovedMethod(
        removed="delete_user",
        replacement=call("permit.api.users.delete", "user-1"),
        request=("DELETE", f"{FACTS}/users/user-1"),
        response=None,
        model=None,
    ),
    RemovedMethod(
        removed="list_tenants",
        replacement=call("permit.api.tenants.list", page=2, per_page=10),
        request=("GET", f"{FACTS}/tenants"),
        response=[tenant("tenant-1")],
        model=TenantRead,
    ),
    RemovedMethod(
        removed="create_tenant",
        replacement=call("permit.api.tenants.create", NEW_TENANT),
        request=("POST", f"{FACTS}/tenants"),
        response=tenant("tenant-1"),
        model=TenantRead,
    ),
    RemovedMethod(
        removed="create_tenant",
        replacement=call("permit.api.tenants.create", TenantCreate(**NEW_TENANT)),
        request=("POST", f"{FACTS}/tenants"),
        response=tenant("tenant-1"),
        model=TenantRead,
    ),
    RemovedMethod(
        removed="update_tenant",
        replacement=call("permit.api.tenants.update", "tenant-1", TENANT_CHANGES),
        request=("PATCH", f"{FACTS}/tenants/tenant-1"),
        response=tenant("tenant-1"),
        model=TenantRead,
    ),
    RemovedMethod(
        removed="update_tenant",
        replacement=call("permit.api.tenants.update", "tenant-1", TenantUpdate(**TENANT_CHANGES)),
        request=("PATCH", f"{FACTS}/tenants/tenant-1"),
        response=tenant("tenant-1"),
        model=TenantRead,
    ),
    RemovedMethod(
        removed="delete_tenant",
        replacement=call("permit.api.tenants.delete", "tenant-1"),
        request=("DELETE", f"{FACTS}/tenants/tenant-1"),
        response=None,
        model=None,
    ),
    RemovedMethod(
        removed="create_role",
        replacement=call("permit.api.roles.create", NEW_ROLE),
        request=("POST", f"{SCHEMA}/roles"),
        response=role("admin"),
        model=RoleRead,
    ),
    RemovedMethod(
        removed="create_role",
        replacement=call("permit.api.roles.create", RoleCreate(**NEW_ROLE)),
        request=("POST", f"{SCHEMA}/roles"),
        response=role("admin"),
        model=RoleRead,
    ),
    RemovedMethod(
        removed="update_role",
        replacement=call("permit.api.roles.update", "admin", ROLE_CHANGES),
        request=("PATCH", f"{SCHEMA}/roles/admin"),
        response=role("admin"),
        model=RoleRead,
    ),
    RemovedMethod(
        removed="update_role",
        replacement=call("permit.api.roles.update", "admin", RoleUpdate(**ROLE_CHANGES)),
        request=("PATCH", f"{SCHEMA}/roles/admin"),
        response=role("admin"),
        model=RoleRead,
    ),
    RemovedMethod(
        removed="assign_role",
        replacement=call("permit.api.users.assign_role", ASSIGNMENT),
        request=("POST", f"{FACTS}/users/user-1/roles"),
        response=assignment(),
        model=RoleAssignmentRead,
    ),
    RemovedMethod(
        removed="unassign_role",
        replacement=call("permit.api.users.unassign_role", ASSIGNMENT),
        request=("DELETE", f"{FACTS}/users/user-1/roles"),
        response=None,
        model=None,
    ),
    RemovedMethod(
        removed="delete_role",
        replacement=call("permit.api.roles.delete", "admin"),
        request=("DELETE", f"{SCHEMA}/roles/admin"),
        response=None,
        model=None,
    ),
    RemovedMethod(
        removed="create_resource",
        replacement=call("permit.api.resources.create", NEW_RESOURCE),
        request=("POST", f"{SCHEMA}/resources"),
        response=resource("document"),
        model=ResourceRead,
    ),
    RemovedMethod(
        removed="create_resource",
        replacement=call("permit.api.resources.create", ResourceCreate(**NEW_RESOURCE)),
        request=("POST", f"{SCHEMA}/resources"),
        response=resource("document"),
        model=ResourceRead,
    ),
    RemovedMethod(
        removed="update_resource",
        replacement=call("permit.api.resources.update", "document", RESOURCE_CHANGES),
        request=("PATCH", f"{SCHEMA}/resources/document"),
        response=resource("document"),
        model=ResourceRead,
    ),
    RemovedMethod(
        removed="update_resource",
        replacement=call(
            "permit.api.resources.update", "document", ResourceUpdate(**RESOURCE_CHANGES)
        ),
        request=("PATCH", f"{SCHEMA}/resources/document"),
        response=resource("document"),
        model=ResourceRead,
    ),
    RemovedMethod(
        removed="delete_resource",
        replacement=call("permit.api.resources.delete", "document"),
        request=("DELETE", f"{SCHEMA}/resources/document"),
        response=None,
        model=None,
    ),
    RemovedMethod(
        removed="elements_login_as",
        replacement=call("permit.elements.login_as", "user-1", "tenant-1"),
        request=("POST", "/v2/auth/elements_login_as"),
        response=LOGIN,
        model=UserLoginAsResponse,
    ),
]


REMOVED = sorted({case.removed for case in CASES})

MODEL_INPUTS = (
    UserCreate,
    TenantCreate,
    TenantUpdate,
    RoleCreate,
    RoleUpdate,
    ResourceCreate,
    ResourceUpdate,
)


def case_id(case: RemovedMethod) -> str:
    """The removed method's name, with "-model" on the case that passes a model, not a dict."""
    if any(isinstance(arg, MODEL_INPUTS) for arg in case.replacement.args):
        return f"{case.removed}-model"
    return case.removed


async def _call_async(config: PermitConfig, target: Call) -> object:
    async with Permit(config) as client:
        method = attrgetter(target.path.removeprefix("permit."))(client)
        return await method(*target.args, **target.kwargs)


def call_on_new_client(config: PermitConfig, flavour: str, target: Call) -> object:
    """Call ``target`` on a new async or blocking client, then close it.

    ``target.path`` starts at the client: ``permit.api.users.get``. Each call gets its own copy
    of the arguments, so no case sees what another call did to them.
    """
    target = copy.deepcopy(target)
    if flavour == "async":
        return asyncio.run(_call_async(config, target))
    with SyncPermit(config) as client:
        method = attrgetter(target.path.removeprefix("permit."))(client)
        result = method(*target.args, **target.kwargs)
    assert not inspect.isawaitable(result)
    return result


def test_the_table_lists_the_21_removed_methods() -> None:
    assert len(REMOVED) == 21


@pytest.mark.parametrize("client_class", [PermitApiClient, SyncPermitApiClient])
def test_permit_api_has_no_method_of_its_own(client_class: type) -> None:
    """Every public attribute of ``permit.api`` is one of its APIs: no flat method is left."""
    public = [(name, value) for name, value in inspect.getmembers(client_class) if name[0] != "_"]

    assert public
    assert [name for name, value in public if not isinstance(value, property)] == []


@pytest.mark.parametrize("name", REMOVED)
def test_a_removed_method_raises_attribute_error_on_the_async_client(
    config: PermitConfig, name: str
) -> None:
    client = Permit(config)

    with pytest.raises(AttributeError, match=rf"has no attribute '{name}'"):
        getattr(client.api, name)


@pytest.mark.parametrize("name", REMOVED)
def test_a_removed_method_raises_attribute_error_on_the_blocking_client(
    config: PermitConfig, name: str
) -> None:
    with (
        SyncPermit(config) as client,
        pytest.raises(AttributeError, match=rf"has no attribute '{name}'"),
    ):
        getattr(client.api, name)


@pytest.mark.parametrize("flavour", ["async", "sync"])
@pytest.mark.parametrize("case", CASES, ids=[case_id(case) for case in CASES])
def test_the_replacement_sends_the_request_and_returns_the_model(
    httpserver: HTTPServer, config: PermitConfig, case: RemovedMethod, flavour: str
) -> None:
    http_method, path = case.request
    handler = httpserver.expect_request(path, method=http_method)
    if case.response is None:
        handler.respond_with_data("", status=204)
    else:
        handler.respond_with_json(case.response)

    result = call_on_new_client(config, flavour, case.replacement)

    assert [(request.method, request.path) for request, _ in httpserver.log] == [case.request]
    if case.model is None:
        assert result is None
    elif isinstance(case.response, list):
        assert isinstance(result, list)
        assert [type(item) for item in result] == [case.model] * len(case.response)
    else:
        assert type(result) is case.model
