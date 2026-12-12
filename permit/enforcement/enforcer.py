import asyncio
import json
import sys
import time
from http import HTTPStatus
from pprint import pformat
from typing import TYPE_CHECKING, Any, NamedTuple, NotRequired, TypeVar, Union

import aiohttp
from aiohttp import ClientTimeout
from pydantic import ValidationError
from typing_extensions import TypedDict

from permit.api.model_base import parse_as
from permit.config import PermitConfig
from permit.enforcement.interfaces import (
    AuthorizedUsersResult,
    ResourceInput,
    TenantDetails,
    UserInput,
)
from permit.exceptions import (
    _UNDECODABLE_JSON,
    PermitConnectionError,
    _request_timed_out,
    _scrubbed_text,
    _shown_answer,
    _timed_out_after,
)

# Re-exported: this module defined the link before the module that now does.
from permit.utils.cloud_pdp import SETUP_PDP_DOCS_LINK as SETUP_PDP_DOCS_LINK
from permit.utils.cloud_pdp import (
    USE_A_CONTAINER_PDP_FOR_ALL_TENANTS,
    container_pdp_only_message,
)
from permit.utils.context import Context, ContextStore
from permit.utils.dicts import deep_merge
from permit.utils.http_sessions import LoopSessions
from permit.utils.sdk_logger import sdk_logger, shown_url, url_refusal
from permit.utils.sync import SyncClass

RESOURCE_DELIMITER = ":"

# At runtime the aliases keep the bare `dict`, so `isinstance(value, User)` still
# works, which it does not with a parameterized dict. Type checkers get
# `Dict[str, Any]`, since pyright's strict mode reports a bare `dict` in a
# signature as partially unknown.
if TYPE_CHECKING:
    User = dict[str, Any] | str
    Resource = dict[str, Any] | str
else:
    # Public aliases, so the runtime objects stay the `typing.Union`s they were.
    User = Union[dict, str]  # noqa: UP007
    Resource = Union[dict, str]  # noqa: UP007
Action = str

# A resource string is "type" or "type:key".
_MAX_RESOURCE_STRING_PARTS = 2

_DECISION = 'a JSON object whose "allow" is true or false'
_TENANT_DECISION = (
    'a JSON object whose "allow" is true or false and whose "tenant" is a JSON object with a "key" '
    'and, if any, an object "attributes"'
)

# Where the error for a 200 answer the SDK cannot read sends the operator to look.
_CHECK_THE_PDP_URL = (
    "Check that the PDP URL points at a Permit PDP, and that nothing in between, such as a "
    "proxy, rewrites its answers."
)
_CHECK_THE_PDP_LOGS = (
    "A container PDP older than 0.9.0 answers an empty decision list when its policy engine "
    "gives no bulk result, for example before its policy has loaded. Check the PDP's logs."
)

_Parsed = TypeVar("_Parsed")


async def read_error_body(response: aiohttp.ClientResponse) -> str:
    """Read an error response body without assuming it is JSON.

    The PDP returns its auth rejections as plain text with no content-type
    header, so calling ``.json()`` on them raises ``aiohttp.ContentTypeError``
    -- which is an ``aiohttp.ClientError``, and is therefore swallowed by the
    surrounding handler and re-reported as "cannot connect to the PDP
    container". A 403 for a wrong API key was indistinguishable from the PDP
    being down, which is a genuinely misleading error to hand a user.

    Every API key the SDK knows is replaced with ``[REDACTED]``: the body goes into
    the SDK's log record and into the PermitConnectionError raised to the caller,
    and a PDP may echo back the key it rejected.
    """
    return sdk_logger.scrub(await _read_body_text(response))


async def _read_body_text(response: aiohttp.ClientResponse) -> str:
    try:
        return repr(await response.json())
    except (aiohttp.ClientError, *_UNDECODABLE_JSON):
        pass
    try:
        # As text, with bytes not valid in its charset replaced: a UnicodeDecodeError isn't
        # a PermitError, and keeps the raw, unscrubbed bytes.
        text = (await _scrubbed_text(response)).strip()
    except aiohttp.ClientError:
        return "<error body could not be read>"
    return text or "<empty error body>"


def _read_decision(answer: object) -> bool | None:
    """Read one decision of the PDP: the ``allow`` of ``answer``.

    True only for the JSON boolean true and False only for the JSON boolean false. Nothing
    is coerced, and no default stands in for a missing ``allow``.

    Returns:
        The decision, or None when ``answer`` is not a JSON object whose ``allow`` is a
            boolean.
    """
    if not isinstance(answer, dict):
        return None
    allow = answer.get("allow")
    if allow is True or allow is False:
        return allow
    return None


def _bulk_decisions(answer: object) -> object:
    """The decision list of an ``/allowed/bulk`` answer, or None for an answer without one.

    The PDP sends it as ``{"allow": [...]}``, or as ``{"result": {"allow": [...]}}``. A
    top-level ``allow`` is the list whatever it holds.
    """
    if not isinstance(answer, dict):
        return None
    if "allow" in answer:
        return answer["allow"]
    result = answer.get("result")
    return result.get("allow") if isinstance(result, dict) else None


def _user_permissions(answer: object) -> dict[str, Any] | None:
    """The permissions in a ``/user-permissions`` answer, or None for one of another shape.

    The PDP sends the permissions object itself, or ``{"result": {"permissions": {...}}}``.
    """
    if isinstance(answer, dict) and "result" in answer:
        result = answer["result"]
        answer = result.get("permissions") if isinstance(result, dict) else None
    return answer if isinstance(answer, dict) else None


