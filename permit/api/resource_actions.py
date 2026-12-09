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
from permit.api.models import ResourceActionCreate, ResourceActionRead, ResourceActionUpdate
from permit.utils.model_input import ModelInput
from permit.utils.path_segments import path_segment


class ResourceActionsApi(BasePermitApi):
    """Manage the actions of a resource."""

    @property
    def __actions(self) -> SimpleHttpClient:
        return self._build_http_client(
            f"/v2/schema/{self.config.api_context.project}/{self.config.api_context.environment}/resources"
        )

    @validate_arguments
    async def list(
        self, resource_key: str, page: int = 1, per_page: int = 100
    ) -> list[ResourceActionRead]:
        """Retrieves a list of actions.

        Args:
            resource_key: The key of the resource to filter on.
            page: The page number to fetch (default: 1).
            per_page: How many items to fetch per page (default: 100).

        Returns:
            an array of actions.

        Raises:
            PermitApiError: If the API returns an error HTTP status code.
            PermitContextError: If the configured ApiContext does not match the required endpoint
                context.
            ValueError: If ``resource_key`` is empty, ``"."`` or ``".."``, or has a ``/``, ``?``,
                ``#``, ``%``, backslash or control character. Nothing is sent then.
        """
        resource = path_segment(resource_key, name="resource_key")
        await self._ensure_access_level(ApiKeyAccessLevel.ENVIRONMENT_LEVEL_API_KEY)
        await self._ensure_context(ApiContextLevel.ENVIRONMENT)
        return await self.__actions.get(
            f"/{resource}/actions",
            model=list[ResourceActionRead],
            params=pagination_params(page, per_page),
        )

    async def _get(self, resource: str, action: str) -> ResourceActionRead:
        return await self.__actions.get(f"/{resource}/actions/{action}", model=ResourceActionRead)

    @validate_arguments
    async def get(self, resource_key: str, action_key: str) -> ResourceActionRead:
        """Retrieves a action by its key.

        Args:
            resource_key: The key of the resource the action belongs to.
            action_key: The key of the action.

        Returns:
            the action.

        Raises:
            PermitApiError: If the API returns an error HTTP status code.
            PermitContextError: If the configured ApiContext does not match the required endpoint
                context.
            ValueError: If ``resource_key`` or ``action_key`` is empty, ``"."`` or ``".."``, or has
                a ``/``, ``?``, ``#``, ``%``, backslash or control character. Nothing is sent then.
        """
        resource = path_segment(resource_key, name="resource_key")
        action = path_segment(action_key, name="action_key")
        await self._ensure_access_level(ApiKeyAccessLevel.ENVIRONMENT_LEVEL_API_KEY)
        await self._ensure_context(ApiContextLevel.ENVIRONMENT)
        return await self._get(resource, action)

    @validate_arguments
    async def get_by_key(self, resource_key: str, action_key: str) -> ResourceActionRead:
        """Retrieves a action by its key.

        Alias for the get method.

        Args:
            resource_key: The key of the resource the action belongs to.
            action_key: The key of the action.

        Returns:
            the action.

        Raises:
            PermitApiError: If the API returns an error HTTP status code.
            PermitContextError: If the configured ApiContext does not match the required endpoint
                context.
            ValueError: If ``resource_key`` or ``action_key`` is empty, ``"."`` or ``".."``, or has
                a ``/``, ``?``, ``#``, ``%``, backslash or control character. Nothing is sent then.
        """
        resource = path_segment(resource_key, name="resource_key")
        action = path_segment(action_key, name="action_key")
        await self._ensure_access_level(ApiKeyAccessLevel.ENVIRONMENT_LEVEL_API_KEY)
        await self._ensure_context(ApiContextLevel.ENVIRONMENT)
        return await self._get(resource, action)

    @validate_arguments
    async def get_by_id(self, resource_id: str, action_id: str) -> ResourceActionRead:
        """Retrieves a action by its ID.

        Alias for the get method.

        Args:
            resource_id: The ID of the resource the action belongs to.
            action_id: The ID of the action.

        Returns:
            the action.

        Raises:
            PermitApiError: If the API returns an error HTTP status code.
            PermitContextError: If the configured ApiContext does not match the required endpoint
                context.
            ValueError: If ``resource_id`` or ``action_id`` is empty, ``"."`` or ``".."``, or has a
                ``/``, ``?``, ``#``, ``%``, backslash or control character. Nothing is sent then.
        """
        resource = path_segment(resource_id, name="resource_id")
        action = path_segment(action_id, name="action_id")
        await self._ensure_access_level(ApiKeyAccessLevel.ENVIRONMENT_LEVEL_API_KEY)
        await self._ensure_context(ApiContextLevel.ENVIRONMENT)
        return await self._get(resource, action)

    @validate_arguments
    async def create(
        self, resource_key: str, action_data: ModelInput[ResourceActionCreate]
    ) -> ResourceActionRead:
        """Creates a new action.

        Args:
            resource_key: The key of the resource under which the action should be created.
            action_data: The data for the new action.

        Returns:
            the created action.

        Raises:
            PermitApiError: If the API returns an error HTTP status code.
            PermitContextError: If the configured ApiContext does not match the required endpoint
                context.
            ValueError: If ``resource_key`` is empty, ``"."`` or ``".."``, or has a ``/``, ``?``,
                ``#``, ``%``, backslash or control character. Nothing is sent then.
        """
        resource = path_segment(resource_key, name="resource_key")
        await self._ensure_access_level(ApiKeyAccessLevel.ENVIRONMENT_LEVEL_API_KEY)
        await self._ensure_context(ApiContextLevel.ENVIRONMENT)
        return await self.__actions.post(
            f"/{resource}/actions",
            model=ResourceActionRead,
            json=action_data,
        )

    @validate_arguments
    async def update(
        self, resource_key: str, action_key: str, action_data: ModelInput[ResourceActionUpdate]
    ) -> ResourceActionRead:
        """Updates a action.

        Args:
            resource_key: The key of the resource the action belongs to.
            action_key: The key of the action.
            action_data: The updated data for the action.

        Returns:
            the updated action.

        Raises:
            PermitApiError: If the API returns an error HTTP status code.
            PermitContextError: If the configured ApiContext does not match the required endpoint
                context.
            ValueError: If ``resource_key`` or ``action_key`` is empty, ``"."`` or ``".."``, or has
                a ``/``, ``?``, ``#``, ``%``, backslash or control character. Nothing is sent then.
        """
        resource = path_segment(resource_key, name="resource_key")
        action = path_segment(action_key, name="action_key")
        await self._ensure_access_level(ApiKeyAccessLevel.ENVIRONMENT_LEVEL_API_KEY)
        await self._ensure_context(ApiContextLevel.ENVIRONMENT)
        return await self.__actions.patch(
            f"/{resource}/actions/{action}",
            model=ResourceActionRead,
            json=action_data,
        )

    @validate_arguments
    async def delete(self, resource_key: str, action_key: str) -> None:
        """Deletes a action.

        Args:
            resource_key: The key of the resource the action belongs to.
            action_key: The key of the action to delete.

        Raises:
            PermitApiError: If the API returns an error HTTP status code.
            PermitContextError: If the configured ApiContext does not match the required endpoint
                context.
            ValueError: If ``resource_key`` or ``action_key`` is empty, ``"."`` or ``".."``, or has
                a ``/``, ``?``, ``#``, ``%``, backslash or control character. Nothing is sent then.
        """
        resource = path_segment(resource_key, name="resource_key")
        action = path_segment(action_key, name="action_key")
        await self._ensure_access_level(ApiKeyAccessLevel.ENVIRONMENT_LEVEL_API_KEY)
        await self._ensure_context(ApiContextLevel.ENVIRONMENT)
        return await self.__actions.delete(f"/{resource}/actions/{action}")
