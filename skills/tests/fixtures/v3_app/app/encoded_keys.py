"""The keys in v2_app/app/encoded_keys.py, passed unencoded as permit 3.1.0 takes them."""

from permit import Permit

permit = Permit(token="permit_key_example")


async def user_by_key(key: str) -> object:
    return await permit.api.users.get(key)


async def tenant_from_elsewhere(client: Permit, key: str) -> object:
    return await client.api.tenants.get(key)
