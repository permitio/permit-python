from typing import TYPE_CHECKING, Annotated, Literal
from uuid import UUID

from permit.utils.pydantic_version import PYDANTIC_VERSION

if TYPE_CHECKING:
    # The v1 API is what runs under either pydantic major, so type-check against it.
    from pydantic.v1 import BaseModel, Extra, Field, validate_arguments
elif PYDANTIC_VERSION < (2, 0):
    from pydantic import BaseModel, Extra, Field, validate_arguments
else:
    from pydantic.v1 import BaseModel, Extra, Field, validate_arguments

from permit.api.access_requests import ScopeKey
from permit.api.base import BasePermitApi, SimpleHttpClient, pagination_params
from permit.api.context import ApiContextLevel
from permit.api.models import (
    AccessRequestApproved,
    AccessRequestCanceled,
    AccessRequestDenied,
    AccessRequestRead,
    AccessRequestReview,
    AccessRequestReviewDeny,
    AccessRequestUserCreate,
    OperationApprovalApproved,
    OperationApprovalCanceled,
    OperationApprovalDenied,
    OperationApprovalRead,
    OperationApprovalReview,
    OperationApprovalUserCreate,
    PaginatedResultAccessRequestList,
    PaginatedResultOperationApprovalList,
    RequestStatus,
)
from permit.config import PermitConfig
from permit.utils.model_input import ModelInput
from permit.utils.path_segments import path_segment
from permit.utils.sdk_logger import MIN_SECRET_LENGTH, sdk_logger
from permit.utils.sync import SyncClass

# Printable ASCII without a space: what an HTTP header value carries as one token. "\Z", not
# "$", so a trailing newline does not pass. At least as long as the shortest secret the SDK
# redacts, so every token it sends is redacted.
ElementsToken = Annotated[str, Field(min_length=MIN_SECRET_LENGTH, regex=r"^[!-~]+\Z")]
"""The end user's Elements token: the ``element_bearer_token`` that ``login_as()`` returns.

The SDK sends it in the request's ``Authorization`` header, in place of the API key, and
never keeps it: it is not stored on the client, and while the call runs the SDK's log
records and the exceptions it raises show ``[REDACTED]`` in its place, as they do for the
API key. Only printable ASCII characters other than a space are allowed, and at least 12
of them (``permit.utils.sdk_logger.MIN_SECRET_LENGTH``, the shortest secret the SDK
redacts; a token ``login_as()`` returns is longer). Any other value, an empty one included,
raises ``pydantic.v1.ValidationError``, whose message does not show the token, and nothing
is sent.
"""

# The collections of an element's routes that the token's user acts on.
_Collection = Literal["access_requests", "operation_approval"]


def _bearer(elements_token: str) -> dict[str, str]:
    """The ``Authorization`` header of a request sent as the user of ``elements_token``."""
    return {"Authorization": f"Bearer {elements_token}"}


class EmbeddedLoginRequestOutput(BaseModel):
    """The API's answer to an Elements login request.

    `repr()` and `str()` leave out `token`, `element_bearer_token` and `redirect_url`, so a
    log line or traceback that prints the ticket does not show them: each of them logs the
    user in. Read them as attributes.
    """

    class Config:
        extra = Extra.allow

    error: str | None = Field(
        default=None,
        description="If the login request failed, this field will contain the error message",
        title="Error",
    )
    error_code: int | None = Field(
        default=None,
        description="If the login request failed, this field will contain the error code",
        title="Error Code",
    )
    token: str | None = Field(
        default=None,
        repr=False,
        description="The auth token that lets your users login into permit elements",
        title="Token",
    )
    element_bearer_token: str | None = Field(
        default=None,
        repr=False,
        description="The token of the private-browsing login "
        "(LoginMethod.supportsPrivateBrowser): your login route returns it as "
        '{"url": element_bearer_token}',
        title="Element Bearer Token",
    )
    extra: str | None = Field(
        default=None,
        description="Extra data that you can pass to the login request",
        title="Extra",
    )
    redirect_url: str = Field(
        ...,
        repr=False,
        description="The full URL to which the user should be redirected "
        "in order to complete the login process",
        title="Redirect Url",
    )


class LoginAsSchema(BaseModel):
    """Represents the schema for the loginAs request."""

    user_id: str = Field(..., description="The key (or ID) of the user the element will log in as.")
    tenant_id: str = Field(
        ...,
        description="The key (or ID) of the active tenant for the logged in user."
        "The embedded user will only be able to access the active tenant.",
    )


