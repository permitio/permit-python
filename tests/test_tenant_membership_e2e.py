"""Tenant membership against the Permit API and a container PDP (PER-16678).

``tenants.create_user`` creates a user as a member of one tenant, with no role there. The
user must be new: the API answers 409 for a key that already exists, so it does not add
an existing user to another tenant. ``tenants.delete_tenant_user`` removes the user from
the tenant, with or without a role there: their tenant-level roles, their roles on the
tenant's resource instances and their membership. It answers 404 when the user has none
of these in the tenant. A user who still has a role or a membership in another tenant
stays; the API deletes a user left with none of these anywhere.

``get_user_tenants`` asks the PDP for the user's tenants. The PDP lists the tenants in
which the user holds a role assigned in the tenant, with each tenant's attributes; a
member with no role in a tenant is not listed. The tests that call it pin the container
PDP's answer, so they skip when the PDP in use is the hosted cloud PDP (conftest.py's
``container_pdp`` fixture); ``tests/test_cloud_pdp_e2e.py`` checks the cloud PDP's.

Each test makes its own tenants, roles, users and resource instances in the environment
the API key belongs to.
Every key is unique to the run, and every delete is registered before the create it
undoes, so a test that fails part way still removes what it made. Teardown runs in
reverse order of registration, and a 404 there counts as success.
"""

import functools
import time
from collections.abc import AsyncIterator, Callable
from contextlib import AsyncExitStack, ExitStack
from typing import Any, Final, TypeVar

import pytest

from permit import Permit, User, UserCreate, UserRead
from permit.exceptions import PermitApiError
from permit.sync import Permit as SyncPermit
from tests.utils import (
    delete_quietly,
    delete_quietly_blocking,
    poll_for,
    unique_key,
)

pytestmark = pytest.mark.e2e

NOT_FOUND: Final[int] = 404
CONFLICT: Final[int] = 409
REGION: Final[dict[str, Any]] = {"region": "eu"}
READ: Final[str] = "read"
# The role the document type grants on its instances.
EDITOR: Final[str] = "editor"
DOCUMENT_KEY: Final[str] = "readme"

# Writes reach the PDP asynchronously. The bound is reached only when an answer never
# converges; polling returns as soon as it does.
PROPAGATION_TIMEOUT: Final[float] = 60.0
POLL_INTERVAL: Final[float] = 0.5

settled = functools.partial(poll_for, timeout=PROPAGATION_TIMEOUT, interval=POLL_INTERVAL)

T = TypeVar("T")


@pytest.fixture
async def teardown() -> AsyncIterator[AsyncExitStack]:
    """The deletes a test registers, run once the test ends."""
    async with AsyncExitStack() as stack:
        yield stack


async def create_tenant(
    permit: Permit, teardown: AsyncExitStack, name: str, attributes: dict[str, Any] | None = None
) -> str:
    """Create a tenant with a unique key, its delete registered first, and return the key."""
    key = unique_key(name)
    teardown.push_async_callback(
        delete_quietly, functools.partial(permit.api.tenants.delete, key), f"tenant '{key}'"
    )
    tenant: dict[str, Any] = {"key": key, "name": key}
    if attributes is not None:
        tenant["attributes"] = attributes
    await permit.api.tenants.create(tenant)
    return key


async def create_role(permit: Permit, teardown: AsyncExitStack) -> str:
    """Create a role with a unique key, its delete registered first, and return the key."""
    key = unique_key("member-role")
    teardown.push_async_callback(
        delete_quietly, functools.partial(permit.api.roles.delete, key), f"role '{key}'"
    )
    await permit.api.roles.create({"key": key, "name": key})
    return key


async def create_document(permit: Permit, teardown: AsyncExitStack, tenant: str) -> str:
    """Create a document type with an ``editor`` role, and one document in the tenant.

    Both deletes are registered first. Returns the document as ``"<type>:<key>"``.
    """
    document_type = unique_key("member-doc")
    teardown.push_async_callback(
        delete_quietly,
        functools.partial(permit.api.resources.delete, document_type),
        f"resource '{document_type}'",
    )
    await permit.api.resources.create(
        {
            "key": document_type,
            "name": document_type,
            "actions": {READ: {}},
            "roles": {EDITOR: {"name": "Editor", "permissions": [READ]}},
        }
    )
    document = f"{document_type}:{DOCUMENT_KEY}"
    teardown.push_async_callback(
        delete_quietly,
        functools.partial(permit.api.resource_instances.delete, document),
        f"resource instance '{document}'",
    )
    await permit.api.resource_instances.create(
        {"key": DOCUMENT_KEY, "resource": document_type, "tenant": tenant}
    )
    return document


def register_user_delete(permit: Permit, teardown: AsyncExitStack, user_key: str) -> None:
    """Register the delete of a user that ``create_user`` is about to create."""
    teardown.push_async_callback(
        delete_quietly, functools.partial(permit.api.users.delete, user_key), f"user '{user_key}'"
    )


