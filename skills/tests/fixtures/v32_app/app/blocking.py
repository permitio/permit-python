"""The blocking client, written against permit 3.2.0."""

from typing import Any, List

from permit import sync

client = sync.Permit(token="permit_key_example")


def role(key: str) -> Any:
    return client.api.get_role(key)


def tenants() -> List[Any]:
    return client.api.list_tenants()