class UserLoginAsResponse(EmbeddedLoginRequestOutput):
    """The response to a login-as request: where to redirect, and what to send.

    `repr()` and `str()` also leave out `content`, which holds the redirect URL.
    """

    # Bare `dict` on purpose: pydantic v1 passes it through as is, while a parameterized
    # dict would be validated as a mapping and copied.
    content: dict | None = Field(  # type: ignore[type-arg]
        default=None,
        repr=False,
        description="Content to return in the response body for header/bearer login",
    )


class ElementsApi(BasePermitApi):
    """Log users into Permit Elements, and act as a logged-in user on their elements' requests.

    ``login_as()`` logs a user into Permit Elements, the embeddable UI components, in a
    tenant, with the API key.

    The other methods act as the user of an Elements login, on the access requests and the
    operation approvals of an element, through the routes the element's own interface calls.
    Early access: the API may change. Each takes the user's Elements token,
    ``elements_token`` (see ``ElementsToken``), and sends it in place of the API key: the
    API decides what the call may do from the roles that user has in the tenant of the
    login, as the element's own interface would for them. The client does not keep the
    token. Each takes the element, ``elements_config_key``, by key or id: a UUID, or a
    string made only of letters, digits and the characters ``|@+-._``, other than ``.`` and
    ``..`` (see ``permit.api.access_requests.ScopeKey``).

    Those methods need the SDK's API context set to the environment of the login: the
    environment of an environment-level API key, which the SDK looks up with the key on its
    first call, or the environment a broader key's context is set to. Each request goes to
    the Permit REST API, also with ``proxy_facts_via_pdp`` on.

    ``permit.api.access_requests`` acts on access requests with the API key in place of a
    login: a user and a tenant, by key, name who the call acts as.
    """

    def __init__(self, config: PermitConfig) -> None:
        super().__init__(config)
        self.__auth = self._build_http_client("/v2/auth")
        # Without the API key: each request of a logged-in user carries that user's token
        # instead (see `_bearer`). Its requests go through the client's shared sessions.
        self.__elements = SimpleHttpClient(
            {"base_url": config.api_url, "headers": {"Content-Type": "application/json"}},
            base_url="/v2/elements",
            timeout=config.api_timeout,
            sessions=self._sessions,
            url_setting="api_url",
        )

    async def login_as(self, user_id: str | UUID, tenant_id: str | UUID) -> UserLoginAsResponse:
        """Log a user into Permit Elements, in the context of a tenant.

        Args:
            user_id: The key or ID of the user to log in as.
            tenant_id: The key or ID of the tenant the user will be able to access.

        Returns:
            The login ticket. Your login route returns the part of it that the frontend's
                Elements login method reads: a redirect to `redirect_url` for the cookie
                login, `content` for the bearer-token and header logins, and
                `{"url": element_bearer_token}` for the private-browsing login. The API
                answers a refused login, such as one with a read-only API key, with status
                200: `error` and `error_code` are set and `token` is None. Its
                `element_bearer_token` is the `elements_token` the other methods of this
                API take.

        Raises:
            PermitApiError: If the API returns an error HTTP status code.
            ValueError: If ``api_url`` holds an ``@``, as a URL with a user name or
                password does, or does not parse as a URL. The request is not sent.
        """
        if isinstance(user_id, UUID):
            user_id = str(user_id)
        if isinstance(tenant_id, UUID):
            tenant_id = str(tenant_id)
        ticket = await self.__auth.post(
            "/elements_login_as",
            model=EmbeddedLoginRequestOutput,
            json=LoginAsSchema(user_id=user_id, tenant_id=tenant_id),
        )
        return UserLoginAsResponse(**ticket.dict(), content={"url": ticket.redirect_url})

    async def __route(self, elements_config_key: str | UUID, collection: _Collection) -> str:
        """The path of ``collection`` in the element, after ``/v2/elements``.

        The element is checked before the API context is looked up, so a refused key sends
        nothing.
        """
        element = path_segment(elements_config_key, name="elements_config_key")
        await self._ensure_context(ApiContextLevel.ENVIRONMENT)
        context = self.config.api_context
        return f"/{context.project}/{context.environment}/config/{element}/{collection}"

    # --- access requests -------------------------------------------------------------------

    @validate_arguments
    async def list_access_requests(
        self,
        *,
        elements_config_key: ScopeKey,
        elements_token: ElementsToken,
        status: RequestStatus | None = None,
        tenant: str | UUID | None = None,
        role: str | UUID | None = None,
        resource: str | UUID | None = None,
        resource_instance: str | UUID | None = None,
        page: int = 1,
        per_page: int = 100,
    ) -> PaginatedResultAccessRequestList:
        """Lists the access requests of the environment that the logged-in user may see.

        Early access: the API may change.

        A user whose permission level in the element lets them review requests sees every
        access request; other users see at most the requests they filed. Unlike
        ``permit.api.access_requests.list()``, the list is not limited to the requests filed
        through the element: pass ``tenant`` and the other filters to narrow it. A filter is
        sent only when given.

        Args:
            elements_config_key: The key or id of the element whose permission levels apply.
            elements_token: The user's Elements token (see ``ElementsToken``).
            status: Only the requests with this status, such as ``RequestStatus.pending``.
            tenant: Only the requests for a role in this tenant, by key or id.
            role: Only the requests for this role, by key or id.
            resource: Only the requests for a role on this resource type, by key or id. A
                request filed through an element of tenants is stored on the built-in tenant
                resource, whatever resource it named, so a filter that names another
                resource leaves all of them out.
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
            pydantic.v1.ValidationError: If ``elements_config_key`` is not a key or id,
                ``elements_token`` is not a token, or ``status`` is not a request status.
                Nothing is sent.
            PermitApiError: If the API returns an error HTTP status code, such as 401 when
                the token is not a valid login, 403 when the user's permission level in the
                element does not let them see requests, or 404 when there is no such element
                or no such tenant, role or resource to filter by.
            PermitConnectionError: If the request fails or takes longer than
                ``api_timeout``.
            PermitContextError: If the SDK's API context is not an environment.

        Examples:
            ```python
            ticket = await permit.elements.login_as("bob", "acme")
            pending = await permit.elements.list_access_requests(
                elements_config_key="approvals",
                elements_token=ticket.element_bearer_token,
                status=RequestStatus.pending,
                tenant="acme",
            )
            ```
        """
        params: dict[str, str | int] = dict(pagination_params(page, per_page))
        if status is not None:
            params["status"] = status.value
        if tenant is not None:
            params["tenant"] = str(tenant)
        if role is not None:
            params["role"] = str(role)
        if resource is not None:
            params["resource"] = str(resource)
        if resource_instance is not None:
            params["resource_instance_id"] = str(resource_instance)
        route = await self.__route(elements_config_key, "access_requests")
        with sdk_logger.redacting(elements_token):
            return await self.__elements.get(
                route,
                model=PaginatedResultAccessRequestList,
                params=params,
                headers=_bearer(elements_token),
            )

    @validate_arguments
    async def get_access_request(
        self,
        access_request_id: UUID,
        *,
        elements_config_key: ScopeKey,
        elements_token: ElementsToken,
    ) -> AccessRequestRead:
        """Retrieves an access request, for a logged-in user who may review it.

        Early access: the API may change.

        Args:
            access_request_id: The id of the access request.
            elements_config_key: The key or id of the element whose permission levels apply.
            elements_token: The reviewer's Elements token (see ``ElementsToken``).

        Returns:
            The access request.

        Raises:
            pydantic.v1.ValidationError: If ``elements_config_key`` is not a key or id,
                ``elements_token`` is not a token, or ``access_request_id`` is not a UUID.
                Nothing is sent.
            PermitApiError: If the API returns an error HTTP status code, such as 401 when
                the token is not a valid login, 403 when the user's permission level in the
                element does not let them review the request, or 404 when there is no such
                element or request.
            PermitConnectionError: If the request fails or takes longer than
                ``api_timeout``.
            PermitContextError: If the SDK's API context is not an environment.

        Examples:
            ```python
            request = await permit.elements.get_access_request(
                request_id, elements_config_key="approvals", elements_token=reviewer_token
            )
            ```
        """
        access_request = path_segment(access_request_id, name="access_request_id")
        route = await self.__route(elements_config_key, "access_requests")
        with sdk_logger.redacting(elements_token):
            return await self.__elements.get(
                f"{route}/{access_request}",
                model=AccessRequestRead,
                headers=_bearer(elements_token),
            )

    @validate_arguments
    async def create_access_request(
        self,
        access_request: ModelInput[AccessRequestUserCreate],
        *,
        elements_config_key: ScopeKey,
        elements_token: ElementsToken,
    ) -> AccessRequestRead:
        """Files an access request, as the logged-in user who asks for the role.

        Early access: the API may change.

        The request is pending until a reviewer approves or denies it, or the user cancels
        it. Its ``access_request_details`` name the ``tenant``, which must be the tenant of
        the login, and the ``role``, by key or id. Through an element of resource instances
        (ReBAC), they also name the ``resource`` and the ``resource_instance`` the role is
        on; through an element of tenants, the API ignores the ``resource``.

        Args:
            access_request: The request: its ``access_request_details`` and, optionally, a
                ``reason`` the reviewers see.
            elements_config_key: The key or id of the element to file the request through.
            elements_token: The Elements token of the user who asks for the role (see
                ``ElementsToken``).

        Returns:
            The pending access request.

        Raises:
            pydantic.v1.ValidationError: If ``elements_config_key`` is not a key or id,
                ``elements_token`` is not a token, or ``access_request`` lacks the tenant or
                the role. Nothing is sent.
            PermitApiError: If the API returns an error HTTP status code, such as 401 when
                the token is not a valid login, 403 when the request names a tenant other
                than the login's, or 404 when there is no such element, role or resource.
            PermitConnectionError: If the request fails or takes longer than
                ``api_timeout``.
            PermitContextError: If the SDK's API context is not an environment.

        Examples:
            ```python
            ticket = await permit.elements.login_as("alice", "acme")
            filed = await permit.elements.create_access_request(
                {"access_request_details": {"tenant": "acme", "role": "auditor"}},
                elements_config_key="approvals",
                elements_token=ticket.element_bearer_token,
            )
            ```
        """
        route = await self.__route(elements_config_key, "access_requests")
        with sdk_logger.redacting(elements_token):
            return await self.__elements.post(
                route,
                model=AccessRequestRead,
                json=access_request,
                headers=_bearer(elements_token),
            )

    @validate_arguments
    async def approve_access_request(
        self,
        access_request_id: UUID,
        review: ModelInput[AccessRequestReview],
        *,
        elements_config_key: ScopeKey,
        elements_token: ElementsToken,
    ) -> AccessRequestApproved:
        """Approves a pending access request, as the logged-in reviewer, and grants the role.

        Early access: the API may change.

        The API assigns the requester the role the request names, in its tenant, or on its
        resource instance through an element of resource instances (ReBAC).

        Args:
            access_request_id: The id of the access request.
            review: The review: an optional ``reviewer_comment`` the requester sees. Pass
                ``{}`` for none.
            elements_config_key: The key or id of the element whose permission levels apply.
            elements_token: The reviewer's Elements token (see ``ElementsToken``).

        Returns:
            The approved access request, with its reviewer and review time.

        Raises:
            pydantic.v1.ValidationError: If ``elements_config_key`` is not a key or id,
                ``elements_token`` is not a token, or ``access_request_id`` is not a UUID.
                Nothing is sent.
            PermitApiError: If the API returns an error HTTP status code, such as 401 when
                the token is not a valid login, 403 when the request is not pending, was
                filed by the reviewer, or asks for a role the reviewer's permission level in
                the element does not let them grant, or 404 when there is no such element or
                request.
            PermitConnectionError: If the request fails or takes longer than
                ``api_timeout``.
            PermitContextError: If the SDK's API context is not an environment.

        Examples:
            ```python
            await permit.elements.approve_access_request(
                request_id,
                {"reviewer_comment": "Welcome"},
                elements_config_key="approvals",
                elements_token=reviewer_token,
            )
            ```
        """
        access_request = path_segment(access_request_id, name="access_request_id")
        route = await self.__route(elements_config_key, "access_requests")
        with sdk_logger.redacting(elements_token):
            return await self.__elements.put(
                f"{route}/{access_request}/approve",
                model=AccessRequestApproved,
                json=review,
                headers=_bearer(elements_token),
            )

    @validate_arguments
    async def deny_access_request(
        self,
        access_request_id: UUID,
        review: ModelInput[AccessRequestReviewDeny],
        *,
        elements_config_key: ScopeKey,
        elements_token: ElementsToken,
    ) -> AccessRequestDenied:
        """Denies a pending access request, as the logged-in reviewer. No role is granted.

        Early access: the API may change.

        Args:
            access_request_id: The id of the access request.
            review: The review: an optional ``reviewer_comment`` the requester sees. Pass
                ``{}`` for none.
            elements_config_key: The key or id of the element whose permission levels apply.
            elements_token: The reviewer's Elements token (see ``ElementsToken``).

        Returns:
            The denied access request, with its reviewer and review time.

        Raises:
            pydantic.v1.ValidationError: If ``elements_config_key`` is not a key or id,
                ``elements_token`` is not a token, or ``access_request_id`` is not a UUID.
                Nothing is sent.
            PermitApiError: If the API returns an error HTTP status code, such as 401 when
                the token is not a valid login, 403 when the request is not pending, was
                filed by the reviewer, or asks for a role the reviewer's permission level in
                the element does not let them grant, or 404 when there is no such element or
                request.
            PermitConnectionError: If the request fails or takes longer than
                ``api_timeout``.
            PermitContextError: If the SDK's API context is not an environment.

        Examples:
            ```python
            await permit.elements.deny_access_request(
                request_id,
                {"reviewer_comment": "Ask your manager"},
                elements_config_key="approvals",
                elements_token=reviewer_token,
            )
            ```
        """
        access_request = path_segment(access_request_id, name="access_request_id")
        route = await self.__route(elements_config_key, "access_requests")
        with sdk_logger.redacting(elements_token):
            return await self.__elements.put(
                f"{route}/{access_request}/deny",
                model=AccessRequestDenied,
                json=review,
                headers=_bearer(elements_token),
            )

    @validate_arguments
    async def cancel_access_request(
        self,
        access_request_id: UUID,
        *,
        elements_config_key: ScopeKey,
        elements_token: ElementsToken,
    ) -> AccessRequestCanceled:
        """Cancels a pending access request, as the logged-in user who filed it.

        Early access: the API may change.

        Args:
            access_request_id: The id of the access request.
            elements_config_key: The key or id of the element whose permission levels apply.
            elements_token: The Elements token of the user who filed the request (see
                ``ElementsToken``).

        Returns:
            The canceled access request.

        Raises:
            pydantic.v1.ValidationError: If ``elements_config_key`` is not a key or id,
                ``elements_token`` is not a token, or ``access_request_id`` is not a UUID.
                Nothing is sent.
            PermitApiError: If the API returns an error HTTP status code, such as 401 when
                the token is not a valid login, 403 when the request is not pending or
                another user filed it, or 404 when there is no such element or request.
            PermitConnectionError: If the request fails or takes longer than
                ``api_timeout``.
            PermitContextError: If the SDK's API context is not an environment.

        Examples:
            ```python
            await permit.elements.cancel_access_request(
                filed.id, elements_config_key="approvals", elements_token=requester_token
            )
            ```
        """
        access_request = path_segment(access_request_id, name="access_request_id")
        route = await self.__route(elements_config_key, "access_requests")
        with sdk_logger.redacting(elements_token):
            return await self.__elements.put(
                f"{route}/{access_request}/cancel",
                model=AccessRequestCanceled,
                headers=_bearer(elements_token),
            )

    @validate_arguments
    async def update_access_request_reviewer(
        self,
        access_request_id: UUID,
        reviewer: ModelInput[AccessRequestReview],
        *,
        elements_config_key: ScopeKey,
        elements_token: ElementsToken,
    ) -> AccessRequestRead:
        """Changes a pending access request as the logged-in reviewer: its role, or a comment.

        Early access: the API may change.

        Only the fields set in ``reviewer`` are sent. The request stays pending.

        Args:
            access_request_id: The id of the access request.
            reviewer: The change: a ``role``, by key or id, to ask for in place of the
                request's role, and a ``reviewer_comment``.
            elements_config_key: The key or id of the element whose permission levels apply.
            elements_token: The reviewer's Elements token (see ``ElementsToken``).

        Returns:
            The access request, still pending.

        Raises:
            pydantic.v1.ValidationError: If ``elements_config_key`` is not a key or id,
                ``elements_token`` is not a token, or ``access_request_id`` is not a UUID.
                Nothing is sent.
            PermitApiError: If the API returns an error HTTP status code, such as 401 when
                the token is not a valid login, 403 when the request is not pending or the
                reviewer's permission level in the element does not let them review it, or
                404 when there is no such element, request or role.
            PermitConnectionError: If the request fails or takes longer than
                ``api_timeout``.
            PermitContextError: If the SDK's API context is not an environment.

        Examples:
            ```python
            await permit.elements.update_access_request_reviewer(
                request_id,
                {"role": "viewer", "reviewer_comment": "Viewer is enough"},
                elements_config_key="approvals",
                elements_token=reviewer_token,
            )
            ```
        """
        access_request = path_segment(access_request_id, name="access_request_id")
        route = await self.__route(elements_config_key, "access_requests")
        with sdk_logger.redacting(elements_token):
            return await self.__elements.patch(
                f"{route}/{access_request}/reviewer",
                model=AccessRequestRead,
                json=reviewer,
                headers=_bearer(elements_token),
            )

    # --- operation approvals ---------------------------------------------------------------

    @validate_arguments
    async def list_operation_approvals(
        self,
        *,
        elements_config_key: ScopeKey,
        elements_token: ElementsToken,
        status: RequestStatus | None = None,
        resource: str | UUID | None = None,
        resource_instance: str | UUID | None = None,
        page: int = 1,
        per_page: int = 100,
    ) -> PaginatedResultOperationApprovalList:
        """Lists the operation approvals in the login's tenant that the logged-in user may review.

        Early access: the API may change.

        An operation approval is listed when the user holds the reviewer role of its
        resource on its resource instance. The list is not limited to the approvals filed
        through the element. ``total_count`` counts the approvals that match the filters
        before the API leaves out those the user may not review, so a page may hold fewer.
        A filter is sent only when given.

        Args:
            elements_config_key: The key or id of an operation-approval element.
            elements_token: The user's Elements token (see ``ElementsToken``).
            status: Only the approvals with this status, such as ``RequestStatus.pending``.
            resource: Only the approvals on this resource type, by key or id.
            resource_instance: Only the approvals on this resource instance, by key or id:
                the instance's key alone, such as ``"readme"``, not ``"document:readme"``.
            page: The page number to fetch, starting at 1 (default: 1).
            per_page: How many approvals to fetch per page, at most 100 (default: 100).

        Returns:
            One page of operation approvals, with the count described above. Each one names
                its requester, by ``requesting_user_id``, email and names, and its resource
                and resource instance by key.

        Raises:
            pydantic.v1.ValidationError: If ``elements_config_key`` is not a key or id,
                ``elements_token`` is not a token, or ``status`` is not a request status.
                Nothing is sent.
            PermitApiError: If the API returns an error HTTP status code, such as 401 when
                the token is not a valid login, or 404 when there is no such element or no
                such resource or resource instance to filter by.
            PermitConnectionError: If the request fails or takes longer than
                ``api_timeout``.
            PermitContextError: If the SDK's API context is not an environment.

        Examples:
            ```python
            pending = await permit.elements.list_operation_approvals(
                elements_config_key="operations",
                elements_token=reviewer_token,
                status=RequestStatus.pending,
                resource="document",
            )
            ```
        """
        params: dict[str, str | int] = dict(pagination_params(page, per_page))
        if status is not None:
            params["status"] = status.value
        if resource is not None:
            params["resource"] = str(resource)
        if resource_instance is not None:
            params["resource_instance"] = str(resource_instance)
        route = await self.__route(elements_config_key, "operation_approval")
        with sdk_logger.redacting(elements_token):
            return await self.__elements.get(
                route,
                model=PaginatedResultOperationApprovalList,
                params=params,
                headers=_bearer(elements_token),
            )

    @validate_arguments
    async def get_operation_approval(
        self,
        operation_approval_id: UUID,
        *,
        elements_config_key: ScopeKey,
        elements_token: ElementsToken,
    ) -> OperationApprovalRead:
        """Retrieves an operation approval, for its requester or a user who may review it.

        Early access: the API may change.

        Args:
            operation_approval_id: The id of the operation approval.
            elements_config_key: The key or id of an operation-approval element.
            elements_token: The user's Elements token (see ``ElementsToken``).

        Returns:
            The operation approval.

        Raises:
            pydantic.v1.ValidationError: If ``elements_config_key`` is not a key or id,
                ``elements_token`` is not a token, or ``operation_approval_id`` is not a
                UUID. Nothing is sent.
            PermitApiError: If the API returns an error HTTP status code, such as 401 when
                the token is not a valid login, 403 when the user neither filed the approval
                nor may review it, or 404 when there is no such element or approval.
            PermitConnectionError: If the request fails or takes longer than
                ``api_timeout``.
            PermitContextError: If the SDK's API context is not an environment.

        Examples:
            ```python
            approval = await permit.elements.get_operation_approval(
                approval_id, elements_config_key="operations", elements_token=user_token
            )
            ```
        """
        operation_approval = path_segment(operation_approval_id, name="operation_approval_id")
        route = await self.__route(elements_config_key, "operation_approval")
        with sdk_logger.redacting(elements_token):
            return await self.__elements.get(
                f"{route}/{operation_approval}",
                model=OperationApprovalRead,
                headers=_bearer(elements_token),
            )

    @validate_arguments
    async def create_operation_approval(
        self,
        operation_approval: ModelInput[OperationApprovalUserCreate],
        *,
        elements_config_key: ScopeKey,
        elements_token: ElementsToken,
    ) -> OperationApprovalRead:
        """Files an operation approval, as the logged-in user who asks to perform an operation.

        Early access: the API may change.

        The approval is pending until a reviewer approves or denies it, or the user cancels
        it. Its ``access_request_details`` name the ``tenant``, which must be the tenant of
        the login, the ``resource`` and, optionally, the ``resource_instance``, by key or
        id. The API creates the resource instance in that tenant when there is no instance
        of that key, and one with a key of its own when none is named.

        Args:
            operation_approval: The approval: its ``access_request_details`` and,
                optionally, a ``reason`` the reviewers see.
            elements_config_key: The key or id of the operation-approval element to file the
                approval through.
            elements_token: The Elements token of the user who asks (see
                ``ElementsToken``).

        Returns:
            The pending operation approval.

        Raises:
            pydantic.v1.ValidationError: If ``elements_config_key`` is not a key or id,
                ``elements_token`` is not a token, or ``operation_approval`` lacks the
                tenant or the resource. Nothing is sent.
            PermitApiError: If the API returns an error HTTP status code, such as 401 when
                the token is not a valid login, 403 when the approval names a tenant other
                than the login's, or 404 when there is no such element, tenant or resource.
            PermitConnectionError: If the request fails or takes longer than
                ``api_timeout``.
            PermitContextError: If the SDK's API context is not an environment.

        Examples:
            ```python
            ticket = await permit.elements.login_as("alice", "acme")
            approval = await permit.elements.create_operation_approval(
                {
                    "access_request_details": {
                        "tenant": "acme",
                        "resource": "document",
                        "resource_instance": "readme",
                    },
                    "reason": "Publish the release notes",
                },
                elements_config_key="operations",
                elements_token=ticket.element_bearer_token,
            )
            ```
        """
        route = await self.__route(elements_config_key, "operation_approval")
        with sdk_logger.redacting(elements_token):
            return await self.__elements.post(
                route,
                model=OperationApprovalRead,
                json=operation_approval,
                headers=_bearer(elements_token),
            )

    @validate_arguments
    async def approve_operation_approval(
        self,
        operation_approval_id: UUID,
        review: ModelInput[OperationApprovalReview],
        *,
        elements_config_key: ScopeKey,
        elements_token: ElementsToken,
    ) -> OperationApprovalApproved:
        """Approves a pending operation approval, as the logged-in reviewer.

        Early access: the API may change.

        The API assigns the requester the approved role of the approval's resource, on its
        resource instance.

        Args:
            operation_approval_id: The id of the operation approval.
            review: The review: an optional ``reviewer_comment`` the requester sees. Pass
                ``{}`` for none.
            elements_config_key: The key or id of an operation-approval element.
            elements_token: The reviewer's Elements token (see ``ElementsToken``).

        Returns:
            The approved operation approval, with its reviewer and review time.

        Raises:
            pydantic.v1.ValidationError: If ``elements_config_key`` is not a key or id,
                ``elements_token`` is not a token, or ``operation_approval_id`` is not a
                UUID. Nothing is sent.
            PermitApiError: If the API returns an error HTTP status code, such as 401 when
                the token is not a valid login, 403 when the approval is not pending, was
                filed by the reviewer, or is on a resource instance the reviewer may not
                approve on, or 404 when there is no such element or approval.
            PermitConnectionError: If the request fails or takes longer than
                ``api_timeout``.
            PermitContextError: If the SDK's API context is not an environment.

        Examples:
            ```python
            await permit.elements.approve_operation_approval(
                approval_id,
                {"reviewer_comment": "Go ahead"},
                elements_config_key="operations",
                elements_token=reviewer_token,
            )
            ```
        """
        operation_approval = path_segment(operation_approval_id, name="operation_approval_id")
        route = await self.__route(elements_config_key, "operation_approval")
        with sdk_logger.redacting(elements_token):
            return await self.__elements.put(
                f"{route}/{operation_approval}/approve",
                model=OperationApprovalApproved,
                json=review,
                headers=_bearer(elements_token),
            )

    @validate_arguments
    async def deny_operation_approval(
        self,
        operation_approval_id: UUID,
        review: ModelInput[OperationApprovalReview],
        *,
        elements_config_key: ScopeKey,
        elements_token: ElementsToken,
    ) -> OperationApprovalDenied:
        """Denies a pending operation approval, as the logged-in reviewer. No role is granted.

        Early access: the API may change.

        Args:
            operation_approval_id: The id of the operation approval.
            review: The review: an optional ``reviewer_comment`` the requester sees. Pass
                ``{}`` for none.
            elements_config_key: The key or id of an operation-approval element.
            elements_token: The reviewer's Elements token (see ``ElementsToken``).

        Returns:
            The denied operation approval, with its reviewer and review time.

        Raises:
            pydantic.v1.ValidationError: If ``elements_config_key`` is not a key or id,
                ``elements_token`` is not a token, or ``operation_approval_id`` is not a
                UUID. Nothing is sent.
            PermitApiError: If the API returns an error HTTP status code, such as 401 when
                the token is not a valid login, 403 when the approval is not pending, was
                filed by the reviewer, or is on a resource instance the reviewer may not
                deny on, or 404 when there is no such element or approval.
            PermitConnectionError: If the request fails or takes longer than
                ``api_timeout``.
            PermitContextError: If the SDK's API context is not an environment.

        Examples:
            ```python
            await permit.elements.deny_operation_approval(
                approval_id,
                {"reviewer_comment": "Not this week"},
                elements_config_key="operations",
                elements_token=reviewer_token,
            )
            ```
        """
        operation_approval = path_segment(operation_approval_id, name="operation_approval_id")
        route = await self.__route(elements_config_key, "operation_approval")
        with sdk_logger.redacting(elements_token):
            return await self.__elements.put(
                f"{route}/{operation_approval}/deny",
                model=OperationApprovalDenied,
                json=review,
                headers=_bearer(elements_token),
            )

    @validate_arguments
    async def cancel_operation_approval(
        self,
        operation_approval_id: UUID,
        *,
        elements_config_key: ScopeKey,
        elements_token: ElementsToken,
    ) -> OperationApprovalCanceled:
        """Cancels a pending operation approval, as the logged-in user who filed it.

        Early access: the API may change.

        Args:
            operation_approval_id: The id of the operation approval.
            elements_config_key: The key or id of an operation-approval element.
            elements_token: The Elements token of the user who filed the approval (see
                ``ElementsToken``).

        Returns:
            The canceled operation approval.

        Raises:
            pydantic.v1.ValidationError: If ``elements_config_key`` is not a key or id,
                ``elements_token`` is not a token, or ``operation_approval_id`` is not a
                UUID. Nothing is sent.
            PermitApiError: If the API returns an error HTTP status code, such as 401 when
                the token is not a valid login, 403 when the approval is not pending or
                another user filed it, or 404 when there is no such element or approval.
            PermitConnectionError: If the request fails or takes longer than
                ``api_timeout``.
            PermitContextError: If the SDK's API context is not an environment.

        Examples:
            ```python
            await permit.elements.cancel_operation_approval(
                approval.id, elements_config_key="operations", elements_token=requester_token
            )
            ```
        """
        operation_approval = path_segment(operation_approval_id, name="operation_approval_id")
        route = await self.__route(elements_config_key, "operation_approval")
        with sdk_logger.redacting(elements_token):
            return await self.__elements.put(
                f"{route}/{operation_approval}/cancel",
                model=OperationApprovalCanceled,
                headers=_bearer(elements_token),
            )

    @validate_arguments
    async def update_operation_approval_reviewer(
        self,
        operation_approval_id: UUID,
        reviewer: ModelInput[OperationApprovalReview],
        *,
        elements_config_key: ScopeKey,
        elements_token: ElementsToken,
    ) -> OperationApprovalRead:
        """Sets the reviewer's comment on a pending operation approval, as the logged-in reviewer.

        Early access: the API may change.

        The approval stays pending.

        Args:
            operation_approval_id: The id of the operation approval.
            reviewer: The change: a ``reviewer_comment``.
            elements_config_key: The key or id of an operation-approval element.
            elements_token: The reviewer's Elements token (see ``ElementsToken``).

        Returns:
            The operation approval, still pending.

        Raises:
            pydantic.v1.ValidationError: If ``elements_config_key`` is not a key or id,
                ``elements_token`` is not a token, or ``operation_approval_id`` is not a
                UUID. Nothing is sent.
            PermitApiError: If the API returns an error HTTP status code, such as 401 when
                the token is not a valid login, 403 when the approval is not pending or the
                user may not review it, or 404 when there is no such element or approval.
            PermitConnectionError: If the request fails or takes longer than
                ``api_timeout``.
            PermitContextError: If the SDK's API context is not an environment.

        Examples:
            ```python
            await permit.elements.update_operation_approval_reviewer(
                approval_id,
                {"reviewer_comment": "Checking with the owner"},
                elements_config_key="operations",
                elements_token=reviewer_token,
            )
            ```
        """
        operation_approval = path_segment(operation_approval_id, name="operation_approval_id")
        route = await self.__route(elements_config_key, "operation_approval")
        with sdk_logger.redacting(elements_token):
            return await self.__elements.patch(
                f"{route}/{operation_approval}/reviewer",
                model=OperationApprovalRead,
                json=reviewer,
                headers=_bearer(elements_token),
            )


# Type checkers read this class from a generated stub: the SyncClass metaclass
# makes its methods blocking at runtime, which they cannot see.
if TYPE_CHECKING:
    from permit._sync_types import SyncElementsApi as SyncElementsApi
else:

    class SyncElementsApi(ElementsApi, metaclass=SyncClass):
        """Blocking variant of `ElementsApi`."""
