import re
from typing import TYPE_CHECKING

from permit.utils.pydantic_version import PYDANTIC_VERSION

if TYPE_CHECKING:
    # The v1 API is what runs under either pydantic major, so type-check against it.
    from pydantic.v1 import validate_arguments
elif PYDANTIC_VERSION < (2, 0):
    from pydantic import validate_arguments
else:
    from pydantic.v1 import validate_arguments

from permit.api.base import BasePermitApi, SimpleHttpClient, pagination_params
from permit.api.context import ApiContextLevel, ApiKeyAccessLevel
from permit.api.models import (
    ResourceAttributeCreate,
    ResourceAttributeRead,
    ResourceAttributeUpdate,
)
from permit.utils.model_input import ModelInput

# The characters the API allows in an attribute key (``ResourceAttributeCreate.key``), which
# an attribute id, a UUID, is also made of.
_ATTRIBUTE_KEY = re.compile(r"[A-Za-z0-9\-_]+")


def _attribute_path(attribute_key: str) -> str:
    """The path of the users' attribute ``attribute_key``, below their attributes' path.

    Raises:
        ValueError: If ``attribute_key`` has a character other than an ASCII letter, a digit,
            ``-`` or ``_``, or is empty. Such a key would change the request: a ``?`` starts
            its query, and a ``/`` or a dot segment reaches another route.
    """
    if _ATTRIBUTE_KEY.fullmatch(attribute_key) is None:
        msg = (
            "attribute_key must be the key or the id of an attribute defined on users, made "
            f"of ASCII letters, digits, '-' and '_' only; got {attribute_key!r}. Pass the key "
            "or id as the API returns it, not URL-encoded."
        )
        raise ValueError(msg)
    return f"/{attribute_key}"