async def assign_role(
    permit: Permit,
    teardown: AsyncExitStack,
    user_key: str,
    role: str,
    tenant: str,
    *,
    resource_instance: str | None = None,
) -> None:
    """Give the user a role in the tenant, its removal registered first.

    With ``resource_instance``, the role is on that instance of the tenant instead.
    """
    assignment = {"user": user_key, "role": role, "tenant": tenant}
    if resource_instance is not None:
        assignment["resource_instance"] = resource_instance
    teardown.push_async_callback(
        delete_quietly,
        functools.partial(permit.api.users.unassign_role, assignment),
        f"role assignment {assignment}",
    )
    await permit.api.users.assign_role(assignment)


def tenant_roles(user: UserRead) -> list[tuple[str, list[str]]]:
    """The tenants the API lists the user in, each with the roles the user holds there."""
    return [(tenant.tenant, tenant.roles) for tenant in user.associated_tenants or []]


async def tenants_of(
    permit: Permit, user: User, context: dict[str, Any] | None = None
) -> dict[str, Any]:
    """What ``get_user_tenants`` answers for the user, as ``{tenant key: attributes}``.

    A mapping, because the order the PDP lists the tenants in is not part of the answer.
    """
    tenants = await permit.get_user_tenants(user, context=context)
    return {tenant.key: tenant.attributes for tenant in tenants}


def poll_for_blocking(fetch: Callable[[], T], expected: T) -> T:
    """``poll_for`` for the blocking client, with this module's bounds."""
    deadline = time.monotonic() + PROPAGATION_TIMEOUT
    answer = fetch()
    while answer != expected and time.monotonic() < deadline:
        time.sleep(POLL_INTERVAL)
        answer = fetch()
    return answer


async def test_create_user_creates_a_member_with_no_role(
    permit: Permit, teardown: AsyncExitStack
) -> None:
    tenants = permit.api.tenants
    tenant = await create_tenant(permit, teardown, "member-tenant")
    other_tenant = await create_tenant(permit, teardown, "other-tenant")
    role = await create_role(permit, teardown)
    user_key = unique_key("member")
    register_user_delete(permit, teardown, user_key)

    async def members_of(tenant_key: str) -> list[tuple[str, list[tuple[str, list[str]]]]]:
        listed = await tenants.list_tenant_users(tenant_key)
        return [(user.key, tenant_roles(user)) for user in listed.data]

    async def roles_in(tenant_key: str) -> list[tuple[str, str | None]]:
        """The user's role assignments in the tenant, as ``(role, resource instance)``."""
        assignments = await permit.api.role_assignments.list(
            user_key=user_key, tenant_key=tenant_key
        )
        return [(assignment.role, assignment.resource_instance) for assignment in assignments]

    member = await tenants.create_user(
        tenant,
        UserCreate(
            key=user_key,
            email=f"{user_key}@example.com",
            first_name="Ada",
            last_name="Lovelace",
            attributes={"department": "eng"},
        ),
    )

    assert member.key == user_key
    assert member.email == f"{user_key}@example.com"
    assert (member.first_name, member.last_name) == ("Ada", "Lovelace")
    assert member.attributes == {"department": "eng"}
    assert tenant_roles(member) == [(tenant, [])]
    assert member.roles == []
    listed = await tenants.list_tenant_users(tenant)
    assert [(user.key, tenant_roles(user), user.roles) for user in listed.data] == [
        (user_key, [(tenant, [])], [])
    ]
    assert listed.total_count == 1
    assert (await tenants.list_tenant_users(other_tenant)).data == []

    # The API creates the user, so a key that already exists is refused rather than added
    # to the other tenant.
    with pytest.raises(PermitApiError) as existing_user:
        await tenants.create_user(other_tenant, {"key": user_key})
    assert existing_user.value.status_code == CONFLICT
    assert (await tenants.list_tenant_users(other_tenant)).data == []

    missing_tenant = unique_key("missing-tenant")
    unadded_key = unique_key("member")
    register_user_delete(permit, teardown, unadded_key)
    with pytest.raises(PermitApiError) as no_tenant:
        await tenants.create_user(missing_tenant, {"key": unadded_key})
    assert no_tenant.value.status_code == NOT_FOUND

    await assign_role(permit, teardown, user_key, role, other_tenant)
    # The member holds no role in the tenant: delete_tenant_user removes the membership.
    await tenants.delete_tenant_user(tenant, user_key)

    # The user still holds a role in the other tenant, so the API keeps the user.
    assert await members_of(tenant) == []
    assert await members_of(other_tenant) == [(user_key, [(other_tenant, [role])])]
    with pytest.raises(PermitApiError) as nothing_left:
        await tenants.delete_tenant_user(tenant, user_key)
    assert nothing_left.value.status_code == NOT_FOUND

    # A role on one of the tenant's resource instances is removed with the user too.
    document = await create_document(permit, teardown, tenant)
    await assign_role(permit, teardown, user_key, EDITOR, tenant, resource_instance=document)
    assert await roles_in(tenant) == [(EDITOR, document)]
    await tenants.delete_tenant_user(tenant, user_key)

    assert await roles_in(tenant) == []
    assert await members_of(tenant) == []
    assert await members_of(other_tenant) == [(user_key, [(other_tenant, [role])])]

    await tenants.delete_tenant_user(other_tenant, user_key)

    # No role and no membership is left in any tenant, so the API deleted the user.
    assert await members_of(other_tenant) == []
    with pytest.raises(PermitApiError) as deleted_user:
        await permit.api.users.get(user_key)
    assert deleted_user.value.status_code == NOT_FOUND
    with pytest.raises(PermitApiError) as removed_twice:
        await tenants.delete_tenant_user(other_tenant, user_key)
    assert removed_twice.value.status_code == NOT_FOUND


