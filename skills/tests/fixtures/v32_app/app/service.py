"""A service written against permit 3.2.0, using what permit 4.0.0 removes."""

from typing import Any, Dict, List

from pydantic.v1 import ValidationError

from permit import (
    Permit,
    PermitBackendSchemasSchemaOpalDataRoleData,
    PermitConfig,
    PermitException,
)
from permit.api.deprecated import UsersApi
from permit.utils.pydantic_version import PYDANTIC_VERSION

permit = Permit(token="permit_key_example", log={"enable": True, "json": True})
config = PermitConfig(token="permit_key_example", log={"json": False})


def users_api(client: Permit) -> UsersApi:
    return client.api.users


async def load_user(key: str) -> Dict[str, Any]:
    user = await permit.api.get_user(key)
    return user.dict()


async def grant(user: str, role: str, tenant: str) -> None:
    await permit.api.assign_role(user, role, tenant)


async def add_member(tenant: str, key: str) -> None:
    await permit.api.tenants.add_user(tenant, {"key": key})


async def documents() -> List[Any]:
    return await permit.api.resource_instances.list(resource_key="document", detailed_key=True)


async def plain_documents() -> List[Any]:
    return await permit.api.resource_instances.list(resource_key="document", detailed_key=False)


async def allowed(user: str) -> bool:
    try:
        return await permit.check(user, "read", "document")
    except PermitException:
        return False


async def create(data: Dict[str, Any]) -> object:
    try:
        return await permit.api.users.create(data)
    except ValidationError:
        return None


def is_role(value: object) -> bool:
    return isinstance(value, PermitBackendSchemasSchemaOpalDataRoleData)


def pydantic_major() -> int:
    return PYDANTIC_VERSION[0]
