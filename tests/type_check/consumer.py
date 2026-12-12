"""A consumer of the permit SDK, written the way its documentation uses it.

tests/test_typing_surface.py type-checks this file with mypy (see mypy.ini here) and
requires zero errors, so every call below must be both valid at runtime and accepted by
a type checker. The lines marked ``# type: ignore[...]`` are real mistakes that must stay
errors: with warn_unused_ignores, the check fails if one of them stops being reported.
"""

import ssl
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, TypeVar, assert_type
from uuid import UUID

import permit as permit_package
from permit import (
    Permit,
    PermitApiError,
    PermitConfig,
    TenantDetails,
    UserCreate,
    UserInput,
    UserRead,
)
from permit.api.elements import UserLoginAsResponse
from permit.api.models import (
    AccessRequestApproved,
    AccessRequestCanceled,
    AccessRequestDenied,
    AccessRequestRead,
    AccessRequestReview,
    BulkRoleAssignmentReport,
    ElementsUserInviteRead,
    ElementsUserInviteUpdate,
    GroupAddRole,
    GroupCreate,
    GroupRead,
    GroupReadSchema,
    PaginatedResultAccessRequestList,
    PaginatedResultGroupReadSchema,
    PaginatedResultRelationshipTupleDetailedRead,
    PaginatedResultResourceInstanceDetailedRead,
    PaginatedResultRoleAssignmentDetailedRead,
    PaginatedResultUserRead,
    PDPDataRefreshResponse,
    RequestStatus,
    ResourceAttributeCreate,
    ResourceAttributeRead,
    ResourceAttributeUpdate,
    RoleAssignmentCreate,
    RoleAssignmentRead,
    RoleCreate,
    RoleCreateBulk,
    RoleCreateBulkOperationResult,
    RoleRead,
    TaskResultEnvironmentRead,
    TaskStatus,
    TenantCreate,
    TenantRead,
    UserCreateBulkOperationResult,
    UserInviteStatus,
)
from permit.enforcement.enforcer import CheckQuery
from permit.pdp_api.models import RoleAssignment
from permit.sync import Permit as SyncPermit

if TYPE_CHECKING:
    from permit.pdp_api.pdp_api_client import SyncRoleAssignmentsApi

CONFIG = PermitConfig(token="permit_key_x", pdp="http://localhost:7766")

_Parameter = TypeVar("_Parameter")


def parameter_type(method: Callable[[_Parameter], object]) -> _Parameter:
    """Stands for the type of ``method``'s only parameter, for ``assert_type`` to compare.

    A dict argument type-checks against a bare ``dict`` parameter as well as against
    ``Dict[str, Any]``, so only the parameter's own type shows the difference, which
    pyright's strict mode reports as partially unknown.
    """
    raise NotImplementedError