@pytest.mark.usefixtures("container_pdp")
async def test_get_user_tenants_lists_the_tenants_the_user_holds_a_role_in(
    permit: Permit, teardown: AsyncExitStack
) -> None:
    member_tenant = await create_tenant(permit, teardown, "member-tenant", attributes=REGION)
    role_tenant = await create_tenant(permit, teardown, "role-tenant")
    outside_tenant = await create_tenant(permit, teardown, "outside-tenant")
    role = await create_role(permit, teardown)
    user_key = unique_key("member")
    register_user_delete(permit, teardown, user_key)
    answered: set[str] = set()

    async def user_tenants(
        user: User = user_key, context: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        tenants = await tenants_of(permit, user, context)
        answered.update(tenants)
        return tenants

    await permit.api.tenants.create_user(member_tenant, {"key": user_key})
    await assign_role(permit, teardown, user_key, role, role_tenant)

    # The user is a member of both tenants, and holds a role in one of them only.
    expected: dict[str, Any] = {role_tenant: {}}
    assert await settled(user_tenants, expected=expected) == expected

    await assign_role(permit, teardown, user_key, role, member_tenant)

    expected = {member_tenant: REGION, role_tenant: {}}
    assert await settled(user_tenants, expected=expected) == expected
    # The answer depends on the user's key alone: the user's attributes and the query's
    # context do not change it.
    with_attributes: dict[str, Any] = {"key": user_key, "attributes": {"department": "eng"}}
    assert await settled(lambda: user_tenants(with_attributes), expected=expected) == expected
    assert (
        await settled(lambda: user_tenants(user_key, {"source": "e2e"}), expected=expected)
        == expected
    )

    await permit.api.tenants.delete_tenant_user(member_tenant, user_key)

    expected = {role_tenant: {}}
    assert await settled(user_tenants, expected=expected) == expected

    await permit.api.tenants.delete_tenant_user(role_tenant, user_key)

    expected = {}
    assert await settled(user_tenants, expected=expected) == expected
    assert outside_tenant not in answered


@pytest.mark.usefixtures("container_pdp")
def test_the_blocking_client_adds_a_member_and_lists_their_tenants(
    sync_permit: SyncPermit,
) -> None:
    api = sync_permit.api
    tenant = unique_key("member-tenant")
    role = unique_key("member-role")
    user_key = unique_key("member")

    def user_tenants() -> dict[str, Any]:
        return {found.key: found.attributes for found in sync_permit.get_user_tenants(user_key)}

    with ExitStack() as teardown:
        teardown.callback(
            delete_quietly_blocking,
            functools.partial(api.tenants.delete, tenant),
            f"tenant '{tenant}'",
        )
        api.tenants.create({"key": tenant, "name": tenant, "attributes": REGION})
        teardown.callback(
            delete_quietly_blocking, functools.partial(api.roles.delete, role), f"role '{role}'"
        )
        api.roles.create({"key": role, "name": role})
        teardown.callback(
            delete_quietly_blocking,
            functools.partial(api.users.delete, user_key),
            f"user '{user_key}'",
        )

        member = api.tenants.create_user(tenant, {"key": user_key})

        assert member.key == user_key
        assert tenant_roles(member) == [(tenant, [])]
        assignment = {"user": user_key, "role": role, "tenant": tenant}
        teardown.callback(
            delete_quietly_blocking,
            functools.partial(api.users.unassign_role, assignment),
            f"role assignment {assignment}",
        )
        api.users.assign_role(assignment)
        listed = api.tenants.list_tenant_users(tenant)
        assert [(user.key, tenant_roles(user)) for user in listed.data] == [
            (user_key, [(tenant, [role])])
        ]
        expected: dict[str, Any] = {tenant: REGION}
        assert poll_for_blocking(user_tenants, expected) == expected

        api.tenants.delete_tenant_user(tenant, user_key)

        assert api.tenants.list_tenant_users(tenant).data == []
        expected = {}
        assert poll_for_blocking(user_tenants, expected) == expected