def _parsed(type_: type[_Parsed], answer: object) -> _Parsed | None:
    """``answer`` parsed as ``type_``, or None when it does not have that shape."""
    try:
        return parse_as(type_, answer)
    except ValidationError:
        return None


def _tenant_decision(entry: object) -> tuple[bool, TenantDetails] | None:
    """Read one entry of an ``/allowed/all-tenants`` answer: a decision and its tenant.

    Returns:
        The decision, read as ``_read_decision`` reads it, and the tenant it was made in, or
            None when ``entry`` is not a JSON object with a boolean ``allow`` and a tenant.
    """
    decision = _read_decision(entry)
    if decision is None or not isinstance(entry, dict):
        return None
    tenant = _parsed(TenantDetails, entry.get("tenant"))
    return None if tenant is None else (decision, tenant)


class CheckQuery(TypedDict):
    """One authorization query of a `bulk_check()` call."""

    user: User
    action: Action
    resource: Resource
    context: NotRequired[Context | None]


class _TimeoutConfig(TypedDict, total=False):
    timeout: ClientTimeout


class _DecisionQuery(NamedTuple):
    """The query of a ``check()`` decision: its user and resource, normalized, and its body."""

    user: UserInput
    resource: ResourceInput
    body: dict[str, Any]


class Enforcer:
    """Sends authorization queries to the PDP."""

    def __init__(self, config: PermitConfig) -> None:
        self._config = config
        self._context_store = ContextStore()
        self._headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self._config.token}",
        }
        self._base_url = self._config.pdp
        # The PDP URL as error messages show it. Every query refuses a pdp that may hold a
        # user name or password before it is sent (`_send_query`), so no message is written
        # for one; should one be, it shows `<url with credentials hidden>`.
        self._shown_pdp_url = shown_url(self._config.pdp)
        # Worked out once, since pdp does not change: a refused query raises it before any of
        # its frames holds the URL.
        self._url_refusal = url_refusal("pdp", self._config.pdp)
        self._sessions = LoopSessions(ssl_context=self._config.ssl_context)

    def _use_sessions(self, sessions: LoopSessions) -> None:
        """Send the queries through ``sessions`` from now on."""
        self._sessions = sessions

    @property
    def context_store(self) -> ContextStore:
        """The base context merged into every query.

        It is exposed so the application can set up flexible contextual behavior for
        authorization queries.
        """
        return self._context_store

    async def _send_query(
        self, session: aiohttp.ClientSession, path: str, data: str
    ) -> aiohttp.ClientResponse:
        """POST the decision query ``data`` to ``path``, and once more if its connection broke.

        The session keeps connections open for reuse, and the PDP, or a proxy in between,
        may close one while it is idle, or just as a query goes out on it. aiohttp sends a GET
        again when that happens, but not a POST. A decision query changes nothing, so it is
        sent once more when it fails that way before any answer arrived, as aiohttp does for
        a GET, within what is left of its timeout. One that could not open a connection is
        not sent again.

        Args:
            session: The session to send the query through.
            path: The PDP route of the query, as in ``/allowed``.
            data: The query, as JSON.

        Returns:
            The PDP's response, its body not read yet: use it as an async context manager.

        Raises:
            ValueError: If ``pdp`` may hold a user name or password (see ``url_refusal``).
                Nothing is sent.
        """
        if self._url_refusal is not None:
            raise ValueError(self._url_refusal)
        url = f"{self._base_url}{path}"
        timeout = self._timeout_config.get("timeout", session.timeout)
        started = time.monotonic()
        try:
            return await session.post(url, data=data, headers=self._headers, timeout=timeout)
        # What aiohttp raises when the connection broke before any answer arrived. A
        # ClientConnectorError, which subclasses ClientOSError, is a connection that could
        # not be opened: aiohttp sends no request again after one, and neither does this.
        except (aiohttp.ServerDisconnectedError, aiohttp.ClientOSError) as error:
            time_left = self._time_left(timeout, started)
            if isinstance(error, aiohttp.ClientConnectorError) or time_left is None:
                raise
            sdk_logger.debug(
                f"The connection closed before the PDP answered POST {url} "
                f"({type(error).__name__}): sending the query again."
            )
        # Sent after the `except` block, so the first failure is not the context of a second.
        return await session.post(url, data=data, headers=self._headers, timeout=time_left)

    @staticmethod
    def _time_left(timeout: ClientTimeout, started: float) -> ClientTimeout | None:
        """``timeout`` with its total cut to what is left of it since ``started``.

        Args:
            timeout: The timeout of a request.
            started: When the request started, by ``time.monotonic()``.

        Returns:
            The timeout to give the rest of the request, or None when no time is left:
                aiohttp reads a total of 0 or less as no limit at all.
        """
        if timeout.total is None:
            return timeout
        left = timeout.total - (time.monotonic() - started)
        if left <= 0:
            return None
        return ClientTimeout(
            total=left,
            connect=timeout.connect,
            sock_read=timeout.sock_read,
            sock_connect=timeout.sock_connect,
            ceil_threshold=timeout.ceil_threshold,
        )

    @property
    def _timeout_config(self) -> _TimeoutConfig:
        timeout_config: _TimeoutConfig = {}
        if self._config.pdp_timeout is not None:
            timeout_config["timeout"] = ClientTimeout(total=self._config.pdp_timeout)
        return timeout_config

    async def _unreadable_answer(
        self,
        method: str,
        problem: str,
        response: aiohttp.ClientResponse,
        *,
        hint: str = _CHECK_THE_PDP_URL,
    ) -> PermitConnectionError:
        """Log a 200 answer ``method`` cannot read at ERROR, and build the error to raise.

        Args:
            method: The method that sent the query, as in ``permit.check()``.
            problem: What is wrong with the answer.
            response: The PDP's response.
            hint: Where the operator should look for the cause.

        Returns:
            The error. Its message and the log record show the body with every API key
                replaced, cut to ``_SHOWN_ANSWER_LIMIT`` characters.
        """
        body = _shown_answer(await _read_body_text(response))
        msg = (
            f"{method} got status 200 from the PDP at {self._shown_pdp_url}, but {problem}, "
            f"so the SDK cannot read an answer from it.\n"
            f"Response body: {body}\n"
            f"{hint}\n"
            f"Read more about setting up the PDP at {SETUP_PDP_DOCS_LINK}"
        )
        sdk_logger.error(msg)
        return PermitConnectionError(msg)

    def _timed_out(
        self,
        method: str,
        path: str,
        timeout: asyncio.TimeoutError,
        *,
        session: aiohttp.ClientSession,
        handled: BaseException | None,
    ) -> tuple[PermitConnectionError, asyncio.TimeoutError]:
        """Log a query that ran out of time at ERROR, and build the error to raise.

        Args:
            method: The method that sent the query, as in ``permit.check()``.
            path: The PDP route the query was sent to, as in ``/allowed``.
            timeout: The timeout aiohttp raised.
            session: The session that sent the query, whose timeout applies when
                ``pdp_timeout`` is not set.
            handled: The exception the application was handling when it called the SDK.

        Returns:
            The error, and the exception to raise it from (see ``_request_timed_out``).
        """
        timed_out = _timed_out_after(self._timeout_config.get("timeout"), session.timeout)
        msg = (
            f"{method} {timed_out} waiting for the PDP to answer POST "
            f"{self._shown_pdp_url}{path}.\n"
            f"Check that the PDP is running at {self._shown_pdp_url} and accepting requests, "
            f"or give it longer with pdp_timeout.\n"
            f"Read more about setting up the PDP at {SETUP_PDP_DOCS_LINK}"
        )
        return _request_timed_out(msg, timeout, handled=handled)

    async def _read_answer(self, method: str, response: aiohttp.ClientResponse) -> object:
        """The JSON value of the PDP's 200 answer to ``method``'s query.

        Raises:
            PermitConnectionError: If the body is not JSON.
        """
        try:
            return await response.json()
        except aiohttp.ContentTypeError:
            # The media type alone: a parameter of the header may echo the API key.
            problem = f"the answer is labelled {response.content_type}, not JSON"
        except _UNDECODABLE_JSON:
            problem = "the answer is not valid JSON"
        # Raised after the `except` block: aiohttp's error keeps the request's headers, the
        # API key among them, and a decode error the raw body, so neither may become this
        # error's context.
        raise await self._unreadable_answer(method, problem, response)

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
        context = context or {}

        normalized_resource: ResourceInput = self._normalize_resource(
            self._resource_from_string(resource, "permit.authorized_users()")
            if isinstance(resource, str)
            else ResourceInput(**resource)
        )
        query_context = self._context_store.get_derived_context(context)
        request_body = {
            "action": action,
            "resource": normalized_resource.model_dump(exclude_unset=True),
            "context": query_context,
        }

        handled = sys.exc_info()[1]  # the application's, if any: left as it is
        session = await self._sessions.current()
        try:
            async with await self._send_query(
                session, "/authorized_users", json.dumps(request_body)
            ) as response:
                if response.status != HTTPStatus.OK:
                    if response.status == HTTPStatus.NOT_IMPLEMENTED:
                        msg = (
                            f"Permit SDK got an error: {response.status}, "
                            f"and cannot connect to the PDP container."
                            f"\nPlease ensure you are not using ABAC/ReBAC policies,"
                            f"as the cloud PDP is not compatible with these kinds "
                            f"of policies.\n"
                            f"Also, please check your configuration and "
                            f"make sure it's running at {self._shown_pdp_url} "
                            f"and accepting requests.\n"
                            f"Read more about setting up the PDP at {SETUP_PDP_DOCS_LINK}"
                        )
                        raise PermitConnectionError(msg)

                    error_body = await read_error_body(response)
                    sdk_logger.error(
                        "error in permit.authorized_users({}, {}):\n{}\n{}".format(
                            action,
                            self._resource_repr(normalized_resource),
                            f"status code: {response.status}",
                            error_body,
                        )
                    )
                    msg = (
                        f"Permit SDK got unexpected status code: {response.status} "
                        f"from the PDP at {self._shown_pdp_url}.\nResponse body: {error_body}\n"
                        f"The PDP is reachable, so this is a rejected request rather than a "
                        f"connectivity problem -- a 401/403 usually means the PDP was started "
                        f"with a different API key than the SDK is using.\n"
                        f"Read more about setting up the PDP at {SETUP_PDP_DOCS_LINK}"
                    )
                    raise PermitConnectionError(msg)

                content = await self._read_answer("permit.authorized_users()", response)
                sdk_logger.debug(
                    lambda: (
                        f"permit.authorized_users() response:"
                        f"\ninput: {pformat(request_body, indent=2)}"
                        f"\nresponse status: {response.status}"
                        f"\nresponse data: {pformat(content, indent=2)}"
                    )
                )
                result = _parsed(AuthorizedUsersResult, content)
                if result is None:
                    raise await self._unreadable_answer(
                        "permit.authorized_users()",
                        "the answer is not an authorized-users result",
                        response,
                    )
                return result
        except aiohttp.ClientError as err:
            sdk_logger.error(
                f"error in permit.authorized_users({action}, "
                f"{self._resource_repr(normalized_resource)}):\n{err}"
            )
            msg = (
                f"Permit SDK got error: {err}, and cannot connect to the PDP container.\n"
                f"Please check your configuration and make sure it's running at "
                f"{self._shown_pdp_url} and accepting requests.\n "
                f"Read more about setting up the PDP at {SETUP_PDP_DOCS_LINK}"
            )
            error = PermitConnectionError(msg, error=err, handled=handled)
            cause: BaseException | None = error.original_error
        except TimeoutError as timeout_error:
            error, cause = self._timed_out(
                "permit.authorized_users()",
                "/authorized_users",
                timeout_error,
                session=session,
                handled=handled,
            )
        # Raised after the `except` blocks, so the error caught there isn't its context
        # when it isn't attached. The error's traceback will hold this frame: drop what would
        # lead back to the error.
        try:
            raise error from cause
        finally:
            del error, cause

    async def bulk_check(
        self,
        checks: list[CheckQuery],
        context: Context | None = None,
    ) -> list[bool]:
        """Checks if a user is authorized to perform an action on a resource in a context.

        Args:
            checks: A list of CheckQuery objects representing the authorization queries to be
                performed.
                Each check may carry its own ``context``, which is merged over the method-level
                ``context`` for that check only.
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
        context = context or {}
        request_body = []
        for check in checks:
            normalized_user: UserInput = (
                UserInput(key=check["user"])
                if isinstance(check["user"], str)
                else UserInput(**check["user"])
            )
            normalized_resource: ResourceInput = self._normalize_resource(
                self._resource_from_string(check["resource"], "permit.bulk_check()")
                if isinstance(check["resource"], str)
                else ResourceInput(**check["resource"])
            )
            check_context: Context = check.get("context") or {}
            query_context = self._context_store.get_derived_context(
                deep_merge(context, check_context)
            )
            request_body.append(
                {
                    "user": normalized_user.model_dump(exclude_unset=True),
                    "action": check["action"],
                    "resource": normalized_resource.model_dump(exclude_unset=True),
                    "context": query_context,
                }
            )

        handled = sys.exc_info()[1]  # the application's, if any: left as it is
        session = await self._sessions.current()
        try:
            async with await self._send_query(
                session, "/allowed/bulk", json.dumps(request_body)
            ) as response:
                if response.status != HTTPStatus.OK:
                    error_body = await read_error_body(response)
                    msg = "error in permit.check({}):\n{}\n{}".format(
                        (
                            [
                                [
                                    check.get("user"),
                                    check.get("action"),
                                    check.get("resource"),
                                ]
                                for check in request_body
                            ]
                        ),
                        f"status code: {response.status}",
                        error_body,
                    )
                    sdk_logger.error(msg)
                    raise PermitConnectionError(msg)
                content = await self._read_answer("permit.bulk_check()", response)
                sdk_logger.debug(
                    lambda: (
                        f"permit.check() response:\n"
                        f"input: {pformat(request_body, indent=2)}\n"
                        f"response status: {response.status}\n"
                        f"response data: {pformat(content, indent=2)}"
                    )
                )
                decisions = await self._read_bulk_decisions(content, len(request_body), response)
        except aiohttp.ClientError as err:
            msg = "error in permit.check({}):\n{}".format(
                (
                    [
                        [
                            check.get("user"),
                            check.get("action"),
                            check.get("resource"),
                        ]
                        for check in request_body
                    ]
                ),
                err,
            )
            sdk_logger.error(msg)
            error = PermitConnectionError(msg, error=err, handled=handled)
            cause: BaseException | None = error.original_error
        except TimeoutError as timeout_error:
            error, cause = self._timed_out(
                "permit.bulk_check()",
                "/allowed/bulk",
                timeout_error,
                session=session,
                handled=handled,
            )
        else:
            return decisions
        # Raised after the `except` blocks, so the error caught there isn't its context
        # when it isn't attached. The error's traceback will hold this frame: drop what would
        # lead back to the error.
        try:
            raise error from cause
        finally:
            del error, cause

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
        normalized_user, normalized_resource, body = self._decision_query(
            user, action, resource, context, method="permit.check()"
        )
        handled = sys.exc_info()[1]  # the application's, if any: left as it is
        session = await self._sessions.current()
        try:
            async with await self._send_query(session, "/allowed", json.dumps(body)) as response:
                if response.status != HTTPStatus.OK:
                    if response.status == HTTPStatus.NOT_IMPLEMENTED:
                        msg = (
                            f"Permit SDK got an error: {response.status}, "
                            f"and cannot connect to the PDP container."
                            f"\nPlease ensure you are not using ABAC/ReBAC policies,\n"
                            f"as the cloud PDP is not compatible with these kinds "
                            f"of policies.\n"
                            f"Also, please check your configuration and make sure it's running "
                            f"at {self._shown_pdp_url} and accepting requests.\n"
                            f"Read more about setting up the PDP at {SETUP_PDP_DOCS_LINK}"
                        )
                        raise PermitConnectionError(msg)

                    error_body = await read_error_body(response)
                    sdk_logger.error(
                        "error in permit.check({}, {}, {}):\n{}\n{}".format(
                            normalized_user,
                            action,
                            self._resource_repr(normalized_resource),
                            f"status code: {response.status}",
                            error_body,
                        )
                    )
                    msg = (
                        f"Permit SDK got unexpected status code: {response.status} "
                        f"from the PDP at {self._shown_pdp_url}.\nResponse body: {error_body}\n"
                        f"The PDP is reachable, so this is a rejected request rather than a "
                        f"connectivity problem -- a 401/403 usually means the PDP was started "
                        f"with a different API key than the SDK is using.\n"
                        f"Read more about setting up the PDP at {SETUP_PDP_DOCS_LINK}"
                    )
                    raise PermitConnectionError(msg)

                content = await self._read_answer("permit.check()", response)
                sdk_logger.debug(
                    lambda: (
                        f"permit.check() response:\n"
                        f"body: {pformat(body, indent=2)}\n"
                        f"response status: {response.status}\n"
                        f"response data: {pformat(content, indent=2)}"
                    )
                )
                decision = _read_decision(content)
                if decision is None:
                    raise await self._unreadable_answer(
                        "permit.check()", f"the answer is not {_DECISION}", response
                    )
                return decision
        except aiohttp.ClientError as err:
            sdk_logger.error(
                f"error in permit.check({normalized_user}, {action}, "
                f"{self._resource_repr(normalized_resource)}):"
                f"\n{err}"
            )
            msg = (
                f"Permit SDK got error: {err}, \n"
                f"and cannot connect to the PDP container, please check your configuration "
                f"and make sure it's "
                f"running at {self._shown_pdp_url} and accepting requests. \n"
                f"Read more about setting up the PDP at {SETUP_PDP_DOCS_LINK}"
            )
            error = PermitConnectionError(msg, error=err, handled=handled)
            cause: BaseException | None = error.original_error
        except TimeoutError as timeout_error:
            error, cause = self._timed_out(
                "permit.check()", "/allowed", timeout_error, session=session, handled=handled
            )
        # Raised after the `except` blocks, so the error caught there isn't its context
        # when it isn't attached. The error's traceback will hold this frame: drop what would
        # lead back to the error.
        try:
            raise error from cause
        finally:
            del error, cause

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
        """
        normalized_user: UserInput = (
            UserInput(key=user) if isinstance(user, str) else UserInput(**user)
        )
        body = {
            "user": normalized_user.model_dump(exclude_unset=True),
            "http_method": http_method,
            "url": url,
            "tenant": tenant,
            "context": self._context_store.get_derived_context(context or {}),
        }
        handled = sys.exc_info()[1]  # the application's, if any: left as it is
        session = await self._sessions.current()
        try:
            async with await self._send_query(
                session, "/allowed_url", json.dumps(body)
            ) as response:
                if response.status == HTTPStatus.NOT_FOUND:
                    msg = container_pdp_only_message(
                        "permit.check_url()", "/allowed_url", self._shown_pdp_url
                    )
                    raise PermitConnectionError(msg)
                if response.status != HTTPStatus.OK:
                    error_body = await read_error_body(response)
                    msg = (
                        f"permit.check_url() got status code {response.status} from the PDP "
                        f"at {self._shown_pdp_url}.\n"
                        f"Response body: {error_body}\n"
                        f"Read more about setting up the PDP at {SETUP_PDP_DOCS_LINK}"
                    )
                    sdk_logger.error(msg)
                    raise PermitConnectionError(msg)

                content = await self._read_answer("permit.check_url()", response)
                sdk_logger.debug(
                    lambda: (
                        f"permit.check_url() response:\n"
                        f"body: {pformat(body, indent=2)}\n"
                        f"response data: {pformat(content, indent=2)}"
                    )
                )
                decision = _read_decision(content)
                if decision is None:
                    raise await self._unreadable_answer(
                        "permit.check_url()", f"the answer is not {_DECISION}", response
                    )
                return decision
        except aiohttp.ClientError as err:
            sdk_logger.error(f"Error in permit.check_url(): {err}")
            msg = (
                f"Permit SDK got error: {err}, \n"
                f"and cannot connect to the PDP container, please check your configuration "
                f"and make sure it's running at {self._shown_pdp_url} and accepting requests. \n"
                f"Read more about setting up the PDP at {SETUP_PDP_DOCS_LINK}"
            )
            error = PermitConnectionError(msg, error=err, handled=handled)
            cause: BaseException | None = error.original_error
        except TimeoutError as timeout_error:
            error, cause = self._timed_out(
                "permit.check_url()",
                "/allowed_url",
                timeout_error,
                session=session,
                handled=handled,
            )
        # Raised after the `except` blocks, so the error caught there isn't its context
        # when it isn't attached. The error's traceback will hold this frame: drop what would
        # lead back to the error.
        try:
            raise error from cause
        finally:
            del error, cause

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
        resource without one, changes nothing. Its cost grows with the number of tenants in
        the environment: on a large environment, or under many concurrent calls, the PDP's
        policy engine may time out, and the PDP answers an error status.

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
        body = self._decision_query(
            user, action, resource, context, method="permit.check_all_tenants()"
        ).body
        handled = sys.exc_info()[1]  # the application's, if any: left as it is
        session = await self._sessions.current()
        try:
            async with await self._send_query(
                session, "/allowed/all-tenants", json.dumps(body)
            ) as response:
                if response.status == HTTPStatus.NOT_FOUND:
                    msg = container_pdp_only_message(
                        "permit.check_all_tenants()",
                        "/allowed/all-tenants",
                        self._shown_pdp_url,
                        USE_A_CONTAINER_PDP_FOR_ALL_TENANTS,
                    )
                    raise PermitConnectionError(msg)
                if response.status != HTTPStatus.OK:
                    error_body = await read_error_body(response)
                    msg = (
                        f"permit.check_all_tenants() got status code {response.status} from "
                        f"the PDP at {self._shown_pdp_url}.\n"
                        f"Response body: {error_body}\n"
                        f"Read more about setting up the PDP at {SETUP_PDP_DOCS_LINK}"
                    )
                    sdk_logger.error(msg)
                    raise PermitConnectionError(msg)

                content = await self._read_answer("permit.check_all_tenants()", response)
                sdk_logger.debug(
                    lambda: (
                        f"permit.check_all_tenants() response:\n"
                        f"body: {pformat(body, indent=2)}\n"
                        f"response data: {pformat(content, indent=2)}"
                    )
                )
                return await self._read_allowed_tenants(content, response)
        except aiohttp.ClientError as err:
            sdk_logger.error(f"Error in permit.check_all_tenants(): {err}")
            msg = (
                f"Permit SDK got error: {err}, \n"
                f"and cannot connect to the PDP container, please check your configuration "
                f"and make sure it's running at {self._shown_pdp_url} and accepting requests. \n"
                f"Read more about setting up the PDP at {SETUP_PDP_DOCS_LINK}"
            )
            error = PermitConnectionError(msg, error=err, handled=handled)
            cause: BaseException | None = error.original_error
        except TimeoutError as timeout_error:
            error, cause = self._timed_out(
                "permit.check_all_tenants()",
                "/allowed/all-tenants",
                timeout_error,
                session=session,
                handled=handled,
            )
        # Raised after the `except` blocks, so the error caught there isn't its context
        # when it isn't attached. The error's traceback will hold this frame: drop what would
        # lead back to the error.
        try:
            raise error from cause
        finally:
            del error, cause

    async def get_user_permissions(
        self,
        user: dict[str, Any] | str,
        tenants: list[str] | None = None,
        resources: list[str] | None = None,
        resource_types: list[str] | None = None,
        context: Context | None = None,
    ) -> dict[str, Any]:
        """Get all permissions of a user.

        Args:
            user: The user object or user key.
            tenants: Only return permissions in these tenants.
            resources: Only return permissions on these resources.
            resource_types: Only return permissions on these resource types.
            context: The query's context, which ABAC policies can read, merged over the
                context store's base context as ``check()`` merges it. When it is None (the
                default), the request carries no context, and the base context is not sent
                either; pass ``{}`` to send the base context alone.

        Returns:
            The user's permissions per tenant and resource.

        Raises:
            PermitConnectionError: If the PDP rejects the request, cannot be reached, or answers
                with a body that is not a JSON object of permissions.
            ValueError: If ``pdp`` holds an ``@``, as a URL with a user name or password
                does, or does not parse as a URL. The query is not sent.
        """
        input_data: dict[str, Any] = {
            "user": {"key": user} if isinstance(user, str) else user,
            "tenants": tenants,
            "resources": resources,
            "resource_types": resource_types,
        }
        if context is not None:
            input_data["context"] = self._context_store.get_derived_context(context)

        handled = sys.exc_info()[1]  # the application's, if any: left as it is
        session = await self._sessions.current()
        try:
            async with await self._send_query(
                session, "/user-permissions", json.dumps(input_data)
            ) as response:
                if response.status != HTTPStatus.OK:
                    msg = (
                        f"Permit.getUserPermissions() got an unexpected status code: "
                        f"{response.status}, "
                        f"please check your SDK init and make sure the PDP sidecar "
                        f"is configured correctly.\n"
                        f"Read more about setting up the PDP at {SETUP_PDP_DOCS_LINK}"
                    )
                    raise PermitConnectionError(msg)

                content = await self._read_answer("permit.get_user_permissions()", response)
                permissions = _user_permissions(content)
                if permissions is None:
                    raise await self._unreadable_answer(
                        "permit.get_user_permissions()",
                        "the answer is not a JSON object of permissions",
                        response,
                    )

                sdk_logger.debug(
                    lambda: (
                        f"permit.get_user_permissions() response:\n"
                        f"input: {pformat(input_data, indent=2)}\n"
                        f"response data: {pformat(permissions, indent=2)}"
                    )
                )
                return permissions

        except aiohttp.ClientError as err:
            sdk_logger.error(f"Error in permit.get_user_permissions(): {err}")
            msg = (
                f"Permit SDK got error: {err}, \n"
                f"and cannot connect to the PDP container, please check your configuration "
                f"and make sure it's "
                f"running at {self._shown_pdp_url} and accepting requests. \n"
                f"Read more about setting up the PDP at {SETUP_PDP_DOCS_LINK}"
            )
            error = PermitConnectionError(msg, error=err, handled=handled)
            cause: BaseException | None = error.original_error
        except TimeoutError as timeout_error:
            error, cause = self._timed_out(
                "permit.get_user_permissions()",
                "/user-permissions",
                timeout_error,
                session=session,
                handled=handled,
            )
        # Raised after the `except` blocks, so the error caught there isn't its context
        # when it isn't attached. The error's traceback will hold this frame: drop what would
        # lead back to the error.
        try:
            raise error from cause
        finally:
            del error, cause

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
            The user's tenants, each with its key and attributes. Empty when the user has no
                tenant-level role or the PDP does not know the user.

        Raises:
            PermitConnectionError: If the PDP answers an error status, answers with a body
                that is not a JSON list of tenants, or cannot be reached.
            ValueError: If ``pdp`` holds an ``@``, as a URL with a user name or password
                does, or does not parse as a URL. The query is not sent.
        """
        normalized_user: UserInput = (
            UserInput(key=user) if isinstance(user, str) else UserInput(**user)
        )
        body = {
            "user": normalized_user.model_dump(exclude_unset=True),
            "context": self._context_store.get_derived_context(context or {}),
        }

        handled = sys.exc_info()[1]  # the application's, if any: left as it is
        session = await self._sessions.current()
        try:
            async with await self._send_query(
                session, "/user-tenants", json.dumps(body)
            ) as response:
                if response.status != HTTPStatus.OK:
                    error_body = await read_error_body(response)
                    msg = (
                        f"permit.get_user_tenants() got an unexpected status code: "
                        f"{response.status} from the PDP at {self._shown_pdp_url}.\n"
                        f"Response body: {error_body}\n"
                        f"Read more about setting up the PDP at {SETUP_PDP_DOCS_LINK}"
                    )
                    raise PermitConnectionError(msg)

                content = await self._read_answer("permit.get_user_tenants()", response)
                sdk_logger.debug(
                    lambda: (
                        f"permit.get_user_tenants() response:\n"
                        f"input: {pformat(body, indent=2)}\n"
                        f"response data: {pformat(content, indent=2)}"
                    )
                )
                tenants = _parsed(list[TenantDetails], content)
                if tenants is None:
                    raise await self._unreadable_answer(
                        "permit.get_user_tenants()",
                        "the answer is not a JSON list of tenants",
                        response,
                    )
                return tenants

        except aiohttp.ClientError as err:
            sdk_logger.error(f"Error in permit.get_user_tenants(): {err}")
            msg = (
                f"Permit SDK got error: {err}, \n"
                f"and cannot connect to the PDP container, please check your configuration "
                f"and make sure it's "
                f"running at {self._shown_pdp_url} and accepting requests. \n"
                f"Read more about setting up the PDP at {SETUP_PDP_DOCS_LINK}"
            )
            error = PermitConnectionError(msg, error=err, handled=handled)
            cause: BaseException | None = error.original_error
        except TimeoutError as timeout_error:
            error, cause = self._timed_out(
                "permit.get_user_tenants()",
                "/user-tenants",
                timeout_error,
                session=session,
                handled=handled,
            )
        # Raised after the `except` blocks, so the error caught there isn't its context
        # when it isn't attached. The error's traceback will hold this frame: drop what would
        # lead back to the error.
        try:
            raise error from cause
        finally:
            del error, cause

    async def filter_objects(
        self, user: User, action: Action, context: Context, resources: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        """Filter the given resources down to the ones the user is allowed to act on.

        Args:
            user: The user object representing the user.
            action: The action to be performed on each resource.
            context: The context every check is evaluated against.
            resources: The resources to filter. Each resource may carry its own ``context``
                key, which is sent as the resource context of that check.

        Returns:
            The subset of ``resources`` the PDP answered ``"allow": true`` for, in input order.

        Raises:
            PermitConnectionError: If an error occurs while sending the request to the PDP, or
                the PDP's answer does not hold one boolean ``allow`` per resource. No resource
                is returned then.
            ValueError: If ``pdp`` holds an ``@``, as a URL with a user name or password
                does, or does not parse as a URL. The query is not sent.
        """
        requests: list[CheckQuery] = []
        for resource in resources:
            permit_resource: dict[str, Any] = {
                "type": resource.get("type"),
                "key": resource.get("key"),
                "context": resource.get("context", {}),
                "attributes": resource.get("attributes", {}),
                "tenant": resource.get("tenant"),
            }
            check_query: CheckQuery = {
                "user": user,
                "action": action,
                "resource": permit_resource,
                "context": context,
            }
            requests.append(check_query)

        decisions = await self.bulk_check(requests, context=context)
        filtered_resources: list[dict[str, Any]] = []
        for resource, decision in zip(resources, decisions, strict=True):
            if decision is True:
                filtered_resources.append(resource)
        return filtered_resources

    async def _read_bulk_decisions(
        self, answer: object, queries: int, response: aiohttp.ClientResponse
    ) -> list[bool]:
        """Read the decisions of an ``/allowed/bulk`` answer, one per query, in query order.

        Raises:
            PermitConnectionError: If the answer has no decision list, the list does not hold
                one item per query, or an item is not a JSON object whose ``allow`` is a
                boolean. No decision of the call is returned then.
        """
        items = _bulk_decisions(answer)
        if not isinstance(items, list):
            raise await self._unreadable_answer(
                "permit.bulk_check()",
                'the answer is not a JSON object with an "allow" list',
                response,
            )
        if len(items) != queries:
            if not items:
                raise await self._unreadable_answer(
                    "permit.bulk_check()",
                    f"the answer's decision list is empty, not of length {queries} (one "
                    f"decision per query)",
                    response,
                    hint=_CHECK_THE_PDP_LOGS,
                )
            raise await self._unreadable_answer(
                "permit.bulk_check()",
                f"the answer's decision list has length {len(items)}, not {queries} (one "
                f"decision per query)",
                response,
            )
        decisions: list[bool] = []
        for position, item in enumerate(items, start=1):
            decision = _read_decision(item)
            if decision is None:
                raise await self._unreadable_answer(
                    "permit.bulk_check()",
                    f"decision {position} of {queries} is not {_DECISION}",
                    response,
                )
            decisions.append(decision)
        return decisions

    async def _read_allowed_tenants(
        self, answer: object, response: aiohttp.ClientResponse
    ) -> list[TenantDetails]:
        """Read the tenants of an ``/allowed/all-tenants`` answer, in the order it lists them.

        The PDP answers ``{"allowed_tenants": [...]}``, each entry a decision, as ``check()``
        reads one, and the tenant it was made in. An entry whose ``allow`` is false is left
        out, since the user is not authorized in its tenant.

        Raises:
            PermitConnectionError: If the answer has no ``allowed_tenants`` list, or an entry
                is not a JSON object with a boolean ``allow`` and a tenant with a key and, if
                any, object attributes. No tenant of the call is returned then.
        """
        entries = answer.get("allowed_tenants") if isinstance(answer, dict) else None
        if not isinstance(entries, list):
            raise await self._unreadable_answer(
                "permit.check_all_tenants()",
                'the answer is not a JSON object with an "allowed_tenants" list',
                response,
            )
        tenants: list[TenantDetails] = []
        for position, entry in enumerate(entries, start=1):
            read = _tenant_decision(entry)
            if read is None:
                raise await self._unreadable_answer(
                    "permit.check_all_tenants()",
                    f'the answer\'s "allowed_tenants" entry {position} of {len(entries)} is '
                    f"not {_TENANT_DECISION}",
                    response,
                )
            allowed, tenant = read
            if allowed:
                tenants.append(tenant)
        return tenants

    def _decision_query(
        self,
        user: User,
        action: Action,
        resource: Resource,
        context: Context | None,
        *,
        method: str,
    ) -> _DecisionQuery:
        """The query of the ``check()`` decision on ``user``, ``action`` and ``resource``.

        The user and the resource are normalized as ``check()`` sends them, and ``context`` is
        merged over the context store's base context. ``method``, the public method called,
        is named in the error for an invalid resource string.
        """
        normalized_user = UserInput(key=user) if isinstance(user, str) else UserInput(**user)
        normalized_resource = self._normalize_resource(
            self._resource_from_string(resource, method)
            if isinstance(resource, str)
            else ResourceInput(**resource)
        )
        body = {
            "user": normalized_user.model_dump(exclude_unset=True),
            "action": action,
            "resource": normalized_resource.model_dump(exclude_unset=True),
            "context": self._context_store.get_derived_context(context or {}),
        }
        return _DecisionQuery(normalized_user, normalized_resource, body)

    def _normalize_resource(self, resource: ResourceInput) -> ResourceInput:
        normalized_resource: ResourceInput = resource.model_copy()
        if normalized_resource.context is None:
            normalized_resource.context = {}

        # if tenant is empty, we might auto-set the default tenant according to config
        if (
            normalized_resource.tenant is None
            and self._config.multi_tenancy.use_default_tenant_if_empty
        ):
            normalized_resource.tenant = self._config.multi_tenancy.default_tenant

        # copy tenant from resource.tenant to resource.context.tenant (until we change RBAC policy)
        if (
            normalized_resource.context.get("tenant", None) is None
            and normalized_resource.tenant is not None
        ):
            normalized_resource.context["tenant"] = normalized_resource.tenant
        return normalized_resource

    @staticmethod
    def _resource_repr(resource: ResourceInput) -> str:
        resource_repr: str = resource.type
        if resource.key is not None:
            resource_repr += ":" + resource.key
        if resource.tenant:
            resource_repr += f", tenant: {resource.tenant}"
        return resource_repr

    @staticmethod
    def _resource_from_string(resource: str, method: str) -> ResourceInput:
        """The resource a ``"type"`` or ``"type:key"`` string names.

        Raises:
            ValueError: If ``resource`` has more parts than that. The error names ``method``,
                the public method it was given to.
        """
        parts = resource.split(RESOURCE_DELIMITER)
        if len(parts) > _MAX_RESOURCE_STRING_PARTS:
            msg = f"{method} got invalid resource string: {resource}"
            raise ValueError(msg)
        return ResourceInput(type=parts[0], key=(parts[1] if len(parts) > 1 else None))


# Type checkers read this class from a generated stub: the SyncClass metaclass
# makes its methods blocking at runtime, which they cannot see.
if TYPE_CHECKING:
    from permit._sync_types import SyncEnforcer as SyncEnforcer
else:

    class SyncEnforcer(Enforcer, metaclass=SyncClass):
        """Blocking variant of `Enforcer`."""
