from typing import Annotated, cast
from uuid import UUID

from pydantic import Field, GetCoreSchemaHandler, GetPydanticSchema
from pydantic_core.core_schema import CoreSchema, StringSchema

from permit.api.base import BasePermitApi, SimpleHttpClient, pagination_params
from permit.api.context import ApiContextLevel, ApiKeyAccessLevel
from permit.api.model_base import validated_call
from permit.api.models import (
    AccessRequestApproved,
    AccessRequestCanceled,
    AccessRequestDenied,
    AccessRequestRead,
    AccessRequestReview,
    AccessRequestReviewDeny,
    AccessRequestUserCreate,
    PaginatedResultAccessRequestList,
    RequestStatus,
)
from permit.utils.model_input import ModelInput
from permit.utils.path_segments import path_segment


def _matched_with_python_re(source: object, handler: GetCoreSchemaHandler) -> CoreSchema:
    """The schema of the ``str`` annotated, which matches its pattern with Python's ``re``."""
    schema = cast("StringSchema", handler(source))
    schema["regex_engine"] = "python-re"
    return schema


# Matches the pattern of the `str` it annotates with Python's `re`, the engine the SDK's
# patterns are written for, whichever engine the model or function that uses the type
# selects: pydantic's default one has no lookahead and no "\Z".
_PYTHON_RE = GetPydanticSchema(_matched_with_python_re)

# The characters a user key may hold, a superset of the tenant and element key characters.
# "\Z", not "$", so a trailing newline does not pass.
ScopeKey = Annotated[str, Field(pattern=r"^(?!\.\.?\Z)[A-Za-z0-9|@+\-._]+\Z"), _PYTHON_RE] | UUID
"""The key or id of an element, a user or a tenant, as one segment of the request path.

A UUID, or a string made only of letters, digits and the characters ``|@+-._``, other than
``.`` and ``..``, which an HTTP client resolves as dot segments. The API takes a call's
authority from the user and tenant the path names, so a method raises
``pydantic.ValidationError`` for any other value and sends nothing.

A model or a ``pydantic.validate_call`` function of yours may use it too, with any
``regex_engine``: the type matches its pattern with Python's ``re`` itself.
"""


