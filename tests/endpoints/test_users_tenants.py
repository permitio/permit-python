import uuid

import pytest
from loguru import logger

from permit import Permit, RoleCreate, TenantCreate, UserCreate
from permit.api.models import RoleAssignmentCreate, RoleAssignmentRemove
from permit.exceptions import PermitApiError

pytestmark = pytest.mark.e2e

USER_A = UserCreate(
    key=str(uuid.uuid4()),
    email="alice@permit.io",
    first_name="Alice",
    last_name="Smith",
    attributes={"age": 35},
)
USER_B = UserCreate(
    key=str(uuid.uuid4()),
    email="john@permit.io",
    first_name="John",
    last_name="Doe",
    attributes={"age": 27},
)
USER_BB = UserCreate(
    key=USER_B.key,
    email="john@apple.com",
    first_name="John",
    last_name="Appleseed",
    attributes={"age": 27},
)
USER_C = UserCreate(
    key=str(uuid.uuid4()),
    email="jane@permit.io",
    first_name="Jane",
    last_name="Doe",
    attributes={"age": 25},
)

TENANT_1 = TenantCreate(key=str(uuid.uuid4()), name="Tenant 1")
TENANT_2 = TenantCreate(key=str(uuid.uuid4()), name="Tenant 2")

ADMIN = RoleCreate(key=f"admin-{uuid.uuid4()}", name="Admin")
VIEWER = RoleCreate(key=f"viewer-{uuid.uuid4()}", name="Viewer")

CREATED_USERS = [USER_A, USER_B, USER_C]
CREATED_TENANTS = [TENANT_1, TENANT_2]
CREATED_ROLES = [ADMIN, VIEWER]


