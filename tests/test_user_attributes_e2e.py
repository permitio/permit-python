"""The user attributes API against the Permit API (PER-16737).

The async test defines an attribute on users, reads it back by key, by id and in the list,
changes it and deletes it. The API can answer 500 to a valid PATCH of a user attribute
(PER-17228). When it does, the test still runs every other assertion, deletion included,
and then skips, so the log shows the update did not pass.

Every key is unique to the run, and every delete is registered before the create it undoes,
so a test that fails part way still removes what it made. A 404 at teardown counts as
success.
"""

import functools
from contextlib import AsyncExitStack, ExitStack
from typing import Final

import pytest

from permit import Permit
from permit.api.models import AttributeType, ResourceAttributeRead
from permit.api.user_attributes import UserAttributesApi
from permit.exceptions import PermitApiError, PermitNotFoundError
from permit.sync import Permit as SyncPermit
from tests.utils import delete_quietly, delete_quietly_blocking, unique_key

pytestmark = pytest.mark.e2e

# The resource the API keeps the attributes of users on.
USER_RESOURCE: Final[str] = "__user"
SERVER_ERROR: Final[int] = 500
PER_PAGE: Final[int] = 100
# Far more pages than an environment's user attributes fill, so a list that never ends fails.
MAX_PAGES: Final[int] = 50
UPDATE_BLOCKED: Final[str] = (
    "PER-17228: the API answers 500 to this PATCH; un-skip when PER-16954 is deployed"
)


async def every_user_attribute(api: UserAttributesApi) -> list[ResourceAttributeRead]:
    """The users' attributes, page after page until a page comes back empty."""
    found: list[ResourceAttributeRead] = []
    for page in range(1, MAX_PAGES + 1):
        attributes = await api.list(page=page, per_page=PER_PAGE)
        if not attributes:
            return found
        found.extend(attributes)
    pytest.fail(f"user_attributes.list() still returned attributes after {MAX_PAGES} pages")


async def test_a_user_attribute_is_created_read_listed_updated_and_deleted(
    permit: Permit,
) -> None:
    api = permit.api.user_attributes
    key = unique_key("e2e-department")
    update_blocked = False

    async with AsyncExitStack() as teardown:
        teardown.push_async_callback(
            delete_quietly, functools.partial(api.delete, key), f"user attribute '{key}'"
        )
        created = await api.create(
            {"key": key, "type": "string", "description": "Where the user works"}
        )

        assert created.key == key
        assert created.type == AttributeType.string
        assert created.description == "Where the user works"
        assert created.resource_key == USER_RESOURCE
        assert await api.get(key) == created
        assert await api.get(str(created.id)) == created
        assert [attribute.id for attribute in await every_user_attribute(api)].count(
            created.id
        ) == 1

        try:
            updated = await api.update(key, {"description": "The user's team"})
        except PermitApiError as error:
            if error.status_code != SERVER_ERROR:
                raise
            update_blocked = True
        else:
            assert updated.id == created.id
            assert updated.description == "The user's team"
            assert (await api.get(key)).description == "The user's team"

        await api.delete(key)

        with pytest.raises(PermitNotFoundError):
            await api.get(key)

    if update_blocked:
        pytest.skip(UPDATE_BLOCKED)


def test_the_blocking_client_manages_a_user_attribute(sync_permit: SyncPermit) -> None:
    api = sync_permit.api.user_attributes
    key = unique_key("e2e-level")

    with ExitStack() as teardown:
        teardown.callback(
            delete_quietly_blocking, functools.partial(api.delete, key), f"user attribute '{key}'"
        )
        created = api.create({"key": key, "type": "number"})

        assert created.key == key
        assert created.type == AttributeType.number
        assert api.get(key) == created

        api.delete(key)

        with pytest.raises(PermitNotFoundError):
            api.get(key)
