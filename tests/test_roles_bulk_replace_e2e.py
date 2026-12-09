"""roles.bulk_replace() against the Permit API (PER-16737).

The first test creates two tenant roles in one request, then replaces both in a second. The
second checks what a replace does with a role's ``extends``. Each key is unique to the run,
and each delete is registered before the create it undoes, so a test that fails part way
still removes what it made. A 404 at teardown counts as success.
"""

import functools
from contextlib import AsyncExitStack

import pytest

from permit import Permit
from tests.utils import delete_quietly, unique_key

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
        assert (await roles.get(first)).name == "Bulk A"

        replaced = await roles.bulk_replace(
            [
                {"key": first, "name": "Bulk A, renamed", "description": "Replaced"},
                {"key": second, "name": "Bulk B, renamed"},
            ]
        )

        assert replaced.created == []
        assert sorted(replaced.updated) == sorted([first, second])
        renamed = await roles.get(first)
        assert (renamed.name, renamed.description) == ("Bulk A, renamed", "Replaced")
        assert (await roles.get(second)).name == "Bulk B, renamed"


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
        await roles.bulk_replace(
            [parent, {"key": child_key, "name": "Bulk child", "extends": [parent_key]}]
        )
        assert (await roles.get(child_key)).extends == [parent_key]

        await roles.bulk_replace([parent, {"key": child_key, "name": "Bulk child"}])
        assert (await roles.get(child_key)).extends == [parent_key]

        await roles.bulk_replace([parent, {"key": child_key, "name": "Bulk child", "extends": []}])
        assert not (await roles.get(child_key)).extends