class UserAttributesApi(BasePermitApi):
    """Manage the attributes defined on users, such as a department, for ABAC policies.

    An attribute here is part of the schema: its key, its type and a description. The values
    a user has for these attributes are part of the user, in the ``attributes`` that
    ``permit.api.users`` sets and reads, not here.

    The API keeps the attributes of users on the built-in ``__user`` resource, so these
    methods take and return the resource attribute models. They always act on the users'
    attributes: they never send the API's ``resource_id`` query parameter, which would
    select another resource, and an ``attribute_key`` with a character no attribute key or
    id has, such as ``?`` or ``/``, raises ``ValueError`` before anything is sent.
    ``permit.api.resource_attributes`` manages the attributes of the other resources.

    Every method needs an environment-level API key, or a project- or organization-level
    key with the SDK's API context set to the environment. Each request goes to the Permit
    REST API, also with ``proxy_facts_via_pdp`` on.
    """

    @property
    def __attributes(self) -> SimpleHttpClient:
        return self._build_http_client(
            f"/v2/schema/{self.config.api_context.project}/{self.config.api_context.environment}/users/attributes"
        )

    @validate_arguments
    async def list(self, page: int = 1, per_page: int = 100) -> list[ResourceAttributeRead]:
        """Lists the attributes defined on users.

        Needs an environment-level API key, or a broader key with the SDK's API context
        set to the environment.

        Args:
            page: The page number to fetch, starting at 1 (default: 1).
            per_page: How many attributes to fetch per page, at most 100 (default: 100).

        Returns:
            One page of the users' attributes. The API sends no total count.

        Raises:
            PermitApiError: If the API returns an error HTTP status code, such as 422 for a
                ``per_page`` above 100.
            PermitContextError: If the configured ApiContext does not match the required endpoint
                context.
        """
        await self._ensure_access_level(ApiKeyAccessLevel.ENVIRONMENT_LEVEL_API_KEY)
        await self._ensure_context(ApiContextLevel.ENVIRONMENT)
        return await self.__attributes.get(
            "", model=list[ResourceAttributeRead], params=pagination_params(page, per_page)
        )

    @validate_arguments
    async def get(self, attribute_key: str) -> ResourceAttributeRead:
        """Retrieves an attribute defined on users.

        Needs an environment-level API key, or a broader key with the SDK's API context
        set to the environment.

        Args:
            attribute_key: The key or the id of the attribute.

        Returns:
            The attribute.

        Raises:
            PermitApiError: If the API returns an error HTTP status code, such as 404 when the
                users have no such attribute.
            PermitContextError: If the configured ApiContext does not match the required endpoint
                context.
            ValueError: If ``attribute_key`` has a character other than an ASCII letter, a
                digit, ``-`` or ``_``, or is empty. Nothing is sent then.
        """
        path = _attribute_path(attribute_key)
        await self._ensure_access_level(ApiKeyAccessLevel.ENVIRONMENT_LEVEL_API_KEY)
        await self._ensure_context(ApiContextLevel.ENVIRONMENT)
        return await self.__attributes.get(path, model=ResourceAttributeRead)

    @validate_arguments
    async def create(
        self, attribute_data: ModelInput[ResourceAttributeCreate]
    ) -> ResourceAttributeRead:
        """Defines a new attribute on users.

        Needs an environment-level API key, or a broader key with the SDK's API context
        set to the environment.

        Args:
            attribute_data: The attribute: its ``key``, its ``type`` and, optionally, a
                ``description``.

        Returns:
            The created attribute.

        Raises:
            PermitApiError: If the API returns an error HTTP status code, such as 409 when the
                users already have an attribute with that key.
            PermitContextError: If the configured ApiContext does not match the required endpoint
                context.
        """
        await self._ensure_access_level(ApiKeyAccessLevel.ENVIRONMENT_LEVEL_API_KEY)
        await self._ensure_context(ApiContextLevel.ENVIRONMENT)
        return await self.__attributes.post("", model=ResourceAttributeRead, json=attribute_data)

    @validate_arguments
    async def update(
        self, attribute_key: str, attribute_data: ModelInput[ResourceAttributeUpdate]
    ) -> ResourceAttributeRead:
        """Updates an attribute defined on users.

        Only the fields set in ``attribute_data`` are sent, and the API overwrites each of
        them. ``{"description": None}`` clears the description; ``type`` cannot be cleared.

        Needs an environment-level API key, or a broader key with the SDK's API context
        set to the environment.

        Args:
            attribute_key: The key or the id of the attribute.
            attribute_data: The fields to change: ``type`` and ``description``.

        Returns:
            The updated attribute.

        Raises:
            PermitApiError: If the API returns an error HTTP status code, such as 404 when the
                users have no such attribute.
            PermitContextError: If the configured ApiContext does not match the required endpoint
                context.
            ValueError: If ``attribute_key`` has a character other than an ASCII letter, a
                digit, ``-`` or ``_``, or is empty. Nothing is sent then.
        """
        path = _attribute_path(attribute_key)
        await self._ensure_access_level(ApiKeyAccessLevel.ENVIRONMENT_LEVEL_API_KEY)
        await self._ensure_context(ApiContextLevel.ENVIRONMENT)
        return await self.__attributes.patch(path, model=ResourceAttributeRead, json=attribute_data)

    @validate_arguments
    async def delete(self, attribute_key: str) -> None:
        """Deletes an attribute defined on users, and the data related to it.

        A policy that uses the attribute then reads it as undefined.

        Needs an environment-level API key, or a broader key with the SDK's API context
        set to the environment.

        Args:
            attribute_key: The key or the id of the attribute.

        Raises:
            PermitApiError: If the API returns an error HTTP status code, such as 404 when the
                users have no such attribute.
            PermitContextError: If the configured ApiContext does not match the required endpoint
                context.
            ValueError: If ``attribute_key`` has a character other than an ASCII letter, a
                digit, ``-`` or ``_``, or is empty. Nothing is sent then.
        """
        path = _attribute_path(attribute_key)
        await self._ensure_access_level(ApiKeyAccessLevel.ENVIRONMENT_LEVEL_API_KEY)
        await self._ensure_context(ApiContextLevel.ENVIRONMENT)
        await self.__attributes.delete(path)
