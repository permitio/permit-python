"""The service in v32_app/app/service.py, migrated to permit 4.0.0."""

import sys
from typing import Any, Dict, List

import pydantic
from loguru import logger
from pydantic import ValidationError

from permit import Permit, PermitConfig, PermitConnectionError, RoleData
from permit.api.users import UsersApi

permit = Permit(token="permit_key_example", log={"enable": True})
config = PermitConfig(token="permit_key_example", log={})


def json_logs() -> None:
    logger.remove()
    logger.add(sys.stderr, serialize=True)


def users_api(client: Permit) -> UsersApi:
    return client.api.users


async def load_user(key: str) -> Dict[str, Any]:
    user = await permit.api.users.get(key)
    return user.model_dump()


async def grant(user: str, role: str, tenant: str) -> None:
    await permit.api.users.assign_role({"user": user, "role": role, "tenant": tenant})


async def add_member(tenant: str, key: str) -> None:
    await permit.api.tenants.create_user(tenant, {"key": key})


async def documents() -> List[Any]:
    return (await permit.api.resource_instances.list_detailed(resource_key="document")).data


async def plain_documents() -> List[Any]:
    return await permit.api.resource_instances.list(resource_key="document")


async def allowed(user: str) -> bool:
    try:
        return await permit.check(user, "read", "document")
    except PermitConnectionError:
        return False


async def create(data: Dict[str, Any]) -> object:
    try:
        return await permit.api.users.create(data)
    except ValidationError:
        return None


def is_role(value: object) -> bool:
    return isinstance(value, RoleData)


def pydantic_major() -> int:
    return int(pydantic.VERSION.split(".")[0])
