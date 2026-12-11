"""permit.check_all_tenants() against the Permit API and a container PDP (PER-20717).

``check_all_tenants()`` asks the PDP in which tenants a user may perform an action on a
resource. The PDP makes the ``check()`` decision in each tenant in turn, so a tenant the
call's resource names changes nothing, and lists the tenants it allows, each with its key
and attributes.

Only a container PDP serves the route, so the tests skip when the PDP in use is the hosted
cloud PDP (conftest.py's ``container_pdp`` fixture); ``tests/test_cloud_pdp_e2e.py`` checks
the cloud PDP's 404 for it.

The test makes its own resource type, role, tenants and users in the environment the API
key belongs to. Every key is unique to the run, and every delete is registered before the
create it undoes, so a test that fails part way still removes what it made. Teardown runs in
reverse order of registration, and a 404 there counts as success.
"""

import functools
from contextlib import AsyncExitStack
from typing import Any, Final

import pytest

from permit import Permit, Resource, User
from permit.api.resources import ResourcesApi
from permit.api.roles import RolesApi
from permit.api.tenants import TenantsApi
from permit.api.users import UsersApi
from permit.sync import Permit as SyncPermit
from tests.utils import delete_quietly, poll_for, unique_key

pytestmark = [pytest.mark.e2e, pytest.mark.usefixtures("container_pdp")]

# Writes reach the PDP asynchronously. The bound is reached only when an answer never
# converges; polling returns as soon as it does.
PROPAGATION_TIMEOUT: Final[float] = 120.0
POLL_INTERVAL: Final[float] = 1.0
REGION: Final[dict[str, Any]] = {"region": "eu"}

settled = functools.partial(poll_for, timeout=PROPAGATION_TIMEOUT, interval=POLL_INTERVAL)


async def create(
    teardown: AsyncExitStack,
    api: ResourcesApi | RolesApi | TenantsApi | UsersApi,
    key: str,
    data: dict[str, Any],
) -> None:
    """Create an object through ``api``, its delete registered first."""
    teardown.push_async_callback(delete_quietly, functools.partial(api.delete, key), key)
    await api.create({"key": key, **data})


async def test_check_all_tenants_lists_the_tenants_the_user_is_allowed_in(
    permit: Permit, sync_permit: SyncPermit, teardown: AsyncExitStack
) -> None:
    resource = unique_key("all-tenants-document")
    role = unique_key("all-tenants-reader")
    gold_tenant = unique_key("all-tenants-gold")
    plain_tenant = unique_key("all-tenants-plain")
    outside_tenant = unique_key("all-tenants-outside")
    reader = unique_key("all-tenants-reader-user")
    outsider = unique_key("all-tenants-outsider")
    await create(
        teardown,
        permit.api.resources,
        resource,
        {"name": resource, "actions": {"read": {}, "delete": {}}},
    )
    await create(
        teardown, permit.api.roles, role, {"name": role, "permissions": [f"{resource}:read"]}
    )
    await create(
        teardown, permit.api.tenants, gold_tenant, {"name": gold_tenant, "attributes": REGION}
    )
    await create(teardown, permit.api.tenants, plain_tenant, {"name": plain_tenant})
    await create(teardown, permit.api.tenants, outside_tenant, {"name": outside_tenant})
    await create(teardown, permit.api.users, reader, {})
    await create(teardown, permit.api.users, outsider, {})
    await permit.api.users.assign_role({"user": reader, "role": role, "tenant": gold_tenant})
    await permit.api.users.assign_role({"user": reader, "role": role, "tenant": plain_tenant})

    async def allowed(
        user: User = reader, action: str = "read", on: Resource = resource
    ) -> dict[str, dict[str, Any]]:
        tenants = await permit.check_all_tenants(user, action, on)
        return {tenant.key: tenant.attributes for tenant in tenants}

    expected = {gold_tenant: REGION, plain_tenant: {}}
    assert await settled(allowed, expected=expected) == expected
    # The decisions check() makes in each tenant.
    assert await permit.check(reader, "read", {"type": resource, "tenant": gold_tenant}) is True
    assert await permit.check(reader, "read", {"type": resource, "tenant": outside_tenant}) is False
    # RBAC decides on the resource type, so any instance of it gets the same answer, and the
    # PDP decides in every tenant whatever tenant the resource names.
    assert await allowed(on=f"{resource}:readme") == expected
    assert await allowed(on={"type": resource, "tenant": outside_tenant}) == expected
    assert await allowed({"key": reader, "attributes": {"department": "eng"}}) == expected
    # The role grants read only, and the outsider has no role anywhere.
    assert await allowed(action="delete") == {}
    assert await allowed(outsider) == {}
    assert {
        tenant.key: tenant.attributes
        for tenant in sync_permit.check_all_tenants(reader, "read", resource)
    } == expected
    assert sync_permit.check_all_tenants(outsider, "read", resource) == []

    await permit.api.users.unassign_role({"user": reader, "role": role, "tenant": plain_tenant})

    expected = {gold_tenant: REGION}
    assert await settled(allowed, expected=expected) == expected
