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
from permit.api.models import ConditionSetCreate, ConditionSetRead, ConditionSetUpdate
from permit.utils.model_input import ModelInput
from permit.utils.path_segments import path_segment


class ConditionSetsApi(BasePermitApi):
    """Manage condition sets (user sets and resource sets) for ABAC policies."""

    @property
    def __condition_sets(self) -> SimpleHttpClient:
        return self._build_http_client(
            f"/v2/schema/{self.config.api_context.project}/{self.config.api_context.environment}/condition_sets"
        )

    @validate_arguments
    async def list(self, page: int = 1, per_page: int = 100) -> list[ConditionSetRead]:
        """Retrieves a list of condition sets.

        Args:
            page: The page number to fetch (default: 1).
            per_page: How many items to fetch per page (default: 100).

        Returns:
            an array of condition sets.

        Raises:
            PermitApiError: If the API returns an error HTTP status code.
            PermitContextError: If the configured ApiContext does not match the required endpoint
                context.
        """
        await self._ensure_access_level(ApiKeyAccessLevel.ENVIRONMENT_LEVEL_API_KEY)
        await self._ensure_context(ApiContextLevel.ENVIRONMENT)
        return await self.__condition_sets.get(
            "", model=list[ConditionSetRead], params=pagination_params(page, per_page)
        )

    async def _get(self, condition_set: str) -> ConditionSetRead:
        return await self.__condition_sets.get(f"/{condition_set}", model=ConditionSetRead)

    @validate_arguments
    async def get(self, condition_set_key: str) -> ConditionSetRead:
        """Retrieves a condition set by its key.

        Args:
            condition_set_key: The key of the condition set.

        Returns:
            the condition set.

        Raises:
            PermitApiError: If the API returns an error HTTP status code.
            PermitContextError: If the configured ApiContext does not match the required endpoint
                context.
            ValueError: If ``condition_set_key`` is empty, ``"."`` or ``".."``, or has a ``/``,
                ``?``, ``#``, ``%``, backslash or control character. Nothing is sent then.
        """
        condition_set = path_segment(condition_set_key, name="condition_set_key")
        await self._ensure_access_level(ApiKeyAccessLevel.ENVIRONMENT_LEVEL_API_KEY)
        await self._ensure_context(ApiContextLevel.ENVIRONMENT)
        return await self._get(condition_set)

    @validate_arguments
    async def get_by_key(self, condition_set_key: str) -> ConditionSetRead:
        """Retrieves a condition set by its key.

        Alias for the get method.

        Args:
            condition_set_key: The key of the condition set.

        Returns:
            the condition set.

        Raises:
            PermitApiError: If the API returns an error HTTP status code.
            PermitContextError: If the configured ApiContext does not match the required endpoint
                context.
            ValueError: If ``condition_set_key`` is empty, ``"."`` or ``".."``, or has a ``/``,
                ``?``, ``#``, ``%``, backslash or control character. Nothing is sent then.
        """
        condition_set = path_segment(condition_set_key, name="condition_set_key")
        await self._ensure_access_level(ApiKeyAccessLevel.ENVIRONMENT_LEVEL_API_KEY)
        await self._ensure_context(ApiContextLevel.ENVIRONMENT)
        return await self._get(condition_set)

    @validate_arguments
    async def get_by_id(self, condition_set_id: str) -> ConditionSetRead:
        """Retrieves a condition set by its ID.

        Alias for the get method.

        Args:
            condition_set_id: The ID of the condition set.

        Returns:
            the condition set.

        Raises:
            PermitApiError: If the API returns an error HTTP status code.
            PermitContextError: If the configured ApiContext does not match the required endpoint
                context.
            ValueError: If ``condition_set_id`` is empty, ``"."`` or ``".."``, or has a ``/``,
                ``?``, ``#``, ``%``, backslash or control character. Nothing is sent then.
        """
        condition_set = path_segment(condition_set_id, name="condition_set_id")
        await self._ensure_access_level(ApiKeyAccessLevel.ENVIRONMENT_LEVEL_API_KEY)
        await self._ensure_context(ApiContextLevel.ENVIRONMENT)
        return await self._get(condition_set)

    @validate_arguments
    async def create(self, condition_set_data: ModelInput[ConditionSetCreate]) -> ConditionSetRead:
        """Creates a new condition set.

        Args:
            condition_set_data: The data for the new condition set.

        Returns:
            the created condition set.

        Raises:
            PermitApiError: If the API returns an error HTTP status code.
            PermitContextError: If the configured ApiContext does not match the required endpoint
                context.
        """
        await self._ensure_access_level(ApiKeyAccessLevel.ENVIRONMENT_LEVEL_API_KEY)
        await self._ensure_context(ApiContextLevel.ENVIRONMENT)
        return await self.__condition_sets.post("", model=ConditionSetRead, json=condition_set_data)

    @validate_arguments
    async def update(
        self, condition_set_key: str, condition_set_data: ModelInput[ConditionSetUpdate]
    ) -> ConditionSetRead:
        """Updates a condition set.

        Args:
            condition_set_key: The key of the condition set.
            condition_set_data: The updated data for the condition set.

        Returns:
            the updated condition set.

        Raises:
            PermitApiError: If the API returns an error HTTP status code.
            PermitContextError: If the configured ApiContext does not match the required endpoint
                context.
            ValueError: If ``condition_set_key`` is empty, ``"."`` or ``".."``, or has a ``/``,
                ``?``, ``#``, ``%``, backslash or control character. Nothing is sent then.
        """
        condition_set = path_segment(condition_set_key, name="condition_set_key")
        await self._ensure_access_level(ApiKeyAccessLevel.ENVIRONMENT_LEVEL_API_KEY)
        await self._ensure_context(ApiContextLevel.ENVIRONMENT)
        return await self.__condition_sets.patch(
            f"/{condition_set}",
            model=ConditionSetRead,
            json=condition_set_data,
        )

    @validate_arguments
    async def delete(self, condition_set_key: str) -> None:
        """Deletes a condition set.

        Args:
            condition_set_key: The key of the condition set to delete.

        Raises:
            PermitApiError: If the API returns an error HTTP status code.
            PermitContextError: If the configured ApiContext does not match the required endpoint
                context.
            ValueError: If ``condition_set_key`` is empty, ``"."`` or ``".."``, or has a ``/``,
                ``?``, ``#``, ``%``, backslash or control character. Nothing is sent then.
        """
        condition_set = path_segment(condition_set_key, name="condition_set_key")
        await self._ensure_access_level(ApiKeyAccessLevel.ENVIRONMENT_LEVEL_API_KEY)
        await self._ensure_context(ApiContextLevel.ENVIRONMENT)
        return await self.__condition_sets.delete(f"/{condition_set}")