class AccessRequestsApi(BasePermitApi):
    """File and review access requests: a user asks for a role, a reviewer grants or refuses it.

    Early access: the API may change.

    An access request asks for a role in a tenant, or, through an element of resource
    instances (ReBAC), a role on one resource instance. It is filed through a Permit Elements
    element, by its key or id. While it is pending, the requester can cancel it and a
    reviewer can deny it or approve it; approving it assigns the role to the requester.

    Every method acts as one user in one tenant, which the keyword-only arguments
    ``user_key`` and ``tenant_key`` name, by key or id, through the element
    ``elements_config_key``. The API decides what the call may do from that user's roles in
    that tenant and the permission levels the element gives those roles, as the element's
    own interface would for that user: who may file a request, who sees which requests, and
    who may review one. The user must belong to the tenant.

    Each scope argument is a key or id: a UUID, or a string made only of letters, digits and
    the characters ``|@+-._``, other than ``.`` and ``..``. Any other value, such as one with
    a ``/``, could make the request name another user, tenant or element, so the method
    raises ``pydantic.ValidationError`` and sends nothing.

    Every method needs an environment-level API key, or a project- or organization-level
    key with the SDK's API context set to the environment. Each request goes to the Permit
    REST API, also with ``proxy_facts_via_pdp`` on.
    """

    def __access_requests(
        self, elements_config_key: ScopeKey, user_key: ScopeKey, tenant_key: ScopeKey
    ) -> SimpleHttpClient:
        element = path_segment(elements_config_key, name="elements_config_key")
        user = path_segment(user_key, name="user_key")
        tenant = path_segment(tenant_key, name="tenant_key")
        return self._build_http_client(
            f"/v2/facts/{self.config.api_context.project}/{self.config.api_context.environment}"
            f"/access_requests/{element}/user/{user}/tenant/{tenant}"
        )

    async def __ensure_environment(self) -> None:
        await self._ensure_access_level(ApiKeyAccessLevel.ENVIRONMENT_LEVEL_API_KEY)
        await self._ensure_context(ApiContextLevel.ENVIRONMENT)

    @validated_call
    async def list(
        self,
        *,
        elements_config_key: ScopeKey,
        user_key: ScopeKey,
        tenant_key: ScopeKey,
        status: RequestStatus | None = None,
        role: str | UUID | None = None,
        resource: str | UUID | None = None,
        resource_instance: str | UUID | None = None,
        page: int = 1,
        per_page: int = 100,
    ) -> PaginatedResultAccessRequestList:
        """Lists the access requests filed through an element that the user may see.

        Early access: the API may change.

        A user whose permission level in the element lets them review requests sees every
        request filed through it; other users see at most the requests they filed. A filter
        is sent only when given.

        Needs an environment-level API key, or a broader key with the SDK's API context
        set to the environment.

        Args:
            elements_config_key: The key or id of the element the requests were filed
                through.
            user_key: The key or id of the user the call acts as.
            tenant_key: The key or id of the tenant the user acts in.
            status: Only the requests with this status, such as ``RequestStatus.pending``.
            role: Only the requests for this role, by key or id.
            resource: Only the requests for a role on this resource type, by key or id.
            resource_instance: For an element of resource instances (ReBAC), the resource
                instance whose requests to list, by key or id: the instance's key alone, such
                as ``"readme"``, not ``"document:readme"``. The API requires it for such an
                element and ignores it for an element of tenants.
            page: The page number to fetch, starting at 1 (default: 1).
            per_page: How many requests to fetch per page, at most 100 (default: 100).

        Returns:
            One page of access requests, with the total count. Each one names its
                requester, by ``requesting_user_id``, email and names.

        Raises:
            pydantic.ValidationError: If a scope argument is not a key or id, or
                ``status`` is not a request status. Nothing is sent.
            PermitApiError: If the API returns an error HTTP status code, such as 401 when
                the user does not belong to the tenant, 403 when the user's permission level
                in the element does not let them see requests, or 404 when there is no such
                element or no such role or resource to filter by.
            PermitContextError: If the configured ApiContext does not match the required endpoint
                context.
        """
        await self.__ensure_environment()
        params: dict[str, str | int] = dict(pagination_params(page, per_page))
        if status is not None:
            params["status"] = status.value
        if role is not None:
            params["role"] = str(role)
        if resource is not None:
            params["resource"] = str(resource)
        if resource_instance is not None:
            params["resource_instance_id"] = str(resource_instance)
        return await self.__access_requests(elements_config_key, user_key, tenant_key).get(
            "", model=PaginatedResultAccessRequestList, params=params
        )

    @validated_call
    async def get(
        self,
        access_request_id: UUID,
        *,
        elements_config_key: ScopeKey,
        user_key: ScopeKey,
        tenant_key: ScopeKey,
    ) -> AccessRequestRead:
        """Retrieves an access request, for a user who may review it.

        Early access: the API may change.

        Needs an environment-level API key, or a broader key with the SDK's API context
        set to the environment.

        Args:
            access_request_id: The id of the access request.
            elements_config_key: The key or id of the element the request was filed through.
            user_key: The key or id of the user the call acts as.
            tenant_key: The key or id of the tenant the user acts in.

        Returns:
            The access request.

        Raises:
            pydantic.ValidationError: If a scope argument is not a key or id, or
                ``access_request_id`` is not a UUID. Nothing is sent.
            PermitApiError: If the API returns an error HTTP status code, such as 401 when
                the user does not belong to the tenant, 403 when the user's permission level
                in the element does not let them review the request, or 404 when there is no
                such element or request.
            PermitContextError: If the configured ApiContext does not match the required endpoint
                context.
        """
        access_request = path_segment(access_request_id, name="access_request_id")
        await self.__ensure_environment()
        return await self.__access_requests(elements_config_key, user_key, tenant_key).get(
            f"/{access_request}", model=AccessRequestRead
        )

    @validated_call
    async def create(
        self,
        access_request: ModelInput[AccessRequestUserCreate],
        *,
        elements_config_key: ScopeKey,
        user_key: ScopeKey,
        tenant_key: ScopeKey,
    ) -> AccessRequestRead:
        """Files an access request, as the user who asks for the role.

        Early access: the API may change.

        The request is pending until a reviewer approves or denies it, or the user cancels
        it. Its ``access_request_details`` name the ``tenant`` and the ``role``, by key or
        id. Through an element of resource instances (ReBAC), they also name the
        ``resource`` or the ``resource_instance`` the role is on; through an element of
        tenants, the API ignores the ``resource``.

        Needs an environment-level API key, or a broader key with the SDK's API context
        set to the environment.

        Args:
            access_request: The request: its ``access_request_details`` and, optionally, a
                ``reason`` the reviewers see.
            elements_config_key: The key or id of the element to file the request through.
            user_key: The key or id of the user who asks for the role.
            tenant_key: The key or id of the tenant the user acts in, which must be the
                tenant the request names.

        Returns:
            The pending access request.

        Raises:
            pydantic.ValidationError: If a scope argument is not a key or id, or
                ``access_request`` lacks the tenant or the role. Nothing is sent.
            PermitApiError: If the API returns an error HTTP status code, such as 401 when
                the user does not belong to the tenant, 403 when the user's permission level
                in the element does not let them file requests or the request names another
                tenant, or 404 when there is no such element, role or resource.
            PermitContextError: If the configured ApiContext does not match the required endpoint
                context.
        """
        await self.__ensure_environment()
        return await self.__access_requests(elements_config_key, user_key, tenant_key).post(
            "", model=AccessRequestRead, json=access_request
        )

    @validated_call
    async def approve(
        self,
        access_request_id: UUID,
        review: ModelInput[AccessRequestReview],
        *,
        elements_config_key: ScopeKey,
        user_key: ScopeKey,
        tenant_key: ScopeKey,
    ) -> AccessRequestApproved:
        """Approves a pending access request, as its reviewer, and grants the role it asks for.

        Early access: the API may change.

        The API assigns the requester the role the request names, in its tenant, or on its
        resource instance through an element of resource instances (ReBAC).

        Needs an environment-level API key, or a broader key with the SDK's API context
        set to the environment.

        Args:
            access_request_id: The id of the access request.
            review: The review: an optional ``reviewer_comment`` the requester sees. Pass
                ``{}`` for none.
            elements_config_key: The key or id of the element the request was filed through.
            user_key: The key or id of the reviewer the call acts as.
            tenant_key: The key or id of the tenant the reviewer acts in.

        Returns:
            The approved access request, with its reviewer and review time.

        Raises:
            pydantic.ValidationError: If a scope argument is not a key or id, or
                ``access_request_id`` is not a UUID. Nothing is sent.
            PermitApiError: If the API returns an error HTTP status code, such as 401 when
                the reviewer does not belong to the tenant, 403 when the request is not
                pending, was filed by the reviewer, or asks for a role the reviewer's
                permission level in the element does not let them grant, or 404 when there
                is no such element or request.
            PermitContextError: If the configured ApiContext does not match the required endpoint
                context.
        """
        access_request = path_segment(access_request_id, name="access_request_id")
        await self.__ensure_environment()
        return await self.__access_requests(elements_config_key, user_key, tenant_key).put(
            f"/{access_request}/approve", model=AccessRequestApproved, json=review
        )

    @validated_call
    async def deny(
        self,
        access_request_id: UUID,
        review: ModelInput[AccessRequestReviewDeny],
        *,
        elements_config_key: ScopeKey,
        user_key: ScopeKey,
        tenant_key: ScopeKey,
    ) -> AccessRequestDenied:
        """Denies a pending access request, as its reviewer. No role is granted.

        Early access: the API may change.

        Needs an environment-level API key, or a broader key with the SDK's API context
        set to the environment.

        Args:
            access_request_id: The id of the access request.
            review: The review: an optional ``reviewer_comment`` the requester sees. Pass
                ``{}`` for none.
            elements_config_key: The key or id of the element the request was filed through.
            user_key: The key or id of the reviewer the call acts as.
            tenant_key: The key or id of the tenant the reviewer acts in.

        Returns:
            The denied access request, with its reviewer and review time.

        Raises:
            pydantic.ValidationError: If a scope argument is not a key or id, or
                ``access_request_id`` is not a UUID. Nothing is sent.
            PermitApiError: If the API returns an error HTTP status code, such as 401 when
                the reviewer does not belong to the tenant, 403 when the request is not
                pending, was filed by the reviewer, or asks for a role the reviewer's
                permission level in the element does not let them grant, or 404 when there
                is no such element or request.
            PermitContextError: If the configured ApiContext does not match the required endpoint
                context.
        """
        access_request = path_segment(access_request_id, name="access_request_id")
        await self.__ensure_environment()
        return await self.__access_requests(elements_config_key, user_key, tenant_key).put(
            f"/{access_request}/deny", model=AccessRequestDenied, json=review
        )

    @validated_call
    async def cancel(
        self,
        access_request_id: UUID,
        *,
        elements_config_key: ScopeKey,
        user_key: ScopeKey,
        tenant_key: ScopeKey,
    ) -> AccessRequestCanceled:
        """Cancels a pending access request, as the user who filed it.

        Early access: the API may change.

        Needs an environment-level API key, or a broader key with the SDK's API context
        set to the environment.

        Args:
            access_request_id: The id of the access request.
            elements_config_key: The key or id of the element the request was filed through.
            user_key: The key or id of the user who filed the request.
            tenant_key: The key or id of the tenant the user acts in.

        Returns:
            The canceled access request.

        Raises:
            pydantic.ValidationError: If a scope argument is not a key or id, or
                ``access_request_id`` is not a UUID. Nothing is sent.
            PermitApiError: If the API returns an error HTTP status code, such as 401 when
                the user does not belong to the tenant, 403 when the request is not pending
                or another user filed it, or 404 when there is no such element or request.
            PermitContextError: If the configured ApiContext does not match the required endpoint
                context.
        """
        access_request = path_segment(access_request_id, name="access_request_id")
        await self.__ensure_environment()
        return await self.__access_requests(elements_config_key, user_key, tenant_key).put(
            f"/{access_request}/cancel", model=AccessRequestCanceled
        )

    @validated_call
    async def update_reviewer(
        self,
        access_request_id: UUID,
        reviewer: ModelInput[AccessRequestReview],
        *,
        elements_config_key: ScopeKey,
        user_key: ScopeKey,
        tenant_key: ScopeKey,
    ) -> AccessRequestRead:
        """Changes a pending access request as its reviewer: the role it asks for, or a comment.

        Early access: the API may change.

        Only the fields set in ``reviewer`` are sent. The request stays pending.

        Needs an environment-level API key, or a broader key with the SDK's API context
        set to the environment.

        Args:
            access_request_id: The id of the access request.
            reviewer: The change: a ``role``, by key or id, to ask for in place of the
                request's role, and a ``reviewer_comment``.
            elements_config_key: The key or id of the element the request was filed through.
            user_key: The key or id of the reviewer the call acts as.
            tenant_key: The key or id of the tenant the reviewer acts in.

        Returns:
            The access request, still pending.

        Raises:
            pydantic.ValidationError: If a scope argument is not a key or id, or
                ``access_request_id`` is not a UUID. Nothing is sent.
            PermitApiError: If the API returns an error HTTP status code, such as 401 when
                the reviewer does not belong to the tenant, 403 when the request is not
                pending or the reviewer's permission level in the element does not let them
                review it, or 404 when there is no such element, request or role.
            PermitContextError: If the configured ApiContext does not match the required endpoint
                context.
        """
        access_request = path_segment(access_request_id, name="access_request_id")
        await self.__ensure_environment()
        return await self.__access_requests(elements_config_key, user_key, tenant_key).patch(
            f"/{access_request}/reviewer", model=AccessRequestRead, json=reviewer
        )
