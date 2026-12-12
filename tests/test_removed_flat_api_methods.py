"""Offline tests for the removal of the flat methods of ``permit.api`` in permit 4.0 (PER-20795).

permit 3.x deprecated the flat methods, such as ``permit.api.get_user()``, each with a warning
that named its replacement; permit 4.0 removes them. Reading one raises AttributeError on both
clients, which have the replacement. The wire tests of each API check the request the
replacement sends and what it returns, on both clients: ``test_facts_operations_offline.py``
for the user and tenant methods, ``test_schema_offline.py`` for the role and resource methods
and ``test_elements_offline.py`` for ``permit.elements.login_as()``.
"""

import inspect
from operator import attrgetter

import pytest

from permit import Permit
from permit.api.api_client import PermitApiClient
from permit.api.sync_api_client import SyncPermitApiClient
from permit.config import PermitConfig
from permit.sync import Permit as SyncPermit

# Each removed method, and the replacement its 3.x warning named.
REPLACEMENTS = {
    "get_user": "permit.api.users.get",
    "get_role": "permit.api.roles.get",
    "get_tenant": "permit.api.tenants.get",
    "get_assigned_roles": "permit.api.users.get_assigned_roles",
    "get_resource": "permit.api.resources.get",
    "list_roles": "permit.api.roles.list",
    "sync_user": "permit.api.users.sync",
    "delete_user": "permit.api.users.delete",
    "list_tenants": "permit.api.tenants.list",
    "create_tenant": "permit.api.tenants.create",
    "update_tenant": "permit.api.tenants.update",
    "delete_tenant": "permit.api.tenants.delete",
    "create_role": "permit.api.roles.create",
    "update_role": "permit.api.roles.update",
    "assign_role": "permit.api.users.assign_role",
    "unassign_role": "permit.api.users.unassign_role",
    "delete_role": "permit.api.roles.delete",
    "create_resource": "permit.api.resources.create",
    "update_resource": "permit.api.resources.update",
    "delete_resource": "permit.api.resources.delete",
    "elements_login_as": "permit.elements.login_as",
}

REMOVED = sorted(REPLACEMENTS)


def test_the_table_lists_the_21_removed_methods() -> None:
    assert len(REMOVED) == 21


@pytest.mark.parametrize("client_class", [PermitApiClient, SyncPermitApiClient])
def test_permit_api_has_no_method_of_its_own(client_class: type) -> None:
    """Every public attribute of ``permit.api`` is one of its APIs: no flat method is left."""
    public = [(name, value) for name, value in inspect.getmembers(client_class) if name[0] != "_"]

    assert public
    assert [name for name, value in public if not isinstance(value, property)] == []


@pytest.mark.parametrize("client_class", [Permit, SyncPermit], ids=["async", "sync"])
@pytest.mark.parametrize("name", REMOVED)
def test_a_removed_method_raises_attribute_error(
    config: PermitConfig, name: str, client_class: type[Permit | SyncPermit]
) -> None:
    """The replacement its 3.x warning named is a method of the same client."""
    client = client_class(config)

    with pytest.raises(AttributeError, match=rf"has no attribute '{name}'"):
        getattr(client.api, name)
    assert inspect.ismethod(attrgetter(REPLACEMENTS[name].removeprefix("permit."))(client))