async def test_users_tenants(permit: Permit) -> None:
    logger.info("initial setup of objects")
    # initial number of tenants
    tenants = await permit.api.tenants.list()
    len_original_tenants = len(tenants)

    # initial number of role assignments
    role_assignments = await permit.api.role_assignments.list()
    len_original_role_assignments = len(role_assignments)

    # create tenants
    for tenant_data in CREATED_TENANTS:
        tenant = await permit.api.tenants.create(tenant_data)
        assert tenant is not None
        assert tenant.key == tenant_data.key
        assert tenant.name == tenant_data.name
        assert tenant.description is None

    # increased number of tenants by 1
    tenants = await permit.api.tenants.list()
    assert len(tenants) == len_original_tenants + len(CREATED_TENANTS)

    # get non existing tenant -> 404
    with pytest.raises(PermitApiError) as e:
        await permit.api.tenants.get("nosuchtenant")
    assert e.value.status_code == 404

    # create existing tenant -> 409
    with pytest.raises(PermitApiError) as e:
        await permit.api.tenants.create(TENANT_1)
    assert e.value.status_code == 409

    # get tenant
    t1 = await permit.api.tenants.get(TENANT_1.key)
    assert t1.key == TENANT_1.key

    # create users
    for user_data in CREATED_USERS:
        user = await permit.api.users.create(user_data)
        assert user is not None
        assert user.key == user_data.key
        assert user.email == user_data.email
        assert user.first_name == user_data.first_name
        assert user.last_name == user_data.last_name
        assert user.attributes is not None
        assert user_data.attributes is not None
        assert set(user.attributes.keys()) == set(user_data.attributes.keys())

    # get non existing user -> 404
    with pytest.raises(PermitApiError) as e:
        await permit.api.users.get("nosuchuser")
    assert e.value.status_code == 404

    # create existing user -> 409
    with pytest.raises(PermitApiError) as e:
        await permit.api.users.create(USER_BB)
    assert e.value.status_code == 409

    # get user
    ub = await permit.api.users.get(USER_B.key)
    assert ub.key == USER_B.key
    assert ub.email == USER_B.email

    # but we can sync the user
    user = await permit.api.users.sync(USER_BB)
    assert user is not None
    assert user.key == USER_BB.key
    assert user.email == USER_BB.email
    assert user.first_name == USER_BB.first_name
    assert user.last_name == USER_BB.last_name
    assert user.attributes is not None
    assert USER_BB.attributes is not None
    assert set(user.attributes.keys()) == set(USER_BB.attributes.keys())

    # get user after sync/update
    ub = await permit.api.users.get(USER_B.key)
    assert ub.key == USER_B.key
    assert ub.email != USER_B.email
    assert ub.email == USER_BB.email

    # update tenant
    t2 = await permit.api.tenants.update(
        TENANT_2.key,
        {
            "description": "t2 update",
        },
    )
    assert t2.key == TENANT_2.key
    assert t2.description != TENANT_2.description
    assert t2.description == "t2 update"

    # get tenant users
    users = await permit.api.tenants.list_tenant_users(TENANT_1.key)
    assert len(users.data) == 0

    # create roles
    for role_data in CREATED_ROLES:
        await permit.api.roles.create(role_data)

    # bulk role assignment to tenant 1
    await permit.api.role_assignments.bulk_assign(
        [
            RoleAssignmentCreate(user=USER_A.key, role=ADMIN.key, tenant=TENANT_1.key),
            RoleAssignmentCreate(user=USER_B.key, role=VIEWER.key, tenant=TENANT_1.key),
        ]
    )

    # get tenant users
    users1 = await permit.api.tenants.list_tenant_users(TENANT_1.key)
    assert len(users1.data) == 2
    users2 = await permit.api.tenants.list_tenant_users(TENANT_2.key)
    assert len(users2.data) == 0

    # get assigned roles of user A
    roles_a1 = await permit.api.users.get_assigned_roles(USER_A.key, tenant=TENANT_1.key)
    assert len(roles_a1) == 1
    assert roles_a1[0].user == USER_A.key
    assert roles_a1[0].role == ADMIN.key
    assert roles_a1[0].tenant == TENANT_1.key
    roles_a2 = await permit.api.users.get_assigned_roles(USER_A.key, tenant=TENANT_2.key)
    assert len(roles_a2) == 0

    # assign role
    ra = await permit.api.users.assign_role(
        RoleAssignmentCreate(user=USER_C.key, role=ADMIN.key, tenant=TENANT_2.key)
    )
    # The API may report the user by email rather than by key.
    assert ra.user in (USER_C.key, USER_C.email)
    assert ra.role == ADMIN.key
    assert ra.tenant == TENANT_2.key

    # add user a to another tenant
    ra = await permit.api.users.assign_role(
        RoleAssignmentCreate(user=USER_A.key, role=ADMIN.key, tenant=TENANT_2.key)
    )

    # get assigned roles
    roles_a = await permit.api.users.get_assigned_roles(USER_A.key)
    assert len(roles_a) == 2
    assert len({ra.tenant for ra in roles_a}) == 2  # user in 2 tenants

    # delete tenant user
    tenant2_users = await permit.api.tenants.list_tenant_users(TENANT_2.key)
    assert len(tenant2_users.data) == 2
    await permit.api.tenants.delete_tenant_user(TENANT_2.key, USER_A.key)
    # The API removed user A's role and membership in tenant 2. User A still holds a role in
    # tenant 1, so the API keeps the user there.
    tenant2_users = await permit.api.tenants.list_tenant_users(TENANT_2.key)
    assert [user.key for user in tenant2_users.data] == [USER_C.key]
    tenant1_users = await permit.api.tenants.list_tenant_users(TENANT_1.key)
    assert {user.key for user in tenant1_users.data} == {USER_A.key, USER_B.key}

    # list role assignments
    role_assignments = await permit.api.role_assignments.list()
    assert len(role_assignments) == len_original_role_assignments + 3

    # role unassign
    await permit.api.role_assignments.unassign(
        RoleAssignmentRemove(user=USER_C.key, role=ADMIN.key, tenant=TENANT_2.key)
    )

    # list role assignments
    role_assignments = await permit.api.role_assignments.list()
    assert len(role_assignments) == len_original_role_assignments + 2

    # bulk unassign
    await permit.api.role_assignments.bulk_unassign(
        [
            RoleAssignmentRemove(user=USER_A.key, role=ADMIN.key, tenant=TENANT_1.key),
            RoleAssignmentRemove(user=USER_B.key, role=VIEWER.key, tenant=TENANT_1.key),
        ]
    )

    # list role assignments
    role_assignments = await permit.api.role_assignments.list()
    assert len(role_assignments) == len_original_role_assignments
