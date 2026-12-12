"""The blocking client in v32_app/app/blocking.py, migrated to permit 4.0.0."""

from typing import Any, List

from permit import sync

client = sync.Permit(token="permit_key_example")


def role(key: str) -> Any:
    return client.api.roles.get(key)


def tenants() -> List[Any]:
    return client.api.tenants.list()
