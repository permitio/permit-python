from collections.abc import Generator
from contextlib import contextmanager
from types import TracebackType
from typing import Any, Literal, Self

from permit.api.api_client import PermitApiClient
from permit.api.elements import ElementsApi
from permit.config import PermitConfig
from permit.enforcement.enforcer import (
    Action,
    CheckQuery,
    Enforcer,
    Resource,
    User,
)
from permit.enforcement.interfaces import AuthorizedUsersResult, TenantDetails
from permit.logger import configure_logger, keep_log_settings
from permit.pdp_api.pdp_api_client import PermitPdpApiClient
from permit.utils.cloud_pdp import facts_proxied_to_the_cloud_pdp, is_cloud_pdp
from permit.utils.context import Context
from permit.utils.http_sessions import LoopSessions
from permit.utils.sdk_logger import sdk_logger, shown_url
from permit.utils.sync import creation_site


class Permit:
    """The Permit SDK client (asyncio): authorization checks and the Permit REST API.

    The client keeps its HTTP connections open and reuses them: one aiohttp session, with
    its own pool of connections, for the Permit API and one for the PDP, per event loop it
    is used on. They are created by the first request from each loop. Close them with
    ``await permit.close()``, or use the client as an async context manager:

    ```python
    async with Permit(token="<YOUR_API_KEY>") as permit:
        await permit.check("user", "read", "document")
    ```

    A client that is never closed leaves nothing open behind it under ``asyncio.run()``,
    which closes the loop's sessions as it shuts the loop down, nor once it is garbage
    collected while its loop runs.

    Args:
        config: The SDK configuration.
        **options: `PermitConfig` fields, used to build the configuration when `config`
            is not given.

    Warns:
        UserWarning: When ``proxy_facts_via_pdp`` is on and ``pdp`` is the cloud PDP's
            address. The facts methods of ``permit.api`` then send their requests to the
            PDP's ``/facts`` routes, which the cloud PDP does not serve. It is issued each
            time such a client is created, at the line that creates it, so Python's default
            warning filter shows it once for each such line. A client that
            ``wait_for_sync()`` yields does not issue it again.
        DeprecationWarning: When the ``log`` settings set ``json`` (``log_as_json``), to True
            or False. The setting is not applied, and permit 4.0 removes it. It is issued at
            the line that creates the client, each time, as the UserWarning is; a client that
            ``wait_for_sync()`` yields does not issue it again.
    """

    def __init__(self, config: PermitConfig | None = None, **options: Any) -> None:
        self._config: PermitConfig = config if config is not None else PermitConfig(**options)
        # The warnings below are issued at the line that created the client, past the blocking
        # client's __init__, which calls this one: no warnings.warn() stacklevel fits both.
        created_at = creation_site(self)
        # wait_for_sync() creates its client while keep_log_settings is set, from a client
        # with the same pdp and facts proxy, which has issued the warning already.
        if (
            self._config.proxy_facts_via_pdp
            and is_cloud_pdp(self._config.pdp)
            and not keep_log_settings.get()
        ):
            created_at.warn(facts_proxied_to_the_cloud_pdp(self._config.pdp), UserWarning)

        configure_logger(self._config, created_at=created_at)
        self._api_sessions = LoopSessions(ssl_context=self._config.ssl_context)
        self._pdp_sessions = LoopSessions(ssl_context=self._config.ssl_context)
        # A client made by wait_for_sync() uses the sessions of the client it was made from,
        # and leaves closing them to that client.
        self._owns_sessions = True
        self._enforcer = Enforcer(self._config)
        self._api = PermitApiClient(self._config)
        self._elements = ElementsApi(self._config)
        self._pdp_api = PermitPdpApiClient(self._config)
        self._share_sessions()
        sdk_logger.debug(
            f"Permit SDK initialized: api_url={shown_url(self._config.api_url)}, "
            f"pdp={shown_url(self._config.pdp)}"
        )

    def _share_sessions(self) -> None:
        """Make the enforcer and the API clients send their requests through the sessions."""
        self._enforcer._use_sessions(self._pdp_sessions)  # noqa: SLF001 - SDK-internal
        self._pdp_api._use_sessions(self._pdp_sessions)  # noqa: SLF001 - SDK-internal
        self._api._use_sessions(self._api_sessions)  # noqa: SLF001 - SDK-internal
        self._elements._use_sessions(self._api_sessions)  # noqa: SLF001 - SDK-internal

    def _use_connections_of(self, other: Self) -> None:
        """Send the requests through the sessions of ``other``, and leave closing them to it.

        wait_for_sync() calls it on the client it makes, with the client it is called on.
        """
        self._api_sessions = other._api_sessions
        self._pdp_sessions = other._pdp_sessions
        self._owns_sessions = False
        self._share_sessions()

    async def close(self) -> None:
        """Close the HTTP connections this client keeps open.

        It closes the sessions of the event loop it runs on, of loops already closed, and of
        loops running in other threads, on those loops, waiting for each while its loop
        runs. The session of a loop that is neither running nor closed, or that stops before
        it has closed its session, stays open until that loop shuts down its async
        generators, as ``asyncio.run()`` does, or ``close()`` runs on it. When one session
        fails to close, the others are still closed before the error is raised.

        A request still in flight when ``close()`` runs fails. Calling ``close()`` again
        closes nothing more. The client stays usable: a request sent after ``close()``
        opens new connections, which a later ``close()`` closes.

        With ``proxy_facts_via_pdp`` on, a client yielded by ``wait_for_sync()`` sends its
        requests over the connections of the client it was made from: its ``close()`` does
        nothing, and the other client's ``close()`` closes them. With it off, the default,
        ``wait_for_sync()`` yields the client itself, whose ``close()`` closes them.
        """
        if not self._owns_sessions:
            return
        try:
            await self._api_sessions.close()
        finally:
            await self._pdp_sessions.close()

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        await self.close()

    @property
    def config(self) -> PermitConfig:
        """Access the SDK configuration using this property.

        Once the SDK is initialized, the configuration is read-only.

        Examples:
            ```python
            permit = Permit(config)
            pdp_url = permit.config.pdp
            ```
        """
        return self._config.copy()

    @contextmanager
    def wait_for_sync(
        self, timeout: float = 10.0, policy: Literal["ignore", "fail"] | None = None
    ) -> Generator[Self, None, None]:
        """Context manager yielding a client whose facts writes wait for the PDP to have them.

        With ``proxy_facts_via_pdp`` on, the yielded client sends ``timeout`` with each facts
        request, as the ``X-Wait-Timeout`` header. The container PDP waits on the writes of
        these methods of ``permit.api`` only, until the change is in its own data or the
        timeout passes, so that a check sent next sees the change:

        - ``users.create()``, ``users.update()``, ``users.sync()``, ``users.assign_role()``
          and ``users.unassign_role()``;
        - ``tenants.create()``;
        - ``role_assignments.assign()`` and ``role_assignments.unassign()``;
        - ``resource_instances.create()`` and ``resource_instances.update()``;
        - ``relationship_tuples.create()``.

        A PDP older than 0.9.1 does not wait on ``users.unassign_role()`` or
        ``role_assignments.unassign()``.

        The PDP forwards every other facts request without waiting, reads included, so these
        writes return before the PDP has the change: ``users.delete()``, ``tenants.update()``,
        ``tenants.delete()``, ``tenants.delete_tenant_user()``, ``resource_instances.delete()``,
        ``relationship_tuples.delete()`` and the bulk methods.
        ``tenants.create_user()`` goes to the Permit REST API, so it does not wait either.

        Args:
            timeout: How many seconds the PDP waits for the change before it answers. With 0
                the PDP does not wait: once it has handed the change on to its data updater,
                it answers with the write's own response, whatever the policy, so a check sent
                next may still see the old data. A negative value makes the PDP wait without a
                limit, until ``api_timeout`` ends the request, though the write is done by
                then.
            policy: What the PDP does when the timeout passes first: "ignore" answers with the
                write's own response, and "fail" answers 424, which the SDK raises as a
                ``PermitApiError``; the write is done either way. None keeps the
                ``facts_sync_timeout_policy`` of this client's config, or the PDP's own
                default when that is None too.

        Yields:
            A Permit instance that is configured to wait for facts to be synced. It
                sends its requests over this client's connections, so it needs no ``close()``:
                closing this client closes them, and its own ``close()`` does nothing. With
                ``proxy_facts_via_pdp`` off, it logs a warning and yields this client itself,
                whose ``close()`` closes them.

        See Also:
            https://docs.permit.io/how-to/manage-data/local-facts-uploader
        """
        if not self._config.proxy_facts_via_pdp:
            sdk_logger.warning(
                "Tried to wait for synced facts but proxy_facts_via_pdp is disabled, ignoring..."
            )
            yield self
            return
        contextualized_config = self.config  # this copies the config
        contextualized_config.facts_sync_timeout = timeout
        if policy is not None:
            contextualized_config.facts_sync_timeout_policy = policy
        # A client of this class, so a subclass's own setup runs, that keeps the process's
        # log settings: applying this client's again would undo a client created since.
        token = keep_log_settings.set(True)
        try:
            waiting: Self = self.__class__(contextualized_config)
        finally:
            keep_log_settings.reset(token)
        waiting._use_connections_of(self)
        yield waiting

    @property
    def api(self) -> PermitApiClient:
        """Access the Permit REST API using this property.

        Examples:
            ```python
            permit = Permit(token="<YOUR_API_KEY>")
            await permit.api.roles.create(...)
            ```
        """
        return self._api

    @property
    def elements(self) -> ElementsApi:
        """Access the Permit Elements API using this property.

        Examples:
            ```python
            permit = Permit(token="<YOUR_API_KEY>")
            await permit.elements.login_as(user, tenant)
            ```
        """
        return self._elements

    @property
    def pdp_api(self) -> PermitPdpApiClient:
        """Access the Permit PDP API using this property.

        Container PDP only: the cloud PDP serves none of its routes.

        Examples:
            ```python
            permit = Permit(token="<YOUR_API_KEY>")
            await permit.pdp_api.role_assignments.list()
            ```
        """
        return self._pdp_api

    async def authorized_users(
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
            ValueError: If ``pdp`` holds an ``@``, as a URL with a user name or password
                does, or does not parse as a URL. The query is not sent.

        Examples:
            ```python
            # all the users that can close any issue?
            await permit.authorized_users("close", "issue")

            # all the users that can close an issue who's id is 1234?
            await permit.authorized_users("close", "issue:1234")

            # all the users that can close (any) issues belonging to the 't1' tenant?
            # (in a multi tenant application)
            await permit.authorized_users("close", {"type": "issue", "tenant": "t1"})
            ```
        """
        return await self._enforcer.authorized_users(action, resource, context)

    async def bulk_check(
        self,
        checks: list[CheckQuery],
        context: Context | None = None,
    ) -> list[bool]:
        """Checks many authorization queries in a single request to the PDP.

        Args:
            checks: A list of check queries, each query contain user, action, and resource.
            context: The context object representing the context in which the action is performed.
                Defaults to None.

        Returns:
            One boolean per query, in query order: True where the PDP answered
                ``"allow": true``, and False where it answered ``"allow": false``.

        Raises:
            PermitConnectionError: If an error occurs while sending the authorization request to the
                PDP, or the PDP's answer does not hold one boolean ``allow`` per query. No
                decision of the call is returned then.
            ValueError: If ``pdp`` holds an ``@``, as a URL with a user name or password
                does, or does not parse as a URL. The query is not sent.

        Examples:
            ```python
            # Bulk query of multiple check conventions
            await permit.bulk_check(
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
        return await self._enforcer.bulk_check(checks, context)

    async def check(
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
            ValueError: If ``pdp`` holds an ``@``, as a URL with a user name or password
                does, or does not parse as a URL. The query is not sent.

        Examples:
            ```python
            # can the user close any issue?
            await permit.check(user, "close", "issue")

            # can the user close any issue who's id is 1234?
            await permit.check(user, "close", "issue:1234")

            # can the user close (any) issues belonging to the 't1' tenant?
            # (in a multi tenant application)
            await permit.check(user, "close", {"type": "issue", "tenant": "t1"})
            ```
        """
        return await self._enforcer.check(user, action, resource, context)

    async def check_url(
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
            ValueError: If ``pdp`` holds an ``@``, as a URL with a user name or password
                does, or does not parse as a URL. The query is not sent.

        Examples:
            ```python
            # may alice send GET /documents/1 in the 'default' tenant?
            await permit.check_url("alice", "GET", "https://app.example.com/documents/1", "default")
            ```
        """
        return await self._enforcer.check_url(user, http_method, url, tenant, context)

    async def check_all_tenants(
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
            ValueError: If ``pdp`` holds an ``@``, as a URL with a user name or password
                does, or does not parse as a URL. The query is not sent.

        Examples:
            ```python
            # in which tenants may alice read documents?
            tenants = await permit.check_all_tenants("alice", "read", "document")
            keys = [tenant.key for tenant in tenants]

            # in which tenants may alice read the document whose key is "readme"?
            await permit.check_all_tenants("alice", "read", "document:readme")
            ```
        """
        return await self._enforcer.check_all_tenants(user, action, resource, context)

    async def get_user_permissions(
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
            ValueError: If ``pdp`` holds an ``@``, as a URL with a user name or password
                does, or does not parse as a URL. The query is not sent.
        """
        return await self._enforcer.get_user_permissions(
            user, tenants, resources, resource_types, context
        )

    async def get_user_tenants(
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
            ValueError: If ``pdp`` holds an ``@``, as a URL with a user name or password
                does, or does not parse as a URL. The query is not sent.

        Examples:
            ```python
            # the tenants in which alice has a role
            tenants = await permit.get_user_tenants("alice")
            keys = [tenant.key for tenant in tenants]
            ```
        """
        return await self._enforcer.get_user_tenants(user, context)

    async def filter_objects(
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
            ValueError: If ``pdp`` holds an ``@``, as a URL with a user name or password
                does, or does not parse as a URL. The query is not sent.
        """
        return await self._enforcer.filter_objects(user, action, context, resources)
