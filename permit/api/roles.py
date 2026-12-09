from typing import TYPE_CHECKING, cast

from permit.utils.pydantic_version import PYDANTIC_VERSION

if TYPE_CHECKING:
    # The v1 API is what runs under either pydantic major, so type-check against it.
    from pydantic.v1 import validate_arguments
elif PYDANTIC_VERSION < (2, 0):
    from pydantic import validate_arguments
else:
    from pydantic.v1 import validate_arguments

import builtins

from permit.api.base import BasePermitApi, SimpleHttpClient, pagination_params
from permit.api.context import ApiContextLevel, ApiKeyAccessLevel
from permit.api.models import (
    AddRolePermissions,
    RemoveRolePermissions,
    RoleCreate,
    RoleCreateBulk,
    RoleCreateBulkOperation,
    RoleCreateBulkOperationResult,
    RoleRead,
    RoleUpdate,
)
from permit.utils.model_input import ModelInput, ModelListInput
from permit.utils.path_segments import path_segment


class RolesApi(BasePermitApi):
    """Represents the interface for managing roles."""

    @property
    def __roles(self) -> SimpleHttpClient:
        return self._build_http_client(
            f"/v2/schema/{self.config.api_context.project}/{self.config.api_context.environment}/roles"
        )

    @property
    def __bulk_roles(self) -> SimpleHttpClient:
        return self._build_http_client(
            f"/v2/schema/{self.config.api_context.project}/{self.config.api_context.environment}/bulk/roles"
        )

    @validate_arguments
    async def list(self, page: int = 1, per_page: int = 100) -> list[RoleRead]:
        """Retrieves a list of roles.

        Args:
            page: The page number to fetch (default: 1).
            per_page: How many items to fetch per page (default: 100).

        Returns:
            A list of roles.

        Raises:
            PermitApiError: If the API returns an error HTTP status code.
            PermitContextError: If the configured ApiContext does not match the required endpoint
                context.
        """
        await self._ensure_access_level(ApiKeyAccessLevel.ENVIRONMENT_LEVEL_API_KEY)
        await self._ensure_context(ApiContextLevel.ENVIRONMENT)
        return await self.__roles.get(
            "", model=list[RoleRead], params=pagination_params(page, per_page)
        )

    async def _get(self, role: str) -> RoleRead:
        return await self.__roles.get(f"/{role}", model=RoleRead)

    @validate_arguments
    async def get(self, role_key: str) -> RoleRead:
        """Retrieves a role by its key.

        Args:
            role_key: The key of the role.

        Returns:
            The role.

        Raises:
            PermitApiError: If the API returns an error HTTP status code.
            PermitContextError: If the configured ApiContext does not match the required endpoint
                context.
            ValueError: If ``role_key`` is empty, ``"."`` or ``".."``, or has a ``/``, ``?``, ``#``,
                ``%``, backslash or control character. Nothing is sent then.
        """
        role = path_segment(role_key, name="role_key")
        await self._ensure_access_level(ApiKeyAccessLevel.ENVIRONMENT_LEVEL_API_KEY)
        await self._ensure_context(ApiContextLevel.ENVIRONMENT)
        return await self._get(role)

    @validate_arguments
    async def get_by_key(self, role_key: str) -> RoleRead:
        """Retrieves a role by its key.

        Alias for the get method.

        Args:
            role_key: The key of the role.

        Returns:
            The role.

        Raises:
            PermitApiError: If the API returns an error HTTP status code.
            PermitContextError: If the configured ApiContext does not match the required endpoint
                context.
            ValueError: If ``role_key`` is empty, ``"."`` or ``".."``, or has a ``/``, ``?``, ``#``,
                ``%``, backslash or control character. Nothing is sent then.
        """
        role = path_segment(role_key, name="role_key")
        await self._ensure_access_level(ApiKeyAccessLevel.ENVIRONMENT_LEVEL_API_KEY)
        await self._ensure_context(ApiContextLevel.ENVIRONMENT)
        return await self._get(role)

    @validate_arguments
    async def get_by_id(self, role_id: str) -> RoleRead:
        """Retrieves a role by its ID.

        Alias for the get method.

        Args:
            role_id: The ID of the role.

        Returns:
            The role.

        Raises:
            PermitApiError: If the API returns an error HTTP status code.
            PermitContextError: If the configured ApiContext does not match the required endpoint
                context.
            ValueError: If ``role_id`` is empty, ``"."`` or ``".."``, or has a ``/``, ``?``, ``#``,
                ``%``, backslash or control character. Nothing is sent then.
        """
        role = path_segment(role_id, name="role_id")
        await self._ensure_access_level(ApiKeyAccessLevel.ENVIRONMENT_LEVEL_API_KEY)
        await self._ensure_context(ApiContextLevel.ENVIRONMENT)
        return await self._get(role)

    @validate_arguments
    async def create(self, role_data: ModelInput[RoleCreate]) -> RoleRead:
        """Creates a new role.

        Args:
            role_data: The data for the new role.

        Returns:
            The created role.

        Raises:
            PermitApiError: If the API returns an error HTTP status code.
            PermitContextError: If the configured ApiContext does not match the required endpoint
                context.
        """
        await self._ensure_access_level(ApiKeyAccessLevel.ENVIRONMENT_LEVEL_API_KEY)
        await self._ensure_context(ApiContextLevel.ENVIRONMENT)
        return await self.__roles.post("", model=RoleRead, json=role_data)

    @validate_arguments
    async def update(self, role_key: str, role_data: ModelInput[RoleUpdate]) -> RoleRead:
        """Updates a role.

        Args:
            role_key: The key of the role.
            role_data: The updated data for the role.

        Returns:
            The updated role.

        Raises:
            PermitApiError: If the API returns an error HTTP status code.
            PermitContextError: If the configured ApiContext does not match the required endpoint
                context.
            ValueError: If ``role_key`` is empty, ``"."`` or ``".."``, or has a ``/``, ``?``, ``#``,
                ``%``, backslash or control character. Nothing is sent then.
        """
        role = path_segment(role_key, name="role_key")
        await self._ensure_access_level(ApiKeyAccessLevel.ENVIRONMENT_LEVEL_API_KEY)
        await self._ensure_context(ApiContextLevel.ENVIRONMENT)
        return await self.__roles.patch(f"/{role}", model=RoleRead, json=role_data)

    @validate_arguments
    async def delete(self, role_key: str) -> None:
        """Deletes a role.

        Args:
            role_key: The key of the role to delete.

        Raises:
            PermitApiError: If the API returns an error HTTP status code.
            PermitContextError: If the configured ApiContext does not match the required endpoint
                context.
            ValueError: If ``role_key`` is empty, ``"."`` or ``".."``, or has a ``/``, ``?``, ``#``,
                ``%``, backslash or control character. Nothing is sent then.
        """
        role = path_segment(role_key, name="role_key")
        await self._ensure_access_level(ApiKeyAccessLevel.ENVIRONMENT_LEVEL_API_KEY)
        await self._ensure_context(ApiContextLevel.ENVIRONMENT)
        return await self.__roles.delete(f"/{role}")

    @validate_arguments
    async def assign_permissions(self, role_key: str, permissions: builtins.list[str]) -> RoleRead:
        """Assigns permissions to a role.

        Args:
            role_key: The key of the role.
            permissions: An array of permission keys (`<resourceKey:actionKey>`) to be assigned
                to the role.

        Returns:
            A RoleRead object representing the updated role.

        Raises:
            PermitApiError: If the API returns an error HTTP status code.
            PermitContextError: If the configured ApiContext does not match the required endpoint
                context.
            ValueError: If ``role_key`` is empty, ``"."`` or ``".."``, or has a ``/``, ``?``, ``#``,
                ``%``, backslash or control character. Nothing is sent then.
        """
        role = path_segment(role_key, name="role_key")
        await self._ensure_access_level(ApiKeyAccessLevel.ENVIRONMENT_LEVEL_API_KEY)
        await self._ensure_context(ApiContextLevel.ENVIRONMENT)
        return await self.__roles.post(
            f"/{role}/permissions",
            model=RoleRead,
            json=AddRolePermissions(permissions=permissions),
        )

    @validate_arguments
    async def remove_permissions(self, role_key: str, permissions: builtins.list[str]) -> RoleRead:
        """Removes permissions from a role.

        Args:
            role_key: The key of the role.
            permissions: An array of permission keys (`<resourceKey:actionKey>`) to be removed
                from the role.

        Returns:
            A RoleRead object representing the updated role.

        Raises:
            PermitApiError: If the API returns an error HTTP status code.
            PermitContextError: If the configured ApiContext does not match the required endpoint
                context.
            ValueError: If ``role_key`` is empty, ``"."`` or ``".."``, or has a ``/``, ``?``, ``#``,
                ``%``, backslash or control character. Nothing is sent then.
        """
        role = path_segment(role_key, name="role_key")
        await self._ensure_access_level(ApiKeyAccessLevel.ENVIRONMENT_LEVEL_API_KEY)
        await self._ensure_context(ApiContextLevel.ENVIRONMENT)
        return await self.__roles.delete(
            f"/{role}/permissions",
            model=RoleRead,
            json=RemoveRolePermissions(permissions=permissions),
        )

    @validate_arguments
    async def bulk_replace(
        self, roles: ModelListInput[RoleCreateBulk]
    ) -> RoleCreateBulkOperationResult:
        """Creates or replaces roles in bulk, in one request.

        Each role that does not exist is created. Each role that exists, by its ``key`` and
        ``resource``, is replaced by the definition given here, so one that leaves out
        ``permissions`` loses the actions it grants, though not its action groups.
        ``extends`` is the exception: a role whose definition leaves it out, or sets it to
        None, keeps the roles it extends now, and ``"extends": []`` removes them.

        Needs an environment-level API key, or a broader key with the SDK's API context
        set to the environment.

        Args:
            roles: The roles, as ``RoleCreateBulk`` models or equivalent dicts. Each has a
                ``key`` and a ``name``. A tenant role has no ``resource``, and its
                ``permissions`` are ``"<resource>:<action>"`` keys; a resource role names its
                ``resource``, and its ``permissions`` are that resource's action keys. Action
                group keys are not accepted in ``permissions``, and the action groups a role
                already grants are kept.

        Returns:
            The report: the roles created and the roles replaced. The API names a tenant role
                by its key and a resource role by ``"<resource>#<role>"``.

        Raises:
            PermitApiError: If the API returns an error HTTP status code, such as 422 for a
                role the API rejects.
            PermitContextError: If the configured ApiContext does not match the required endpoint
                context.
        """
        await self._ensure_access_level(ApiKeyAccessLevel.ENVIRONMENT_LEVEL_API_KEY)
        await self._ensure_context(ApiContextLevel.ENVIRONMENT)
        # validate_arguments has already turned the argument into a list of models.
        roles = cast("list[RoleCreateBulk]", roles)
        return await self.__bulk_roles.put(
            "",
            model=RoleCreateBulkOperationResult,
            json=RoleCreateBulkOperation(operations=roles),
        )
