"""roles.bulk_replace() against the Permit API (PER-16737).

The first test creates two tenant roles in one request, then replaces both in a second. The
second checks what a replace does with a role's ``extends``. Each key is unique to the run,
and each delete is registered before the create it undoes, so a test that fails part way
still removes what it made. A 404 at teardown counts as success. The API serves role reads
from a replica that can trail a write, so each read after a replace goes through
``read_until`` (PER-21191).
"""

import functools
from contextlib import AsyncExitStack

import pytest

from permit import Permit
from tests.utils import delete_quietly, read_until, unique_key

pytestmark = pytest.mark.e2e


async def test_bulk_replace_creates_then_replaces_tenant_roles(permit: Permit) -> None:
    roles = permit.api.roles
    first, second = unique_key("e2e-bulk-a"), unique_key("e2e-bulk-b")

    async with AsyncExitStack() as teardown:
        for key in (first, second):
            teardown.push_async_callback(
                delete_quietly, functools.partial(roles.delete, key), f"role '{key}'"
            )

        created = await roles.bulk_replace(
            [{"key": first, "name": "Bulk A"}, {"key": second, "name": "Bulk B"}]
        )

        assert sorted(created.created) == sorted([first, second])
        assert created.updated == []
        await read_until(
            functools.partial(roles.get, first),
            lambda role: role.name == "Bulk A",
            f"role '{first}' to be created",
        )

        replaced = await roles.bulk_replace(
            [
                {"key": first, "name": "Bulk A, renamed", "description": "Replaced"},
                {"key": second, "name": "Bulk B, renamed"},
            ]
        )

        assert replaced.created == []
        assert sorted(replaced.updated) == sorted([first, second])
        await read_until(
            functools.partial(roles.get, first),
            lambda role: (role.name, role.description) == ("Bulk A, renamed", "Replaced"),
            f"role '{first}' to be replaced",
        )
        await read_until(
            functools.partial(roles.get, second),
            lambda role: role.name == "Bulk B, renamed",
            f"role '{second}' to be replaced",
        )


async def test_bulk_replace_keeps_a_roles_parents_unless_extends_is_an_empty_list(
    permit: Permit,
) -> None:
    roles = permit.api.roles
    parent_key, child_key = unique_key("e2e-bulk-parent"), unique_key("e2e-bulk-child")
    parent = {"key": parent_key, "name": "Bulk parent"}

    async with AsyncExitStack() as teardown:
        # Registered parent first, so the child, which may extend it, is deleted first.
        for key in (parent_key, child_key):
            teardown.push_async_callback(
                delete_quietly, functools.partial(roles.delete, key), f"role '{key}'"
            )

        created = await roles.bulk_replace([parent, {"key": child_key, "name": "Bulk child"}])
        assert sorted(created.created) == sorted([parent_key, child_key])

        # Both roles go in every request, so nothing rests on what the route does with a
        # role the list leaves out.
        read_child = functools.partial(roles.get, child_key)
        await roles.bulk_replace(
            [parent, {"key": child_key, "name": "Bulk child", "extends": [parent_key]}]
        )
        await read_until(
            read_child, lambda role: role.extends == [parent_key], "the child to extend the parent"
        )

        await roles.bulk_replace([parent, {"key": child_key, "name": "Bulk child"}])
        await read_until(
            read_child,
            lambda role: role.extends == [parent_key],
            "the child to still extend the parent",
        )

        await roles.bulk_replace([parent, {"key": child_key, "name": "Bulk child", "extends": []}])
        await read_until(read_child, lambda role: not role.extends, "the child to extend nothing")