async def async_client() -> None:
    permit = Permit(CONFIG)
    Permit(token="permit_key_x", pdp="http://localhost:7766")
    assert_type(permit.config, PermitConfig)
    Permit(token="permit_key_x", ssl_context=ssl.create_default_context())
    Permit(PermitConfig(token="permit_key_x", ssl_context=ssl.create_default_context()))
    assert_type(permit.config.ssl_context, ssl.SSLContext | None)

    assert_type(await permit.check("user", "read", "document"), bool)
    assert_type(
        await permit.check(
            {"key": "u", "attributes": {"dept": "eng"}},
            "read",
            {"type": "document", "tenant": "t1"},
        ),
        bool,
    )
    assert_type(await permit.check_url("u", "GET", "https://app.example.com/d/1", "t1"), bool)
    assert_type(
        await permit.check_url(
            {"key": "u", "attributes": {"dept": "eng"}},
            "post",
            "https://app.example.com/d",
            "t1",
            {"ip": "10.0.0.1"},
        ),
        bool,
    )
    assert_type(await permit.check_all_tenants("u", "read", "document"), list[TenantDetails])
    assert_type(
        await permit.check_all_tenants(
            {"key": "u", "attributes": {"dept": "eng"}},
            "read",
            {"type": "document", "key": "d1"},
            {"ip": "10.0.0.1"},
        ),
        list[TenantDetails],
    )
    assert_type(
        await permit.bulk_check([{"user": "u", "action": "read", "resource": "document"}]),
        list[bool],
    )
    assert_type(await permit.get_user_permissions("u"), dict[str, Any])
    assert_type(
        await permit.get_user_permissions("u", ["t1"], context={"ip": "10.0.0.1"}),
        dict[str, Any],
    )
    tenants = await permit.get_user_tenants("u")
    assert_type(tenants, list[TenantDetails])
    assert_type(tenants[0].key, str)
    assert_type(tenants[0].attributes, dict[str, Any])
    assert_type(
        await permit.get_user_tenants(
            {"key": "u", "attributes": {"dept": "eng"}}, context={"region": "eu"}
        ),
        list[TenantDetails],
    )

    # Optional model fields are optional to the type checker too.
    user = UserCreate(key="u")
    tenant = TenantCreate(key="t1", name="T1")
    role = RoleCreate(key="admin", name="Admin", permissions=["document:read"])
    # Email fields take a plain str, as they do at runtime.
    UserCreate(key="u", email="u@example.com")
    # UserInput takes each aliased field by name or by alias, as it does at runtime.
    UserInput(key="u", first_name="A", last_name="B")
    UserInput(key="u", firstName="A", lastName="B")

    # Every method that validates its arguments takes the model or an equivalent dict.
    assert_type(await permit.api.users.create(user), UserRead)
    assert_type(await permit.api.users.create({"key": "u2"}), UserRead)
    assignment = RoleAssignmentCreate(user="u", role="admin", tenant="t1")
    assert_type(await permit.api.users.assign_role(assignment), RoleAssignmentRead)
    assert_type(
        await permit.api.users.assign_role({"user": "u", "role": "admin", "tenant": "t1"}),
        RoleAssignmentRead,
    )
    assert_type(
        await permit.api.users.bulk_create([user, {"key": "u3"}]), UserCreateBulkOperationResult
    )
    assert_type(await permit.api.tenants.create(tenant), TenantRead)
    assert_type(await permit.api.tenants.create_user("t1", user), UserRead)
    assert_type(await permit.api.tenants.create_user("t1", {"key": "u6"}), UserRead)
    await permit.api.tenants.bulk_create([{"key": "t2", "name": "T2"}])
    assert_type(await permit.api.roles.create(role), RoleRead)
    await permit.api.resources.create(
        {"key": "document", "name": "Document", "actions": {"read": {}}}
    )
    assert_type(
        await permit.api.role_assignments.bulk_assign(
            [{"user": "u", "role": "admin", "tenant": "t1"}]
        ),
        BulkRoleAssignmentReport,
    )
    await permit.api.users.sync({"key": "u", "email": "u@example.com"})
    assert_type(
        await permit.api.groups.create({"group_instance_key": "eng", "group_tenant": "t1"}),
        GroupRead,
    )
    assert_type(await permit.api.groups.get("group:eng"), GroupReadSchema)
    group_role = GroupAddRole(role="editor", resource="doc", resource_instance="d1", tenant="t1")
    assert_type(await permit.api.groups.assign_role("eng", group_role), GroupRead)
    await permit.api.groups.remove_role("eng", group_role)
    detailed = await permit.api.role_assignments.list_detailed(user_key=["u", "v"], page=2)
    assert_type(detailed, PaginatedResultRoleAssignmentDetailedRead)
    assert_type(detailed.data[0].user.key, str)
    assert_type(
        await permit.api.resource_instances.list_detailed(search_key="doc-1"),
        PaginatedResultResourceInstanceDetailedRead,
    )
    assert_type(
        await permit.api.relationship_tuples.list_detailed(subject_key="folder:docs"),
        PaginatedResultRelationshipTupleDetailedRead,
    )
    refreshed = await permit.api.pdps.refresh("nightly import")
    assert_type(refreshed, PDPDataRefreshResponse)
    assert_type(refreshed.pdp_ids, list[UUID])
    user_attributes = permit.api.user_attributes
    assert_type(await user_attributes.list(page=2), list[ResourceAttributeRead])
    assert_type(
        await user_attributes.create({"key": "dept", "type": "string"}), ResourceAttributeRead
    )
    assert_type(await user_attributes.get("dept"), ResourceAttributeRead)
    assert_type(
        await user_attributes.update("dept", ResourceAttributeUpdate(description="Team")),
        ResourceAttributeRead,
    )
    assert_type(await user_attributes.delete("dept"), None)
    bulk_role = RoleCreateBulk(key="admin", name="Admin", permissions=["document:read"])
    assert_type(
        await permit.api.roles.bulk_replace([bulk_role, {"key": "viewer", "name": "Viewer"}]),
        RoleCreateBulkOperationResult,
    )
    invite_update = ElementsUserInviteUpdate(
        key=None,
        status=UserInviteStatus.pending,
        email="u@example.com",
        first_name=None,
        last_name=None,
        role_id=UUID(int=1),
        tenant_id=UUID(int=2),
        resource_instance_id=None,
    )
    assert_type(await permit.api.user_invites.update("i1", invite_update), ElementsUserInviteRead)
    # One PDP configuration, by the UUID refresh() returns or by its string form.
    assert_type(await permit.api.pdps.refresh_pdp(refreshed.pdp_ids[0]), PDPDataRefreshResponse)
    assert_type(
        await permit.api.pdps.refresh_pdp(str(refreshed.pdp_ids[0]), "import", shard_id=0),
        PDPDataRefreshResponse,
    )
    copy = {"target_env": {"new": {"key": "staging", "name": "Staging"}}}
    task = await permit.api.environments.copy_async("web", "dev", copy, wait=30)
    assert_type(task, TaskResultEnvironmentRead)
    assert_type(task.status, TaskStatus)
    polled = await permit.api.environments.get_copy_result("web", "dev", task.task_id, wait=0.5)
    assert_type(polled, TaskResultEnvironmentRead)
    # An access request's scope is named by keyword: the element, and the user and the tenant
    # the call acts as.
    access_requests = permit.api.access_requests
    filed = await access_requests.create(
        {"access_request_details": {"tenant": "t1", "role": "auditor"}, "reason": "Audit"},
        elements_config_key="approvals",
        user_key="u",
        tenant_key="t1",
    )
    assert_type(filed, AccessRequestRead)
    assert_type(filed.status, RequestStatus)
    pending = await access_requests.list(
        elements_config_key="approvals", user_key="r", tenant_key="t1", status=RequestStatus.pending
    )
    assert_type(pending, PaginatedResultAccessRequestList)
    assert_type(
        await access_requests.get(
            filed.id, elements_config_key="approvals", user_key="r", tenant_key="t1"
        ),
        AccessRequestRead,
    )
    approved = await access_requests.approve(
        pending.data[0].id,
        AccessRequestReview(reviewer_comment="Welcome"),
        elements_config_key="approvals",
        user_key="r",
        tenant_key="t1",
    )
    assert_type(approved, AccessRequestApproved)
    assert_type(
        await access_requests.deny(
            filed.id, {}, elements_config_key="approvals", user_key="r", tenant_key="t1"
        ),
        AccessRequestDenied,
    )
    assert_type(
        await access_requests.cancel(
            filed.id, elements_config_key="approvals", user_key="u", tenant_key="t1"
        ),
        AccessRequestCanceled,
    )
    assert_type(
        await access_requests.update_reviewer(
            filed.id,
            {"role": "viewer"},
            elements_config_key="approvals",
            user_key="r",
            tenant_key="t1",
        ),
        AccessRequestRead,
    )

    # A list built before a bulk call is accepted too, whether of models or of dicts.
    users = [UserCreate(key=key) for key in ("u4", "u5")]
    await permit.api.users.bulk_create(users)
    tenant_dicts: list[dict[str, Any]] = [{"key": "t3", "name": "T3"}]
    await permit.api.tenants.bulk_create(tenant_dicts)
    bulk_roles = [RoleCreateBulk(key=key, name=key) for key in ("r1", "r2")]
    await permit.api.roles.bulk_replace(bulk_roles)
    assignments = [
        RoleAssignmentCreate(user=key, role="admin", tenant="t1") for key in ("u4", "u5")
    ]
    await permit.api.role_assignments.bulk_assign(assignments)

    # Results are pydantic v1 models under either pydantic major.
    fetched = await permit.api.users.get("u")
    assert_type(fetched.dict(), dict[str, Any])
    assert_type(fetched.key, str)
    assert_type(fetched.email, str | None)

    try:
        await permit.api.users.get("missing")
    except PermitApiError as error:
        assert_type(error.status_code, int)


