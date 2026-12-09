from typing import TYPE_CHECKING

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
    DerivedRoleRuleCreate,
    DerivedRoleRuleDelete,
    DerivedRoleRuleRead,
    PermitBackendSchemasSchemaDerivedRoleRuleDerivationSettings,
    RemoveRolePermissions,
    ResourceRoleCreate,
    ResourceRoleRead,
    ResourceRoleUpdate,
)
from permit.utils.model_input import ModelInput
from permit.utils.path_segments import path_segment


class ResourceRolesApi(BasePermitApi):
    """Represents the interface for managing resource roles."""

    @property
    def __resource_roles(self) -> SimpleHttpClient:
        return self._build_http_client(
            f"/v2/schema/{self.config.api_context.project}/{self.config.api_context.environment}/resources"
        )

    @validate_arguments
    async def list(
        self, resource_key: str, page: int = 1, per_page: int = 100
    ) -> list[ResourceRoleRead]:
        """Retrieves a list of resource roles.

        Args:
            resource_key: The key of the resource to filter on.
            page: The page number to fetch (default: 1).
            per_page: How many items to fetch per page (default: 100).

        Returns:
            A list of resource roles.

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
        return await self.__resource_roles.get(
            f"/{resource}/roles",
            model=list[ResourceRoleRead],
            params=pagination_params(page, per_page),
        )

    async def _get(self, resource: str, role: str) -> ResourceRoleRead:
        return await self.__resource_roles.get(f"/{resource}/roles/{role}", model=ResourceRoleRead)

    @validate_arguments
    async def get(self, resource_key: str, role_key: str) -> ResourceRoleRead:
        """Retrieves a resource role by its key.

        Args:
            resource_key: The key of the resource the role belongs to.
            role_key: The key of the role.

        Returns:
            The role.

        Raises:
            PermitApiError: If the API returns an error HTTP status code.
            PermitContextError: If the configured ApiContext does not match the required endpoint
                context.
            ValueError: If ``resource_key`` or ``role_key`` is empty, ``"."`` or ``".."``, or has a
                ``/``, ``?``, ``#``, ``%``, backslash or control character. Nothing is sent then.
        """
        resource = path_segment(resource_key, name="resource_key")
        role = path_segment(role_key, name="role_key")
        await self._ensure_access_level(ApiKeyAccessLevel.ENVIRONMENT_LEVEL_API_KEY)
        await self._ensure_context(ApiContextLevel.ENVIRONMENT)
        return await self._get(resource, role)

    @validate_arguments
    async def get_by_key(self, resource_key: str, role_key: str) -> ResourceRoleRead:
        """Retrieves a resource role by its key.

        Alias for the get method.

        Args:
            resource_key: The key of the resource the role belongs to.
            role_key: The key of the role.

        Returns:
            The role.

        Raises:
            PermitApiError: If the API returns an error HTTP status code.
            PermitContextError: If the configured ApiContext does not match the required endpoint
                context.
            ValueError: If ``resource_key`` or ``role_key`` is empty, ``"."`` or ``".."``, or has a
                ``/``, ``?``, ``#``, ``%``, backslash or control character. Nothing is sent then.
        """
        resource = path_segment(resource_key, name="resource_key")
        role = path_segment(role_key, name="role_key")
        await self._ensure_access_level(ApiKeyAccessLevel.ENVIRONMENT_LEVEL_API_KEY)
        await self._ensure_context(ApiContextLevel.ENVIRONMENT)
        return await self._get(resource, role)

    @validate_arguments
    async def get_by_id(self, resource_id: str, role_id: str) -> ResourceRoleRead:
        """Retrieves a resource role by its ID.

        Alias for the get method.

        Args:
            resource_id: The ID of the resource the role belongs to.
            role_id: The ID of the role.

        Returns:
            The role.

        Raises:
            PermitApiError: If the API returns an error HTTP status code.
            PermitContextError: If the configured ApiContext does not match the required endpoint
                context.
            ValueError: If ``resource_id`` or ``role_id`` is empty, ``"."`` or ``".."``, or has a
                ``/``, ``?``, ``#``, ``%``, backslash or control character. Nothing is sent then.
        """
        resource = path_segment(resource_id, name="resource_id")
        role = path_segment(role_id, name="role_id")
        await self._ensure_access_level(ApiKeyAccessLevel.ENVIRONMENT_LEVEL_API_KEY)
        await self._ensure_context(ApiContextLevel.ENVIRONMENT)
        return await self._get(resource, role)

    @validate_arguments
    async def create(
        self, resource_key: str, role_data: ModelInput[ResourceRoleCreate]
    ) -> ResourceRoleRead:
        """Creates a new resource role.

        Args:
            resource_key: The key of the resource under which the role should be created.
            role_data: The data for the new role.

        Returns:
            The created role.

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
        return await self.__resource_roles.post(
            f"/{resource}/roles", model=ResourceRoleRead, json=role_data
        )

    @validate_arguments
    async def update(
        self, resource_key: str, role_key: str, role_data: ModelInput[ResourceRoleUpdate]
    ) -> ResourceRoleRead:
        """Updates a resource role.

        Args:
            resource_key: The key of the resource the role belongs to.
            role_key: The key of the role.
            role_data: The updated data for the role.

        Returns:
            The updated role.

        Raises:
            PermitApiError: If the API returns an error HTTP status code.
            PermitContextError: If the configured ApiContext does not match the required endpoint
                context.
            ValueError: If ``resource_key`` or ``role_key`` is empty, ``"."`` or ``".."``, or has a
                ``/``, ``?``, ``#``, ``%``, backslash or control character. Nothing is sent then.
        """
        resource = path_segment(resource_key, name="resource_key")
        role = path_segment(role_key, name="role_key")
        await self._ensure_access_level(ApiKeyAccessLevel.ENVIRONMENT_LEVEL_API_KEY)
        await self._ensure_context(ApiContextLevel.ENVIRONMENT)
        return await self.__resource_roles.patch(
            f"/{resource}/roles/{role}", model=ResourceRoleRead, json=role_data
        )

    @validate_arguments
    async def delete(self, resource_key: str, role_key: str) -> None:
        """Deletes a resource role.

        Args:
            resource_key: The key of the resource the role belongs to.
            role_key: The key of the role to delete.

        Raises:
            PermitApiError: If the API returns an error HTTP status code.
            PermitContextError: If the configured ApiContext does not match the required endpoint
                context.
            ValueError: If ``resource_key`` or ``role_key`` is empty, ``"."`` or ``".."``, or has a
                ``/``, ``?``, ``#``, ``%``, backslash or control character. Nothing is sent then.
        """
        resource = path_segment(resource_key, name="resource_key")
        role = path_segment(role_key, name="role_key")
        await self._ensure_access_level(ApiKeyAccessLevel.ENVIRONMENT_LEVEL_API_KEY)
        await self._ensure_context(ApiContextLevel.ENVIRONMENT)
        return await self.__resource_roles.delete(f"/{resource}/roles/{role}")

    @validate_arguments
    async def assign_permissions(
        self, resource_key: str, role_key: str, permissions: builtins.list[str]
    ) -> ResourceRoleRead:
        """Assigns permissions to a resource role.

        Args:
            resource_key: The key of the resource the role belongs to.
            role_key: The key of the role.
            permissions: An array of action keys of `resource_key` (or resource action uuids)
                to be assigned to the role. A resource role is scoped to its own resource, so
                each entry is a bare action key such as `read` - the `<resourceKey:actionKey>`
                form used by top level roles is read as an action key here and is rejected
                with a 404 (MISSING_PERMISSIONS) naming `<resourceKey>:<resourceKey>:<actionKey>`.

        Returns:
            A ResourceRoleRead object representing the updated role.

        Raises:
            PermitApiError: If the API returns an error HTTP status code.
            PermitContextError: If the configured ApiContext does not match the required endpoint
                context.
            ValueError: If ``resource_key`` or ``role_key`` is empty, ``"."`` or ``".."``, or has a
                ``/``, ``?``, ``#``, ``%``, backslash or control character. Nothing is sent then.
        """
        resource = path_segment(resource_key, name="resource_key")
        role = path_segment(role_key, name="role_key")
        await self._ensure_access_level(ApiKeyAccessLevel.ENVIRONMENT_LEVEL_API_KEY)
        await self._ensure_context(ApiContextLevel.ENVIRONMENT)
        return await self.__resource_roles.post(
            f"/{resource}/roles/{role}/permissions",
            model=ResourceRoleRead,
            json=AddRolePermissions(permissions=permissions),
        )

    @validate_arguments
    async def remove_permissions(
        self, resource_key: str, role_key: str, permissions: builtins.list[str]
    ) -> ResourceRoleRead:
        """Removes permissions from a resource role.

        Args:
            resource_key: The key of the resource the role belongs to.
            role_key: The key of the role.
            permissions: An array of action keys of `resource_key` (or resource action uuids)
                to be removed from the role, in the same bare `read` form `assign_permissions`
                takes.

        Returns:
            A ResourceRoleRead object representing the updated role.

        Raises:
            PermitApiError: If the API returns an error HTTP status code.
            PermitContextError: If the configured ApiContext does not match the required endpoint
                context.
            ValueError: If ``resource_key`` or ``role_key`` is empty, ``"."`` or ``".."``, or has a
                ``/``, ``?``, ``#``, ``%``, backslash or control character. Nothing is sent then.
        """
        resource = path_segment(resource_key, name="resource_key")
        role = path_segment(role_key, name="role_key")
        await self._ensure_access_level(ApiKeyAccessLevel.ENVIRONMENT_LEVEL_API_KEY)
        await self._ensure_context(ApiContextLevel.ENVIRONMENT)
        return await self.__resource_roles.delete(
            f"/{resource}/roles/{role}/permissions",
            model=ResourceRoleRead,
            json=RemoveRolePermissions(permissions=permissions),
        )

    @validate_arguments
    async def create_role_derivation(
        self, resource_key: str, role_key: str, derivation_rule: ModelInput[DerivedRoleRuleCreate]
    ) -> DerivedRoleRuleRead:
        """Create a conditional derivation from another role.

        The derivation states that users with some other role on a related object will implicitly
        also be granted this role.

        Args:
            resource_key: The key of the resource the role belongs to.
            role_key: The key of the role.
            derivation_rule: A rule when to derived this role from another related role.

        Returns:
            A DerivedRoleRuleRead object representing the newly created role derivation.

        Raises:
            PermitApiError: If the API returns an error HTTP status code.
            PermitContextError: If the configured ApiContext does not match the required endpoint
                context.
            ValueError: If ``resource_key`` or ``role_key`` is empty, ``"."`` or ``".."``, or has a
                ``/``, ``?``, ``#``, ``%``, backslash or control character. Nothing is sent then.
        """
        resource = path_segment(resource_key, name="resource_key")
        role = path_segment(role_key, name="role_key")
        await self._ensure_access_level(ApiKeyAccessLevel.ENVIRONMENT_LEVEL_API_KEY)
        await self._ensure_context(ApiContextLevel.ENVIRONMENT)
        return await self.__resource_roles.post(
            f"/{resource}/roles/{role}/implicit_grants",
            model=DerivedRoleRuleRead,
            json=derivation_rule,
        )

    @validate_arguments
    async def delete_role_derivation(
        self, resource_key: str, role_key: str, derivation_rule: ModelInput[DerivedRoleRuleDelete]
    ) -> None:
        """Delete a role derivation.

        Args:
            resource_key: The key of the resource the role belongs to.
            role_key: The key of the role.
            derivation_rule: The details of the derivation rule to delete.

        Raises:
            PermitApiError: If the API returns an error HTTP status code.
            PermitContextError: If the configured ApiContext does not match the required endpoint
                context.
            ValueError: If ``resource_key`` or ``role_key`` is empty, ``"."`` or ``".."``, or has a
                ``/``, ``?``, ``#``, ``%``, backslash or control character. Nothing is sent then.
        """
        resource = path_segment(resource_key, name="resource_key")
        role = path_segment(role_key, name="role_key")
        await self._ensure_access_level(ApiKeyAccessLevel.ENVIRONMENT_LEVEL_API_KEY)
        await self._ensure_context(ApiContextLevel.ENVIRONMENT)
        return await self.__resource_roles.delete(
            f"/{resource}/roles/{role}/implicit_grants",
            json=derivation_rule,
        )

    @validate_arguments
    async def update_role_derivation_conditions(
        self,
        resource_key: str,
        role_key: str,
        conditions: ModelInput[PermitBackendSchemasSchemaDerivedRoleRuleDerivationSettings],
    ) -> PermitBackendSchemasSchemaDerivedRoleRuleDerivationSettings:
        """Update the optional (ABAC) conditions when to derive this role from other roles.

        Args:
            resource_key: The key of the resource the role belongs to.
            role_key: The key of the role.
            conditions: The conditions object.

        Raises:
            PermitApiError: If the API returns an error HTTP status code.
            PermitContextError: If the configured ApiContext does not match the required endpoint
                context.
            ValueError: If ``resource_key`` or ``role_key`` is empty, ``"."`` or ``".."``, or has a
                ``/``, ``?``, ``#``, ``%``, backslash or control character. Nothing is sent then.
        """
        resource = path_segment(resource_key, name="resource_key")
        role = path_segment(role_key, name="role_key")
        await self._ensure_access_level(ApiKeyAccessLevel.ENVIRONMENT_LEVEL_API_KEY)
        await self._ensure_context(ApiContextLevel.ENVIRONMENT)
        return await self.__resource_roles.put(
            f"/{resource}/roles/{role}/implicit_grants/conditions",
            model=PermitBackendSchemasSchemaDerivedRoleRuleDerivationSettings,
            json=conditions,
        )
