import weakref
from types import TracebackType
from typing import Any, Self

from permit.api.elements import SyncElementsApi
from permit.api.sync_api_client import SyncPermitApiClient
from permit.config import PermitConfig
from permit.enforcement.enforcer import (
    Action,
    CheckQuery,
    Resource,
    SyncEnforcer,
    User,
)
from permit.enforcement.interfaces import AuthorizedUsersResult, TenantDetails
from permit.pdp_api.pdp_api_client import SyncPDPApi
from permit.permit import Permit as AsyncPermit
from permit.utils.context import Context
from permit.utils.sync import _BackgroundLoop


# The blocking client keeps the blocking twins of the async client's helpers in the
# same attributes and returns plain values where the async base returns coroutines.
# That breaks substitutability on purpose, hence mypy's assignment, override and
# return-value ignores below, and ty's matching ones.
class Permit(AsyncPermit):
    """The Permit SDK client with a blocking interface.

    The client runs every blocking call on an event loop in a background daemon thread of
    its own, which it starts on the first call. Calls from any number of threads are handed
    to that thread and waited for, so they share the client's HTTP connections instead of
    each opening its own. Calling it from a thread that runs an event loop works too, and
    blocks that loop until the call returns, as any blocking call does.

    Close the client when done with it, with `close()` or a `with` block, to close its
    connections and stop the thread. A client that is never closed is cleaned up when it is
    garbage collected, or at interpreter exit; the thread never holds up the exit.

    Args:
        config: The SDK configuration.
        **options: `PermitConfig` fields, used to build the configuration when `config`
            is not given.

    Warns:
        UserWarning: When ``proxy_facts_via_pdp`` is on and ``pdp`` is the cloud PDP's
            address, as for the async client, ``permit.Permit``.

    Examples:
        ```python
        with Permit(token="<YOUR_API_KEY>") as permit:
            permit.check("user", "read", "document")
        ```
    """

    def __init__(self, config: PermitConfig | None = None, **options: Any) -> None:
        super().__init__(config, **options)
        self._enforcer = SyncEnforcer(self._config)  # type: ignore[assignment]
        self._api = SyncPermitApiClient(self._config)  # type: ignore[assignment]
        self._elements = SyncElementsApi(self._config)  # type: ignore[assignment]
        self._pdp_api = SyncPDPApi(self._config)
        self._share_sessions()
        self._background_loop = _BackgroundLoop()
        self._background_loop.bind(self._enforcer, self._api, self._elements, self._pdp_api)
        # close() and the exit hook close the sessions on the loop while the client is
        # alive; once it is collected, the sessions close themselves there. A client made by
        # wait_for_sync() uses the sessions and the loop of the client it was made from, and
        # leaves closing both to it.
        self._background_loop.set_closer(weakref.WeakMethod(self._close_sessions))

    def _use_connections_of(self, other: Self) -> None:
        """Run the calls on the loop of ``other``, through its sessions; leave closing to it."""
        super()._use_connections_of(other)
        self._background_loop = other._background_loop
        self._background_loop.bind(self._enforcer, self._api, self._elements, self._pdp_api)

    async def _close_sessions(self) -> None:
        """Close the HTTP sessions this client opened. Runs on its background loop."""
        await AsyncPermit.close(self)

    def close(self) -> None:  # type: ignore[override]  # ty: ignore[incompatible-method-override]
        """Close the client's HTTP connections and stop its background thread.

        It waits for the calls that other threads have in flight to return first. A call or a
        `close()` that another thread makes meanwhile waits until this one has finished.
        Calling it again does nothing. The client stays usable: the next call starts a new
        thread and opens new connections.

        With `proxy_facts_via_pdp` on, a client yielded by `wait_for_sync()` runs its calls on
        the thread and over the connections of the client it was made from: its `close()`
        does nothing, and the other client's `close()` closes them. With it off, the default,
        `wait_for_sync()` yields the client itself, whose `close()` closes them.

        Raises:
            RuntimeError: If called on the client's own background thread, which it has to
                stop and join. Also if the thread's event loop fails while this waits for the
                calls in flight.
            Exception: Whatever closing the HTTP connections raised, once the background
                thread has stopped.

        Examples:
            ```python
            permit = Permit(token="<YOUR_API_KEY>")
            try:
                permit.check("user", "read", "document")
            finally:
                permit.close()
            ```
        """
        if not self._owns_sessions:
            return
        self._background_loop.close()

    def __enter__(self) -> Self:
        """Return the client itself, which the end of the `with` block closes."""
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        """Close the client, as `close()` does."""
        self.close()

    def __aenter__(self) -> None:  # type: ignore[override]  # ty: ignore[incompatible-method-override]
        """Refuse `async with`, which the blocking client does not support.

        It is annotated to return None rather than an awaitable, so that type checkers reject
        `async with` on this client too, as they reject `with` on the async client.

        Raises:
            TypeError: Always. A `with` block closes this client; `async with` is for the
                async client, `permit.Permit`.
        """
        msg = (
            "permit.sync.Permit is a blocking client: use `with Permit(...) as permit:`, not "
            "`async with`. In async code, use the async client, permit.Permit."
        )
        raise TypeError(msg)

    @property
    def api(self) -> SyncPermitApiClient:  # type: ignore[override]  # ty: ignore[incompatible-property-override]
        """Access the Permit REST API using this property.

        Examples:
            ```python
            permit = Permit(token="<YOUR_API_KEY>")
            permit.api.roles.create(...)
            ```
        """
        return self._api  # type: ignore[return-value]  # ty: ignore[invalid-explicit-return]

    @property
    def elements(self) -> SyncElementsApi:  # type: ignore[override]  # ty: ignore[incompatible-property-override]
        """Access the Permit Elements API using this property.

        Examples:
            ```python
            permit = Permit(token="<YOUR_API_KEY>")
            permit.elements.login_as(user, tenant)
            ```
        """
        return self._elements  # type: ignore[return-value]  # ty: ignore[invalid-explicit-return]

    @property
    def pdp_api(self) -> SyncPDPApi:
        """Access the Permit PDP API using this property.

        Container PDP only: the cloud PDP serves none of its routes.

        Examples:
            ```python
            permit = Permit(token="<YOUR_API_KEY>")
            permit.pdp_api.role_assignments.list()
            ```
        """
        return self._pdp_api  # type: ignore[return-value]  # ty: ignore[invalid-explicit-return]

    def bulk_check(  # type: ignore[override]  # ty: ignore[incompatible-method-override]
        self,
        checks: list[CheckQuery],
        context: Context | None = None,
    ) -> list[bool]:
        """Checks many authorization queries in a single request to the PDP.

        Args:
            checks: A list of CheckQuery objects representing the authorization checks to be
                performed.
            context: The context object representing the context in which the action is performed.
                Defaults to None.

        Returns:
            One boolean per query, in query order: True where the PDP answered
                ``"allow": true``, and False where it answered ``"allow": false``.

        Raises:
            PermitConnectionError: If an error occurs while sending the authorization request to the
                PDP, or the PDP's answer does not hold one boolean ``allow`` per query. No
                decision of the call is returned then.

        Examples:
            ```python
            # Bulk query of multiple check conventions
            permit.bulk_check(
                [
                    {
                        "user": user,
                        "action": "close",
                        "resource": {"type": "issue", "key": "1234"},
                    },
                    {
                        "user": {"key": "user"},
                        "action": "close",
                        "resource": "issue:1235",
                    },
                    {
                        "user": "user_a",
                        "action": "close",
                        "resource": "issue",
                    },
                ]
            )
            ```
        """
        return self._enforcer.bulk_check(checks, context)  # type: ignore[return-value]  # ty: ignore[invalid-explicit-return]

    def check(  # type: ignore[override]  # ty: ignore[incompatible-method-override]
        self,
        user: User,
        action: Action,
        resource: Resource,
        context: Context | None = None,
    ) -> bool:
        """Checks if a user is authorized to perform an action on a resource in a context.

        Args:
            user: The user object representing the user.
            action: The action to be performed on the resource.
            resource: The resource object representing the resource.
            context: The context object representing the context in which the action is performed.
                Defaults to None.

        Returns:
            True if the PDP answered that the user is authorized (``"allow": true``), False if
                it answered that they are not (``"allow": false``).

        Raises:
            PermitConnectionError: If an error occurs while sending the authorization request to the
                PDP, or the PDP's answer has no boolean ``allow``. Any other ``allow``, such as
                ``"false"``, ``1`` or null, is not read as allowed or denied.

        Examples:
            ```python
            # can the user close any issue?
            permit.check(user, "close", "issue")

            # can the user close any issue who's id is 1234?
            permit.check(user, "close", "issue:1234")

            # can the user close (any) issues belonging to the 't1' tenant?
            # (in a multi tenant application)
            permit.check(user, "close", {"type": "issue", "tenant": "t1"})
            ```
        """
        return self._enforcer.check(user, action, resource, context)  # type: ignore[return-value]  # ty: ignore[invalid-explicit-return]

    def check_url(  # type: ignore[override]  # ty: ignore[incompatible-method-override]
        self,
        user: User,
        http_method: str,
        url: str,
        tenant: str,
        context: Context | None = None,
    ) -> bool:
        """Checks if a user is authorized to send an HTTP request to a URL, in a tenant.

        The PDP finds the URL mapping rule that matches ``http_method`` and ``url``, and
        decides whether the user may perform the rule's action on the rule's resource in
        ``tenant``, as ``check()`` decides. URL mapping rules are set up in Permit, in the
        mapping rules of a proxy config. When no rule matches, the PDP answers that the user
        is not authorized.

        Container PDP only: the cloud PDP does not serve this query. It answers 404, which
        this method raises as a ``PermitConnectionError`` that says so.

        Args:
            user: The user key, or a user dict with a ``key`` and optionally ``attributes``,
                ``email``, ``first_name`` and ``last_name``, as ``check()`` takes it.
            http_method: The request's HTTP method, such as ``"GET"``, in any case.
            url: The request's full URL, with its scheme and host, such as
                ``"https://app.example.com/documents/1"``. The PDP rejects a URL without
                them with 422.
            tenant: The key of the tenant the request is sent in.
            context: The query's context, merged over the context store's base context.
                Defaults to None.

        Returns:
            True if the PDP answered that the user is authorized (``"allow": true``), False if
                it answered that they are not (``"allow": false``), which it also answers when
                no URL mapping rule matches.

        Raises:
            PermitConnectionError: If the PDP answers 404 (as the cloud PDP does), answers any
                other error status, answers without a boolean ``allow``, or cannot be reached.

        Examples:
            ```python
            # may alice send GET /documents/1 in the 'default' tenant?
            permit.check_url("alice", "GET", "https://app.example.com/documents/1", "default")
            ```
        """
        return self._enforcer.check_url(user, http_method, url, tenant, context)  # type: ignore[return-value]  # ty: ignore[invalid-explicit-return]

    def check_all_tenants(  # type: ignore[override]  # ty: ignore[incompatible-method-override]
        self,
        user: User,
        action: Action,
        resource: Resource,
        context: Context | None = None,
    ) -> list[TenantDetails]:
        """Lists the tenants in which a user is authorized to perform an action on a resource.

        The PDP decides, as ``check()`` decides, whether the user may perform ``action`` on
        ``resource`` in each tenant, and lists the tenants in which it may. It decides in
        each tenant in turn, so it ignores the resource's tenant: a ``tenant`` in
        ``resource``, or the default tenant that the ``multi_tenancy`` settings add to a
        resource without one, changes nothing.

        Container PDP only: the cloud PDP does not serve this query. It answers 404, which
        this method raises as a ``PermitConnectionError`` that says so. On the cloud PDP,
        ``get_user_permissions()`` with no ``tenants`` filter lists the user's permissions
        in every tenant instead.

        Args:
            user: The user key, or a user dict with a ``key`` and optionally ``attributes``,
                ``email``, ``first_name`` and ``last_name``, as ``check()`` takes it.
            action: The action to be performed on the resource.
            resource: The resource type, a ``"type:key"`` string, or a resource dict, as
                ``check()`` takes it.
            context: The query's context, merged over the context store's base context.
                Defaults to None.

        Returns:
            The tenants in which the PDP answered that the user is authorized, each with its
                key and attributes, in the order the PDP lists them. Empty when the user is
                authorized in none. A PDP whose policy has not loaded yet, or that cannot read
                its policy engine's answer, answers an empty list too, as ``check()`` answers
                False then.

        Raises:
            PermitConnectionError: If the PDP answers 404 (as the cloud PDP does), answers any
                other error status, answers with a body that is not a JSON object with an
                ``allowed_tenants`` list of decisions, each with a boolean ``allow`` and a
                tenant, or cannot be reached. No tenant of the call is returned then.

        Examples:
            ```python
            # in which tenants may alice read documents?
            tenants = permit.check_all_tenants("alice", "read", "document")
            keys = [tenant.key for tenant in tenants]

            # in which tenants may alice read the document whose key is "readme"?
            permit.check_all_tenants("alice", "read", "document:readme")
            ```
        """
        return self._enforcer.check_all_tenants(user, action, resource, context)  # type: ignore[return-value]  # ty: ignore[invalid-explicit-return]

    def authorized_users(  # type: ignore[override]  # ty: ignore[incompatible-method-override]
        self,
        action: Action,
        resource: Resource,
        context: Context | None = None,
    ) -> AuthorizedUsersResult:
        """Get all the users authorized to perform an action on a resource in a context.

        Args:
            action: The action to be performed on the resource.
            resource: The resource object representing the resource.
            context: The context object representing the context in which the action is performed.
                Defaults to None.

        Returns:
            Contains all the authorized users and the role assignments that
                granted the permission.

        Raises:
            PermitConnectionError: If an error occurs while sending the authorization request to the
                PDP, or the PDP answers with a body that is not an authorized-users result.

        Examples:
            ```python
            # all the users that can close any issue?
            permit.authorized_users("close", "issue")

            # all the users that can close an issue who's id is 1234?
            permit.authorized_users("close", "issue:1234")

            # all the users that can close (any) issues belonging to the 't1' tenant?
            # (in a multi tenant application)
            permit.authorized_users("close", {"type": "issue", "tenant": "t1"})
            ```
        """
        return self._enforcer.authorized_users(action, resource, context)  # type: ignore[return-value]  # ty: ignore[invalid-explicit-return]

    def get_user_permissions(  # type: ignore[override]  # ty: ignore[incompatible-method-override]
        self,
        user: User,
        tenants: list[str] | None = None,
        resources: list[str] | None = None,
        resource_types: list[str] | None = None,
        context: Context | None = None,
    ) -> dict[str, Any]:
        """Get all permissions for a user.

        Args:
            user: The user object or user key
            tenants: Optional list of tenants to filter permissions
            resources: Optional list of resources to filter
            resource_types: Optional list of resource types to filter
            context: The query's context, which ABAC policies can read, merged over the
                context store's base context as ``check()`` merges it. When it is None (the
                default), the request carries no context, and the base context is not sent
                either; pass ``{}`` to send the base context alone.

        Returns:
            User permissions per tenant

        Raises:
            PermitConnectionError: If an error occurs while sending the request to the PDP, or
                the PDP answers with a body that is not a JSON object of permissions
        """
        return self._enforcer.get_user_permissions(  # type: ignore[return-value]  # ty: ignore[invalid-explicit-return]
            user, tenants, resources, resource_types, context
        )

    def get_user_tenants(  # type: ignore[override]  # ty: ignore[incompatible-method-override]
        self, user: User, context: Context | None = None
    ) -> list[TenantDetails]:
        """Get the tenants in which a user has a role, as the PDP knows them.

        The PDP lists a tenant when the user has a tenant-level role in it, the kind
        ``api.users.assign_role()`` grants. A role on a resource instance does not count, and
        neither does membership without a role, such as ``api.tenants.create_user()`` creates.
        The PDP answers from the data it has synced, so a change made through the API shows
        up once the PDP has it.

        Args:
            user: The user key, or a user dict with a ``key`` and optionally ``attributes``,
                ``email``, ``first_name`` and ``last_name``, as ``check()`` takes it.
            context: The query's context, merged over the context store's base context.
                Defaults to None.

        Returns:
            The user's tenants, each with its key and attributes. Empty
                when the user has no tenant-level role or the PDP does not know the user.

        Raises:
            PermitConnectionError: If the PDP answers an error status, answers with a body
                that is not a JSON list of tenants, or cannot be reached.

        Examples:
            ```python
            # the tenants in which alice has a role
            tenants = permit.get_user_tenants("alice")
            keys = [tenant.key for tenant in tenants]
            ```
        """
        return self._enforcer.get_user_tenants(user, context)  # type: ignore[return-value]  # ty: ignore[invalid-explicit-return]

    def filter_objects(  # type: ignore[override]  # ty: ignore[incompatible-method-override]
        self, user: User, action: Action, context: Context, resources: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        """Filter a list of resources, keeping only those the user is permitted to act on.

        Args:
            user: The user object or user key
            action: The action to check against every resource
            context: The context in which the action is performed
            resources: The resources to filter. Each entry may carry the keys
                `type`, `key`, `context`, `attributes` and `tenant`.

        Returns:
            The subset of ``resources`` the PDP answered ``"allow": true`` for, in their
                original order

        Raises:
            PermitConnectionError: If an error occurs while sending the request to the PDP, or
                the PDP's answer does not hold one boolean ``allow`` per resource. No resource
                is returned then.
        """
        return self._enforcer.filter_objects(user, action, context, resources)  # type: ignore[return-value]  # ty: ignore[invalid-explicit-return]
