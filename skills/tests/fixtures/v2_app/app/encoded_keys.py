"""Keys percent-encoded before they are passed to permit, written against permit 2.x."""

from urllib.parse import quote

from permit import Permit

permit = Permit(token="permit_key_example")


async def user_by_key(key: str) -> object:
    return await permit.api.users.get(quote(key, safe=""))


async def tenant_from_elsewhere(client: object, key: str) -> object:
    return await client.api.tenants.get(quote(key, safe=""))