def dict_parameters(query: CheckQuery) -> None:
    permit = Permit(CONFIG)
    sync_permit = SyncPermit(CONFIG)

    assert_type(query["user"], dict[str, Any] | str)
    assert_type(query["resource"], dict[str, Any] | str)
    assert_type(parameter_type(permit.api.users.sync), UserCreate | dict[str, Any])
    assert_type(parameter_type(sync_permit.api.users.sync), UserCreate | dict[str, Any])
    assert_type(parameter_type(sync_permit.api.groups.create), GroupCreate | dict[str, Any])
    assert_type(
        parameter_type(sync_permit.api.user_attributes.create),
        ResourceAttributeCreate | dict[str, Any],
    )


def sync_client() -> None:
    permit = SyncPermit(CONFIG)
    SyncPermit(token="permit_key_x", ssl_context=ssl.create_default_context())
    SyncPermit(PermitConfig(token="permit_key_x", ssl_context=ssl.create_default_context()))

    assert_type(permit.check("user", "read", "document"), bool)
    assert_type(permit.check_url("u", "GET", "https://app.example.com/d/1", "t1"), bool)
    assert_type(permit.check_all_tenants("u", "read", "document:d1"), list[TenantDetails])
    assert_type(permit.get_user_permissions("u"), dict[str, Any])
    assert_type(permit.get_user_permissions("u", context={"ip": "10.0.0.1"}), dict[str, Any])
    assert_type(permit.get_user_tenants("u"), list[TenantDetails])
    assert_type(permit.get_user_tenants({"key": "u"}, {"region": "eu"}), list[TenantDetails])
    assert_type(permit.api.users.get("u"), UserRead)
    assert_type(permit.api.users.list(), PaginatedResultUserRead)
    assert_type(permit.api.tenants.create(TenantCreate(key="t1", name="T1")), TenantRead)
    assert_type(permit.api.tenants.list(), list[TenantRead])
    assert_type(permit.api.tenants.create_user("t1", {"key": "u6"}), UserRead)
    assert_type(permit.api.tenants.create_user("t1", UserCreate(key="u7")), UserRead)
    assert_type(permit.api.users.create({"key": "u2"}), UserRead)
    permit.api.users.assign_role({"user": "u", "role": "admin", "tenant": "t1"})
    permit.api.users.bulk_create([UserCreate(key="u3"), {"key": "u4"}])
    users: list[UserCreate] = [UserCreate(key="u5")]
    permit.api.users.bulk_replace(users)
    assert_type(permit.api.groups.list(), PaginatedResultGroupReadSchema)
    assert_type(
        permit.api.role_assignments.list_detailed(tenant_key="t1"),
        PaginatedResultRoleAssignmentDetailedRead,
    )
    assert_type(
        permit.api.resource_instances.list_detailed(),
        PaginatedResultResourceInstanceDetailedRead,
    )
    assert_type(
        permit.api.relationship_tuples.list_detailed(per_page=10),
        PaginatedResultRelationshipTupleDetailedRead,
    )
    assert_type(permit.api.pdps.refresh(), PDPDataRefreshResponse)
    assert_type(permit.api.pdps.refresh(reason="sync").update_id, UUID)
    assert_type(permit.api.pdps.refresh_pdp("pdp-config-id").pdp_ids, list[UUID])
    task = permit.api.environments.copy_async("web", "dev", {"target_env": {"existing": "prod"}})
    assert_type(task, TaskResultEnvironmentRead)
    assert_type(
        permit.api.environments.get_copy_result("web", "dev", task.task_id),
        TaskResultEnvironmentRead,
    )
    assert_type(permit.api.groups.assign_user("eng", "u", "t1"), GroupRead)
    assert_type(permit.api.user_attributes.list(), list[ResourceAttributeRead])
    assert_type(permit.api.user_attributes.get("dept"), ResourceAttributeRead)
    assert_type(
        permit.api.user_attributes.update("dept", {"description": None}), ResourceAttributeRead
    )
    assert_type(permit.api.user_attributes.delete("dept"), None)
    assert_type(
        permit.api.roles.bulk_replace([{"key": "admin", "name": "Admin"}]),
        RoleCreateBulkOperationResult,
    )
    assert_type(
        permit.api.user_invites.update(
            "i1",
            {
                "key": "u",
                "status": "pending",
                "email": "u@example.com",
                "first_name": None,
                "last_name": None,
                "role_id": "00000000-0000-4000-8000-000000000001",
                "tenant_id": "00000000-0000-4000-8000-000000000002",
                "resource_instance_id": None,
            },
        ),
        ElementsUserInviteRead,
    )
    assert_type(
        permit.api.groups.assign_group("group:leads", {"group_instance_key": "eng"}), GroupRead
    )
    request_id = UUID(int=3)
    access_requests = permit.api.access_requests
    assert_type(
        access_requests.list(
            elements_config_key="approvals", user_key="r", tenant_key="t1", page=2
        ),
        PaginatedResultAccessRequestList,
    )
    # The scope takes ids as the models give them, UUIDs, as well as keys.
    access_requests.list(
        elements_config_key="approvals",
        user_key=UUID(int=4),
        tenant_key=permit.api.tenants.get("t1").id,
    )
    assert_type(
        access_requests.get(
            request_id, elements_config_key="approvals", user_key="r", tenant_key="t1"
        ),
        AccessRequestRead,
    )
    assert_type(
        access_requests.create(
            {"access_request_details": {"tenant": "t1", "role": "auditor"}},
            elements_config_key="approvals",
            user_key="u",
            tenant_key="t1",
        ),
        AccessRequestRead,
    )
    assert_type(
        access_requests.approve(
            request_id, {}, elements_config_key="approvals", user_key="r", tenant_key="t1"
        ),
        AccessRequestApproved,
    )
    assert_type(
        access_requests.deny(
            request_id,
            {"reviewer_comment": "No"},
            elements_config_key="approvals",
            user_key="r",
            tenant_key="t1",
        ),
        AccessRequestDenied,
    )
    assert_type(
        access_requests.cancel(
            request_id, elements_config_key="approvals", user_key="u", tenant_key="t1"
        ),
        AccessRequestCanceled,
    )
    assert_type(
        access_requests.update_reviewer(
            request_id,
            AccessRequestReview(reviewer_comment="Later"),
            elements_config_key="approvals",
            user_key="r",
            tenant_key="t1",
        ),
        AccessRequestRead,
    )
    ticket = permit.elements.login_as("u", "t1")
    assert_type(ticket, UserLoginAsResponse)
    assert_type(ticket.element_bearer_token, str | None)
    pdp_role_assignments: SyncRoleAssignmentsApi = permit.pdp_api.role_assignments
    assert_type(pdp_role_assignments.list(), list[RoleAssignment])
    for listed in permit.api.users.list().data:
        assert_type(listed.key, str)


