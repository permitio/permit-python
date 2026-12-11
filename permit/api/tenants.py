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
    PaginatedResultUserRead,
    TenantCreate,
    TenantCreateBulkOperation,
    TenantCreateBulkOperationResult,
    TenantDeleteBulkOperation,
    TenantDeleteBulkOperationResult,
    TenantRead,
    TenantUpdate,
    UserCreate,
    UserRead,
)
from permit.utils.deprecation import deprecated
from permit.utils.model_input import ModelInput, ModelListInput
from permit.utils.path_segments import path_segment


class TenantsApi(BasePermitApi):
    """Manage tenants and the users in them."""

    @property
    def __tenants(self) -> SimpleHttpClient:
        if self.config.proxy_facts_via_pdp:
            return self._build_http_client("/facts/tenants", use_pdp=True)
        return self.__api_tenants

    @property
    def __api_tenants(self) -> SimpleHttpClient:
        """The tenants collection on the Permit REST API, whatever proxy_facts_via_pdp says."""
        return self._build_http_client(
            f"/v2/facts/{self.config.api_context.project}/{self.config.api_context.environment}/tenants"
        )

    @property
    def __bulk_operations(self) -> SimpleHttpClient:
        if self.config.proxy_facts_via_pdp:
            return self._build_http_client("/facts/bulk/tenants", use_pdp=True)
        return self._build_http_client(
            f"/v2/facts/{self.config.api_context.project}/{self.config.api_context.environment}/bulk/tenants"
        )

    @validate_arguments
    async def list(self, page: int = 1, per_page: int = 100) -> list[TenantRead]:
        """Retrieves a list of tenants.

        Container PDP only with ``proxy_facts_via_pdp`` on: the request then goes to the
        PDP's ``/facts`` routes, which the cloud PDP does not serve. It answers 404, which
        this method raises as a ``PermitApiError`` that says so.

        Args:
            page: The page number to fetch (default: 1).
            per_page: How many items to fetch per page (default: 100).

        Returns:
            an array of tenants.

        Raises:
            PermitApiError: If the API returns an error HTTP status code.
            PermitContextError: If the configured ApiContext does not match the required endpoint
                context.
        """
        await self._ensure_access_level(ApiKeyAccessLevel.ENVIRONMENT_LEVEL_API_KEY)
        await self._ensure_context(ApiContextLevel.ENVIRONMENT)
        return await self.__tenants.get(
            "", model=list[TenantRead], params=pagination_params(page, per_page)
        )

    @validate_arguments
    async def list_tenant_users(
        self, tenant_key: str, page: int = 1, per_page: int = 100
    ) -> PaginatedResultUserRead:
        """Retrieves a list of users for a given tenant.

        Container PDP only with ``proxy_facts_via_pdp`` on: the request then goes to the
        PDP's ``/facts`` routes, which the cloud PDP does not serve. It answers 404, which
        this method raises as a ``PermitApiError`` that says so.

        Args:
            tenant_key: The key of the tenant.
            page: The page number to fetch (default: 1).
            per_page: How many items to fetch per page (default: 100).

        Returns:
            a PaginatedResultUserRead object containing the list of tenant users.

        Raises:
            PermitApiError: If the API returns an error HTTP status code.
            PermitContextError: If the configured ApiContext does not match the required endpoint
                context.
            ValueError: If ``tenant_key`` is empty, ``"."`` or ``".."``, or has a ``/``, ``?``,
                ``#``, ``%``, backslash or control character. Nothing is sent then.
        """
        tenant = path_segment(tenant_key, name="tenant_key")
        await self._ensure_access_level(ApiKeyAccessLevel.ENVIRONMENT_LEVEL_API_KEY)
        await self._ensure_context(ApiContextLevel.ENVIRONMENT)
        return await self.__tenants.get(
            f"/{tenant}/users",
            model=PaginatedResultUserRead,
            params=pagination_params(page, per_page),
        )

    @validate_arguments
    async def create_user(self, tenant_key: str, user_data: ModelInput[UserCreate]) -> UserRead:
        """Creates a user as a member of a tenant.

        The API creates the user and adds it to the tenant without any role. It answers 409
        when a user with that key already exists, whichever tenants it is in, so this cannot
        add an existing user to another tenant: grant that user a role in the tenant with
        ``api.users.assign_role()`` instead. Role assignments listed in ``user_data`` are
        granted as ``api.users.create()`` grants them, each in the tenant it names.

        The request always goes to the Permit REST API, even with ``proxy_facts_via_pdp``
        set, so ``wait_for_sync()`` does not make it wait for the PDP. A membership without a
        role does not show in ``permit.get_user_tenants()``, which lists the tenants in which
        the user has a role. ``delete_tenant_user()`` removes it.

        Needs an environment-level API key, or a broader key with the SDK's API context set
        to the environment.

        Args:
            tenant_key: The key or id of the tenant.
            user_data: The user to create, as a ``UserCreate`` or an equivalent dict.

        Returns:
            the created user, whose ``associated_tenants`` include the tenant.

        Raises:
            PermitAlreadyExistsError: If a user with this key already exists, or a role
                assignment in ``user_data`` names a tenant other than the one its resource
                instance is in.
            PermitNotFoundError: If the tenant does not exist, or a role assignment in
                ``user_data`` names a role, tenant or resource that does not exist.
            PermitApiError: If the API returns any other error HTTP status code.
            PermitContextError: If the configured ApiContext does not match the required endpoint
                context.
            ValueError: If ``tenant_key`` is empty, ``"."`` or ``".."``, or has a ``/``, ``?``,
                ``#``, ``%``, backslash or control character. Nothing is sent then.
        """
        tenant = path_segment(tenant_key, name="tenant_key")
        await self._ensure_access_level(ApiKeyAccessLevel.ENVIRONMENT_LEVEL_API_KEY)
        await self._ensure_context(ApiContextLevel.ENVIRONMENT)
        return await self.__api_tenants.post(f"/{tenant}/users", model=UserRead, json=user_data)

    @deprecated(
        "permit.api.tenants.add_user() is deprecated and will be removed in permit 4.0; "
        "use permit.api.tenants.create_user() instead."
    )
    async def add_user(self, tenant_key: str, user_data: ModelInput[UserCreate]) -> UserRead:
        """Deprecated: use ``create_user()`` instead, which this calls.

        The route creates the user, so it cannot add an existing user to a tenant.

        Args:
            tenant_key: The key or id of the tenant.
            user_data: The user to create, as a ``UserCreate`` or an equivalent dict.

        Returns:
            the created user, as ``create_user()`` returns it.
        """
        return await self.create_user(tenant_key, user_data)

    async def _get(self, tenant: str) -> TenantRead:
        return await self.__tenants.get(f"/{tenant}", model=TenantRead)

    @validate_arguments
    async def get(self, tenant_key: str) -> TenantRead:
        """Retrieves a tenant by its key.

        Container PDP only with ``proxy_facts_via_pdp`` on: the request then goes to the
        PDP's ``/facts`` routes, which the cloud PDP does not serve. It answers 404, which
        this method raises as a ``PermitApiError`` that says so.

        Args:
            tenant_key: The key of the tenant.

        Returns:
            the tenant.

        Raises:
            PermitApiError: If the API returns an error HTTP status code.
            PermitContextError: If the configured ApiContext does not match the required endpoint
                context.
            ValueError: If ``tenant_key`` is empty, ``"."`` or ``".."``, or has a ``/``, ``?``,
                ``#``, ``%``, backslash or control character. Nothing is sent then.
        """
        tenant = path_segment(tenant_key, name="tenant_key")
        await self._ensure_access_level(ApiKeyAccessLevel.ENVIRONMENT_LEVEL_API_KEY)
        await self._ensure_context(ApiContextLevel.ENVIRONMENT)
        return await self._get(tenant)

    @validate_arguments
    async def get_by_key(self, tenant_key: str) -> TenantRead:
        """Retrieves a tenant by its key.

        Alias for the get method.

        Container PDP only with ``proxy_facts_via_pdp`` on: the request then goes to the
        PDP's ``/facts`` routes, which the cloud PDP does not serve. It answers 404, which
        this method raises as a ``PermitApiError`` that says so.

        Args:
            tenant_key: The key of the tenant.

        Returns:
            the tenant.

        Raises:
            PermitApiError: If the API returns an error HTTP status code.
            PermitContextError: If the configured ApiContext does not match the required endpoint
                context.
            ValueError: If ``tenant_key`` is empty, ``"."`` or ``".."``, or has a ``/``, ``?``,
                ``#``, ``%``, backslash or control character. Nothing is sent then.
        """
        tenant = path_segment(tenant_key, name="tenant_key")
        await self._ensure_access_level(ApiKeyAccessLevel.ENVIRONMENT_LEVEL_API_KEY)
        await self._ensure_context(ApiContextLevel.ENVIRONMENT)
        return await self._get(tenant)

    @validate_arguments
    async def get_by_id(self, tenant_id: str) -> TenantRead:
        """Retrieves a tenant by its ID.

        Alias for the get method.

        Container PDP only with ``proxy_facts_via_pdp`` on: the request then goes to the
        PDP's ``/facts`` routes, which the cloud PDP does not serve. It answers 404, which
        this method raises as a ``PermitApiError`` that says so.

        Args:
            tenant_id: The ID of the tenant.

        Returns:
            the tenant.

        Raises:
            PermitApiError: If the API returns an error HTTP status code.
            PermitContextError: If the configured ApiContext does not match the required endpoint
                context.
            ValueError: If ``tenant_id`` is empty, ``"."`` or ``".."``, or has a ``/``, ``?``,
                ``#``, ``%``, backslash or control character. Nothing is sent then.
        """
        tenant = path_segment(tenant_id, name="tenant_id")
        await self._ensure_access_level(ApiKeyAccessLevel.ENVIRONMENT_LEVEL_API_KEY)
        await self._ensure_context(ApiContextLevel.ENVIRONMENT)
        return await self._get(tenant)

    @validate_arguments
    async def create(self, tenant_data: ModelInput[TenantCreate]) -> TenantRead:
        """Creates a new tenant.

        Container PDP only with ``proxy_facts_via_pdp`` on: the request then goes to the
        PDP's ``/facts`` routes, which the cloud PDP does not serve. It answers 404, which
        this method raises as a ``PermitApiError`` that says so.

        Args:
            tenant_data: The data for the new tenant.

        Returns:
            the created tenant.

        Raises:
            PermitApiError: If the API returns an error HTTP status code.
            PermitContextError: If the configured ApiContext does not match the required endpoint
                context.
        """
        await self._ensure_access_level(ApiKeyAccessLevel.ENVIRONMENT_LEVEL_API_KEY)
        await self._ensure_context(ApiContextLevel.ENVIRONMENT)
        return await self.__tenants.post("", model=TenantRead, json=tenant_data)

    @validate_arguments
    async def update(self, tenant_key: str, tenant_data: ModelInput[TenantUpdate]) -> TenantRead:
        """Updates a tenant.

        Container PDP only with ``proxy_facts_via_pdp`` on: the request then goes to the
        PDP's ``/facts`` routes, which the cloud PDP does not serve. It answers 404, which
        this method raises as a ``PermitApiError`` that says so.

        Args:
            tenant_key: The key of the tenant.
            tenant_data: The updated data for the tenant.

        Returns:
            the updated tenant.

        Raises:
            PermitApiError: If the API returns an error HTTP status code.
            PermitContextError: If the configured ApiContext does not match the required endpoint
                context.
            ValueError: If ``tenant_key`` is empty, ``"."`` or ``".."``, or has a ``/``, ``?``,
                ``#``, ``%``, backslash or control character. Nothing is sent then.
        """
        tenant = path_segment(tenant_key, name="tenant_key")
        await self._ensure_access_level(ApiKeyAccessLevel.ENVIRONMENT_LEVEL_API_KEY)
        await self._ensure_context(ApiContextLevel.ENVIRONMENT)
        return await self.__tenants.patch(f"/{tenant}", model=TenantRead, json=tenant_data)

    @validate_arguments
    async def delete(self, tenant_key: str) -> None:
        """Deletes a tenant.

        Container PDP only with ``proxy_facts_via_pdp`` on: the request then goes to the
        PDP's ``/facts`` routes, which the cloud PDP does not serve. It answers 404, which
        this method raises as a ``PermitApiError`` that says so.

        Args:
            tenant_key: The key of the tenant to delete.

        Returns:
            A promise that resolves when the tenant is deleted.

        Raises:
            PermitApiError: If the API returns an error HTTP status code.
            PermitContextError: If the configured ApiContext does not match the required endpoint
                context.
            ValueError: If ``tenant_key`` is empty, ``"."`` or ``".."``, or has a ``/``, ``?``,
                ``#``, ``%``, backslash or control character. Nothing is sent then.
        """
        tenant = path_segment(tenant_key, name="tenant_key")
        await self._ensure_access_level(ApiKeyAccessLevel.ENVIRONMENT_LEVEL_API_KEY)
        await self._ensure_context(ApiContextLevel.ENVIRONMENT)
        return await self.__tenants.delete(f"/{tenant}")

    @validate_arguments
    async def delete_tenant_user(self, tenant_key: str, user_key: str) -> None:
        """Removes a user from a tenant.

        The API removes the user's tenant-level roles in the tenant, their roles on the
        tenant's resource instances, and their membership in it, so ``list_tenant_users()``
        no longer lists the user. A member that ``create_user()`` created without a role is
        removed too. The API answers 404 when the user has no role and no membership in the
        tenant.

        When the user is then left with no role and no membership in any tenant, the API
        deletes the user, so ``create_user()`` can create a user with that key again.
        Otherwise the user stays, with their roles and memberships in the other tenants.

        Container PDP only with ``proxy_facts_via_pdp`` on: the request then goes to the
        PDP's ``/facts`` routes, which the cloud PDP does not serve. It answers 404, which
        this method raises as a ``PermitApiError`` that says so.

        Args:
            tenant_key: The key of the tenant.
            user_key: The key of the user to remove from the tenant.

        Raises:
            PermitNotFoundError: If the user has no role and no membership in the tenant.
            PermitApiError: If the API returns any other error HTTP status code.
            PermitContextError: If the configured ApiContext does not match the required endpoint
                context.
            ValueError: If ``tenant_key`` or ``user_key`` is empty, ``"."`` or ``".."``, or has a
                ``/``, ``?``, ``#``, ``%``, backslash or control character. Nothing is sent then.
        """
        tenant = path_segment(tenant_key, name="tenant_key")
        user = path_segment(user_key, name="user_key")
        await self._ensure_access_level(ApiKeyAccessLevel.ENVIRONMENT_LEVEL_API_KEY)
        await self._ensure_context(ApiContextLevel.ENVIRONMENT)
        return await self.__tenants.delete(f"/{tenant}/users/{user}")

    @validate_arguments
    async def bulk_create(
        self, tenants: ModelListInput[TenantCreate]
    ) -> TenantCreateBulkOperationResult:
        """Creates tenants in bulk.

        Container PDP only with ``proxy_facts_via_pdp`` on: the request then goes to the
        PDP's ``/facts`` routes, which the cloud PDP does not serve. It answers 404, which
        this method raises as a ``PermitApiError`` that says so.

        Args:
            tenants: The tenants to create

        Returns:
            the bulk creation report.

        Raises:
            PermitApiError: If the API returns an error HTTP status code.
            PermitContextError: If the configured ApiContext does not match the required endpoint
                context.
        """
        await self._ensure_access_level(ApiKeyAccessLevel.ENVIRONMENT_LEVEL_API_KEY)
        await self._ensure_context(ApiContextLevel.ENVIRONMENT)
        # validate_arguments has already turned the argument into a list of models.
        tenants = cast("list[TenantCreate]", tenants)
        return await self.__bulk_operations.post(
            "",
            model=TenantCreateBulkOperationResult,
            json=TenantCreateBulkOperation(operations=tenants),
        )

    @validate_arguments
    async def bulk_delete(self, tenants: builtins.list[str]) -> TenantDeleteBulkOperationResult:
        """Deletes tenants in bulk.

        Container PDP only with ``proxy_facts_via_pdp`` on: the request then goes to the
        PDP's ``/facts`` routes, which the cloud PDP does not serve. It answers 404, which
        this method raises as a ``PermitApiError`` that says so.

        Args:
            tenants: The tenants identities to delete. Each identity can be either the tenant key or
                the tenant id.

        Returns:
            the bulk delete report.

        Raises:
            PermitApiError: If the API returns an error HTTP status code.
            PermitContextError: If the configured ApiContext does not match the required endpoint
                context.
        """
        await self._ensure_access_level(ApiKeyAccessLevel.ENVIRONMENT_LEVEL_API_KEY)
        await self._ensure_context(ApiContextLevel.ENVIRONMENT)
        return await self.__bulk_operations.delete(
            "",
            model=TenantDeleteBulkOperationResult,
            json=TenantDeleteBulkOperation(idents=tenants),
        )