async def async_client_lifecycle() -> None:
    async with Permit(CONFIG) as permit:
        assert_type(permit, Permit)
        assert_type(await permit.check("user", "read", "document"), bool)
    await permit.close()


def sync_client_lifecycle() -> None:
    with SyncPermit(CONFIG) as permit:
        assert_type(permit, SyncPermit)
        assert_type(permit.check("user", "read", "document"), bool)
    permit.close()


async def mistakes_stay_errors() -> None:
    permit = Permit(CONFIG)
    sync_permit = SyncPermit(CONFIG)

    # A required field is still required.
    UserCreate()  # type: ignore[call-arg]
    PermitConfig()  # type: ignore[call-arg]
    # The trust store is an ssl.SSLContext: no flag turns verification off, and a CA
    # bundle path is not a second way to name one.
    PermitConfig(token="permit_key_x", ssl_context=False)  # type: ignore[arg-type]
    PermitConfig(token="permit_key_x", ssl_context="/etc/ssl/cert.pem")  # type: ignore[arg-type]
    # Accepting both spellings of an aliased field does not mean accepting any name.
    UserInput(key="u", firstname="A")  # type: ignore[call-arg]
    # Accepting dicts does not mean accepting anything.
    await permit.api.users.create("u")  # type: ignore[arg-type]
    await permit.api.tenants.create_user("t1", "u")  # type: ignore[arg-type]
    # The users' attributes are not those of another resource: no resource argument.
    await permit.api.user_attributes.get("__user", "dept")  # type: ignore[call-arg]
    # A bulk replace takes a list of roles, not one role, and a role of its own model.
    await permit.api.roles.bulk_replace({"key": "admin", "name": "Admin"})  # type: ignore[arg-type]
    await permit.api.roles.bulk_replace([RoleCreate(key="a", name="A")])  # type: ignore[list-item]
    # The detailed lists take their filters as keywords only.
    await permit.api.role_assignments.list_detailed("u")  # type: ignore[call-arg]
    sync_permit.api.resource_instances.list_detailed(1, 100)  # type: ignore[call-arg]
    # So do a copy task's wait and a PDP refresh's shard.
    await permit.api.environments.get_copy_result("web", "dev", "t", 5)  # type: ignore[call-arg]
    sync_permit.api.pdps.refresh_pdp("pdp-config-id", None, 0)  # type: ignore[call-arg]
    # permit 4.0 removed the flat methods of permit.api: each API has its own attribute.
    await permit.api.get_user("u")  # type: ignore[attr-defined]
    sync_permit.api.create_tenant({"key": "t4", "name": "T4"})  # type: ignore[attr-defined]
    # An access request's scope is keyword-only, so a user, a tenant and an element cannot
    # be swapped by position; and the request is named by its id, a UUID.
    access_requests = permit.api.access_requests
    await access_requests.cancel(UUID(int=3), "approvals", "u", "t1")  # type: ignore[call-arg]
    sync_permit.api.access_requests.get(
        "latest",  # type: ignore[arg-type]
        elements_config_key="approvals",
        user_key="r",
        tenant_key="t1",
    )
    # check_url() needs the tenant: the PDP has no default for it.
    await permit.check_url("u", "GET", "https://app.example.com/d/1")  # type: ignore[call-arg]
    # SDK models are pydantic v1 models, so the pydantic v2 API does not exist on them.
    UserCreate(key="u").model_dump()  # type: ignore[attr-defined]
    # The blocking client returns values, not awaitables.
    await sync_permit.api.users.get("u")  # type: ignore[misc]
    await sync_permit.get_user_tenants("u")  # type: ignore[misc]
    await sync_permit.check_all_tenants("u", "read", "document")  # type: ignore[misc]
    await sync_permit.close()  # type: ignore[func-returns-value, misc]
    # The async client returns awaitables, not values.
    _ = permit.api.users.get("u").email  # type: ignore[attr-defined]
    permit.close()  # type: ignore[unused-coroutine]
    # Each client has the context manager of its kind only.
    with permit:  # type: ignore[attr-defined]
        pass
    async with sync_permit:  # type: ignore[misc]
        pass
    # permit 4.0 removed PermitException: catch PermitConnectionError (PermitError catches more).
    _ = permit_package.PermitException  # type: ignore[attr-defined]
    _ = permit_package.exceptions.PermitException  # type: ignore[attr-defined]
    # permit 4.0 removed tenants.add_user(): create_user() creates the user in the tenant.
    await permit.api.tenants.add_user("t1", {"key": "u6"})  # type: ignore[attr-defined]
    sync_permit.api.tenants.add_user("t1", {"key": "u6"})  # type: ignore[attr-defined]
    # permit 4.0 removed the detailed_key argument of resource_instances.list(), and its
    # search_key is keyword only: list_detailed() lists the detailed instances.
    await permit.api.resource_instances.list(detailed_key=True)  # type: ignore[call-arg]
    instances, detailed = sync_permit.api.resource_instances, True
    instances.list(1, 100, None, None, detailed)  # type: ignore[call-arg, arg-type]
    # permit 4.0 removed log.log_as_json (json): the SDK's records take the sinks' format.
    _ = permit.config.log.log_as_json  # type: ignore[attr-defined]
    # permit 4.0 removed the old names of the models the API schema renamed.
    _ = permit_package.PermitBackendSchemasSchemaOpalDataUserData  # type: ignore[attr-defined]
    _ = permit_package.PaginatedResultAccessRequestRead  # type: ignore[attr-defined]
