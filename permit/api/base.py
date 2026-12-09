import sys
from typing import TYPE_CHECKING, Any, TypeVar, cast, overload
from urllib.parse import quote
from uuid import UUID

import aiohttp
from aiohttp import ClientResponse, ClientTimeout
from multidict import CIMultiDict
from yarl import URL

from permit.api.encoders import jsonable_encoder
from permit.utils.cloud_pdp import (
    USE_A_CONTAINER_PDP_FOR_FACTS,
    container_pdp_only_message,
    is_cloud_pdp_route_not_found,
)
from permit.utils.http_sessions import LoopSessions
from permit.utils.pydantic_version import PYDANTIC_VERSION
from permit.utils.sdk_logger import refuse_url_credentials, sdk_logger, without_userinfo

if TYPE_CHECKING:
    # The v1 API is what runs under either pydantic major, so type-check against it.
    from pydantic.v1 import BaseModel, Extra, Field, parse_obj_as
elif PYDANTIC_VERSION < (2, 0):
    from pydantic import BaseModel, Extra, Field, parse_obj_as
else:
    from pydantic.v1 import BaseModel, Extra, Field, parse_obj_as

from permit.api.context import API_ACCESS_LEVELS, ApiContextLevel, ApiKeyAccessLevel
from permit.api.models import APIKeyScopeRead
from permit.config import PermitConfig
from permit.exceptions import (
    _UNDECODABLE_JSON,
    PermitApiError,
    PermitContextError,
    _request_timed_out,
    _scrubbed_text,
    _shown_answer,
    _timed_out_after,
    handle_api_error,
    handle_client_error,
)

# Whatever `parse_obj_as` can build: a model, or e.g. `list[Model]` for list endpoints.
TModel = TypeVar("TModel")
# Unused by the SDK. Kept because it is importable from this module in 3.0.0.
TData = TypeVar("TData", bound=BaseModel)


def pagination_params(page: int, per_page: int) -> dict[str, str | int]:
    """Build the query parameters of a paginated list request.

    Args:
        page: The page number, starting at 1.
        per_page: How many items to fetch per page.

    Returns:
        The `page` and `per_page` query parameters.
    """
    return {"page": page, "per_page": per_page}


# Values that no percent-encoding keeps as one path segment of their own. URL parsers drop
# or resolve an empty, "." or ".." segment. The API decodes "%2F" back to "/" before it
# routes a request. With proxy_facts_via_pdp on, the PDP's facts proxy decodes the path
# once more and forwards what it decoded:
# - an encoded "?", "#" or "%" turns back into a character that cuts or splits the path;
# - a tab, LF or CR is dropped, so ".\t." becomes ".." and reaches another facts route, and
#   "alice\n" reaches the user "alice";
# - another control character fails the forwarded request or is dropped as well;
# - a backslash is forwarded raw, which a server may read as "/".
# No Permit key or id has any of these characters.
_UNSENDABLE_SEGMENTS = frozenset({"", ".", ".."})
_UNSENDABLE_CHARACTERS = frozenset("/?#%\\" + "".join(map(chr, range(0x20))) + "\x7f")
# What RFC 3986 allows in a path segment besides letters, digits and "-._~", which
# quote() never encodes. Left as they are, keys such as "document:doc-1" and
# "user@example.com" go on the wire byte for byte as the caller passed them.
_SEGMENT_SAFE = "!$&'()*+,;=:@"


def path_segment(value: str | UUID, *, name: str) -> str:
    """Percent-encode ``value``, a key or id, as one segment of a request's URL path.

    Every character RFC 3986 does not allow in a path segment is percent-encoded, such as
    a space, a ``|`` or an ``é``. The characters it allows are kept, so a valid key, an
    email or a ``"<type>:<key>"`` instance id is sent as it is.

    Args:
        value: The key or id, as the caller passed it. A UUID is sent in its standard form.
        name: The name of the argument ``value`` came from, for the error message.

    Returns:
        The path segment, to put between two ``/`` of the request's path.

    Raises:
        ValueError: If ``value`` is not a string or a UUID, is empty, ``"."`` or ``".."``,
            or has a ``/``, ``?``, ``#``, ``%``, backslash or control character (U+0000 to
            U+001F, or U+007F), or a lone surrogate (U+D800 to U+DFFF), which UTF-8 cannot
            encode.
    """
    if isinstance(value, UUID):
        return str(value)
    if not isinstance(value, str):
        # Reachable despite the annotation: users.sync() passes the "key" of a dict as is.
        # A ValueError, as for every other value that cannot be sent: one error to catch.
        kind = type(value).__name__  # type: ignore[unreachable]
        msg = f"{name} must be a key or id string, got {kind} {value!r}."
        raise ValueError(msg)  # noqa: TRY004
    if value in _UNSENDABLE_SEGMENTS or not _UNSENDABLE_CHARACTERS.isdisjoint(value):
        msg = (
            f"{name} must not be empty, '.' or '..', nor have a '/', '?', '#', '%', backslash "
            f"or control character, got {value!r}: it cannot be sent as one segment of the "
            f"request's URL path. Pass the key or id as the API returns it, not "
            f"percent-encoded."
        )
        raise ValueError(msg)
    try:
        return quote(value, safe=_SEGMENT_SAFE)
    except UnicodeEncodeError as error:
        # A ValueError already, but one that names neither the argument nor the value.
        msg = (
            f"{name} must not have a lone surrogate, got {value!r}: UTF-8 cannot encode "
            f"{value[error.start : error.end]!r}, so it cannot be sent in the request's URL path."
        )
        raise ValueError(msg) from error


class ClientConfig(BaseModel):
    """Connection settings of a `SimpleHttpClient`."""

    class Config:
        extra = Extra.allow

    base_url: str = Field(
        ...,
        description="base url that will prefix the url fragment sent via the client",
    )
    # Bare `dict` on purpose: pydantic v1 passes it through as is, while a parameterized
    # dict would be validated as a mapping and copied.
    headers: dict = Field(  # type: ignore[type-arg]
        ..., description="http headers sent to the API server"
    )


# What a SimpleHttpClient's client_config may set. The other options of an aiohttp session
# cannot be set per client, since the client sends its requests through shared sessions.
_CLIENT_CONFIG_KEYS = frozenset({"base_url", "headers", "timeout"})


def _session_base_url(base_url: str | URL) -> URL:
    """``base_url`` as ``aiohttp.ClientSession(base_url=...)`` reads it, raising what it raises.

    Raises:
        ValueError: If ``base_url`` has no scheme or host, or its path does not end with "/".
    """
    if isinstance(base_url, URL):
        url = base_url
    else:
        url = URL(base_url)
        url.origin()  # raises ValueError for a URL without a scheme and a host
    if not url.path.endswith("/"):
        msg = "base_url must have a trailing '/'"
        raise ValueError(msg)
    return url


class SimpleHttpClient:
    """Sends requests to one endpoint and parses their JSON responses.

    The requests go through ``sessions``, which keep their connections open for the next
    request. Everything else a request carries comes from this client and the call itself,
    so the sessions can serve every client of an SDK client.

    Args:
        client_config: Optional request settings: ``base_url``, the server a relative request
            URL is resolved against, as ``aiohttp.ClientSession(base_url=...)`` resolves it;
            ``headers``, sent with every request; and ``timeout``, an
            ``aiohttp.ClientTimeout``.
        base_url: The endpoint's path, put before the URL of every request.
        timeout: The total timeout of each request in seconds, in place of
            ``client_config["timeout"]``. Without either, aiohttp's default applies. A request
            that takes longer raises a ``PermitConnectionError`` that names the request and
            the timeout, chained from aiohttp's ``asyncio.TimeoutError``.
        sessions: The sessions to send the requests through. Without them, the client has
            sessions of its own, which use aiohttp's default TLS settings: Python's default
            certificate store.
        container_pdp_advice: For a client of a PDP route that only the container PDP
            serves: what to do instead, said by the error it raises when the cloud PDP
            answers 404 for the route (see ``is_cloud_pdp_route_not_found``). The error is a
            ``PermitApiError`` that names the route and says it needs the container PDP.
            None, the default, for a route that every PDP, or the API, serves.
        url_setting: The SDK setting ``client_config["base_url"]`` comes from, ``api_url``
            or ``pdp``. While that URL may hold a user name or password, each request raises
            the ``ValueError`` of ``refuse_url_credentials``, which names the setting, and
            sends nothing. None, the default, for a client whose ``base_url`` is its own:
            aiohttp sends the credentials such a URL holds as basic auth.

    Raises:
        TypeError: If ``client_config`` has a key other than those above.
    """

    def __init__(
        self,
        client_config: dict[str, Any],
        base_url: str = "",
        timeout: int | None = None,
        *,
        sessions: LoopSessions | None = None,
        container_pdp_advice: str | None = None,
        url_setting: str | None = None,
    ) -> None:
        unsupported = sorted(set(client_config) - _CLIENT_CONFIG_KEYS)
        if unsupported:
            msg = (
                f"SimpleHttpClient does not take the client_config keys {unsupported}: "
                f"it sets only {sorted(_CLIENT_CONFIG_KEYS)} on its requests."
            )
            raise TypeError(msg)
        self._server_url: str | URL | None = client_config.get("base_url")
        self._headers: dict[str, str] | None = client_config.get("headers")
        self._timeout: ClientTimeout | None = (
            ClientTimeout(total=timeout) if timeout is not None else client_config.get("timeout")
        )
        self._base_url = base_url
        self._sessions = sessions if sessions is not None else LoopSessions(ssl_context=None)
        self._container_pdp_advice = container_pdp_advice
        self._url_setting = url_setting

    def _use_sessions(self, sessions: LoopSessions) -> None:
        """Send the requests through ``sessions`` from now on."""
        self._sessions = sessions

    async def _raise_for_status(self, response: ClientResponse) -> None:
        """Raise the SDK's error for an error ``response``, as ``handle_api_error`` does.

        For a client of a route only the container PDP serves, the cloud PDP's 404 for the
        route is raised as a ``PermitApiError`` whose message names the route and says it
        needs the container PDP. The error's ``details`` hold the response's text, as for any
        body that is not JSON, with every registered API key replaced as ``handle_api_error``
        replaces it, and that message.
        """
        if self._container_pdp_advice is not None and await is_cloud_pdp_route_not_found(
            response, str(self._server_url)
        ):
            message = container_pdp_only_message(
                "The SDK",
                f"{response.method} {response.url.path}",
                str(self._server_url),
                self._container_pdp_advice,
            )
            text = await _scrubbed_text(response)
            raise PermitApiError(response, {"details": text, "message": message}, message=message)
        await handle_api_error(response)

    async def _read_answer(self, method: str, target: URL, response: ClientResponse) -> object:
        """The decoded JSON body of ``response``, a 2xx answer to ``method`` ``target``.

        Raises:
            PermitApiError: If the body is labelled JSON but is not JSON the SDK can decode,
                with the answer's status. Its message, which the SDK logs at ERROR, and its
                ``details`` show the body as text, every registered API key replaced, cut to
                1,000 characters.
            aiohttp.ContentTypeError: If the body is not labelled JSON, which
                ``handle_client_error`` raises as a ``PermitConnectionError``.
        """
        # Read first, so that an error reading the body is raised as it was.
        await response.read()
        try:
            return await response.json()
        except _UNDECODABLE_JSON:
            pass
        # Raised after the `except` block: the decode error keeps the raw body, so it must be
        # neither this error's cause nor its context.
        body = _shown_answer(await _scrubbed_text(response))
        message = sdk_logger.scrub(
            f"{method} {without_userinfo(str(target))} got status {response.status}, but its "
            f"body, labelled {response.content_type}, is not JSON the SDK can decode.\n"
            f"Response body: {body}\n"
            f"Check that the SDK's api_url, or its pdp for the PDP's routes, points at the "
            f"Permit API or a Permit PDP, and that nothing in between, such as a proxy, "
            f"rewrites its answers."
        )
        sdk_logger.error(message)
        raise PermitApiError(response, {"details": body}, message=message)

    def _request_url(self, url: str) -> URL:
        """``url`` resolved against the client's ``base_url``, as an aiohttp session does it.

        Raises:
            ValueError: If the client's ``base_url`` is not one an aiohttp session takes.
        """
        target = URL(url)
        if self._server_url is None:
            return target
        server_url = _session_base_url(self._server_url)
        return target if target.absolute else server_url.join(target)

    def _request_options(self, options: dict[str, Any]) -> dict[str, Any]:
        """The client's headers and timeout, with a request's own aiohttp ``options`` over them.

        The request's options win, as they did over the options of a session of the
        client's own: a header in ``options["headers"]`` replaces the client's header of
        that name.
        """
        headers = CIMultiDict(self._headers or {})
        headers.update(options.get("headers") or {})
        defaults = {} if self._timeout is None else {"timeout": self._timeout}
        return {**defaults, **options, "headers": headers}

    def _log_request(self, url: str, method: str) -> None:
        sdk_logger.debug(f"Sending HTTP request: {method} {url}")

    def _log_response(self, url: str, method: str, status: int) -> None:
        sdk_logger.debug(f"Received HTTP response: {method} {url}, status: {status}")

    def _prepare_json(
        self, json: BaseModel | dict[str, Any] | list[Any] | None = None
    ) -> dict[str, Any] | list[Any] | None:
        """Normalize a request body into JSON-serializable primitives.

        Models, dicts and lists all go through the same encoder so that nested
        ``datetime``/``UUID``/``Enum``/``Decimal`` values are encoded wherever they appear.

        Only ``exclude_unset`` is applied: a model field that was never set is omitted,
        while a field explicitly set to ``None`` is transmitted as JSON ``null`` so the
        API can distinguish "leave this alone" from "clear this value".

        Args:
            json: The request body, as a pydantic model, a dict, a list or ``None``.

        Returns:
            The encoded body, or ``None`` when no body was given.
        """
        if json is None:
            return None

        return cast("dict[str, Any] | list[Any]", jsonable_encoder(json, exclude_unset=True))

    async def _send(
        self,
        method: str,
        url: str,
        options: dict[str, Any],
        *,
        json: BaseModel | dict[str, Any] | list[Any] | None = None,
        read_answer: bool = True,
    ) -> object:
        """Send a request to ``url``, after the client's endpoint path, and read its answer.

        Args:
            method: The HTTP method.
            url: The URL fragment, put after the client's endpoint path.
            options: The request's own aiohttp options, over the client's (see
                ``_request_options``).
            json: The request body.
            read_answer: Whether to read the answer's JSON body. When False, the body is
                left unread.

        Returns:
            The answer's decoded JSON body, or None when ``read_answer`` is False.

        Raises:
            ValueError: If the client has a ``url_setting`` and its ``base_url`` may hold a
                user name or password (see ``refuse_url_credentials``). Nothing is sent.
            PermitConnectionError: If the request takes longer than its total timeout.
            PermitApiError: If the answer has an error status, or its body is labelled JSON
                but is not JSON the SDK can decode (see ``_read_answer``).
            aiohttp.ClientError: If the request fails otherwise, which ``handle_client_error``
                raises as a ``PermitConnectionError``.
        """
        if self._url_setting is not None and self._server_url is not None:
            refuse_url_credentials(self._url_setting, str(self._server_url))
        handled = sys.exc_info()[1]  # the application's, if any: left as it is
        url = f"{self._base_url}{url}"
        target = self._request_url(url)
        client = await self._sessions.current()
        request_options = self._request_options(options)
        if json is not None:
            request_options["json"] = self._prepare_json(json)
        self._log_request(url, method)
        try:
            async with client.request(method, target, **request_options) as response:
                await self._raise_for_status(response)
                self._log_response(url, method, response.status)
                return await self._read_answer(method, target, response) if read_answer else None
        except aiohttp.ClientError:
            # Before the timeout below: aiohttp's own timeout errors, such as a
            # ConnectionTimeoutError, are asyncio.TimeoutErrors too.
            raise
        except TimeoutError as err:
            timed_out = _timed_out_after(request_options.get("timeout"), client.timeout)
            message = (
                f"The request {method} {without_userinfo(str(target))} {timed_out} before its "
                f"answer was complete.\n"
                f"Check that the server is reachable and answering. To give it longer, raise "
                f"the timeout in PermitConfig: api_timeout for the Permit API and the facts "
                f"requests sent through the PDP, pdp_timeout for permit.pdp_api."
            )
            error, cause = _request_timed_out(message, err, handled=handled)
        # Raised after the `except` block, so the timeout isn't its context when it isn't
        # attached.
        raise error from cause

    @handle_client_error
    async def get(self, url: str, model: type[TModel], **kwargs: Any) -> TModel:
        """Send a GET request and parse the JSON response into `model`."""
        return parse_obj_as(model, await self._send("GET", url, kwargs))

    @handle_client_error
    async def post(
        self,
        url: str,
        model: type[TModel],
        json: BaseModel | dict[str, Any] | list[Any] | None = None,
        **kwargs: Any,
    ) -> TModel:
        """Send a POST request with a JSON body and parse the JSON response into `model`."""
        return parse_obj_as(model, await self._send("POST", url, kwargs, json=json))

    @handle_client_error
    async def put(
        self,
        url: str,
        model: type[TModel],
        json: BaseModel | dict[str, Any] | list[Any] | None = None,
        **kwargs: Any,
    ) -> TModel:
        """Send a PUT request with a JSON body and parse the JSON response into `model`."""
        return parse_obj_as(model, await self._send("PUT", url, kwargs, json=json))

    @handle_client_error
    async def patch(
        self,
        url: str,
        model: type[TModel],
        json: BaseModel | dict[str, Any] | list[Any] | None = None,
        **kwargs: Any,
    ) -> TModel:
        """Send a PATCH request with a JSON body and parse the JSON response into `model`."""
        return parse_obj_as(model, await self._send("PATCH", url, kwargs, json=json))

    @overload
    async def delete(
        self,
        url: str,
        model: None = None,
        json: BaseModel | dict[str, Any] | list[Any] | None = None,
        **kwargs: Any,
    ) -> None: ...

    @overload
    async def delete(
        self,
        url: str,
        model: type[TModel],
        json: BaseModel | dict[str, Any] | list[Any] | None = None,
        **kwargs: Any,
    ) -> TModel: ...

    @handle_client_error
    async def delete(
        self,
        url: str,
        model: type[TModel] | None = None,
        json: BaseModel | dict[str, Any] | list[Any] | None = None,
        **kwargs: Any,
    ) -> TModel | None:
        """Send a DELETE request; parse the JSON response into `model` if one is given."""
        data = await self._send("DELETE", url, kwargs, json=json, read_answer=model is not None)
        return None if model is None else parse_obj_as(model, data)


class BasePermitApi:
    """The base class for Permit APIs."""

    def __init__(self, config: PermitConfig) -> None:
        """Initialize a BasePermitApi.

        Args:
            config: The Permit SDK configuration.
        """
        self.config = config
        self._sessions = LoopSessions(ssl_context=config.ssl_context)
        self.__api_keys = self._build_http_client("/v2/api-key")

    def _use_sessions(self, sessions: LoopSessions) -> None:
        """Send the requests of this API and of the APIs and clients it holds through ``sessions``.

        A Permit client calls it so that all of its APIs share one session per event loop.
        """
        self._sessions = sessions
        for value in vars(self).values():
            if isinstance(value, (BasePermitApi, SimpleHttpClient)):
                value._use_sessions(sessions)  # noqa: SLF001 - SDK-internal

    def _build_http_client(
        self, endpoint_url: str = "", *, use_pdp: bool = False
    ) -> SimpleHttpClient:
        optional_headers = {}
        if self.config.proxy_facts_via_pdp:
            if self.config.facts_sync_timeout is not None:
                optional_headers["X-Wait-Timeout"] = str(self.config.facts_sync_timeout)
            if self.config.facts_sync_timeout_policy:
                optional_headers["X-Timeout-Policy"] = str(self.config.facts_sync_timeout_policy)

        client_config = ClientConfig(
            base_url=self.config.pdp if use_pdp else self.config.api_url,
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.config.token}",
                **optional_headers,
            },
        )
        return SimpleHttpClient(
            client_config.dict(),
            base_url=endpoint_url,
            timeout=self.config.api_timeout,
            sessions=self._sessions,
            container_pdp_advice=USE_A_CONTAINER_PDP_FOR_FACTS if use_pdp else None,
            url_setting="pdp" if use_pdp else "api_url",
        )

    async def _set_context_from_api_key(self) -> None:
        """Set the API context and permitted access level based on the API key scope."""
        sdk_logger.debug("Fetching api key scope")
        scope = await self.__api_keys.get("/scope", model=APIKeyScopeRead)

        if scope.organization_id is not None:
            # saves the permitted access level by that api key
            self.config.api_context._save_api_key_accessible_scope(  # noqa: SLF001 - SDK-internal
                org=str(scope.organization_id),
                project=(str(scope.project_id) if scope.project_id is not None else None),
                environment=(
                    str(scope.environment_id) if scope.environment_id is not None else None
                ),
            )

            if scope.project_id is not None:
                if scope.environment_id is not None:
                    # Set environment level context
                    self.config.api_context.set_environment_level_context(
                        str(scope.organization_id),
                        str(scope.project_id),
                        str(scope.environment_id),
                    )
                    return

                # Set project level context
                self.config.api_context.set_project_level_context(
                    str(scope.organization_id), str(scope.project_id)
                )
                return

            # Set org level context
            self.config.api_context.set_organization_level_context(str(scope.organization_id))
            return

        # Defensive: the schema makes organization_id required, so mypy knows this
        # is unreachable for a well-formed response.
        msg = "Could not set API context level"  # type: ignore[unreachable]
        raise PermitContextError(msg)

    async def _ensure_access_level(self, required_access_level: ApiKeyAccessLevel) -> None:
        """Ensure that the API Key has the access level the API endpoint requires.

        Note that this check is not full proof, and the API may still throw 401.

        Args:
            required_access_level: The required API Key Access level for the endpoint.

        Raises:
            PermitContextError: If the currently set API key access level does not match the
                required access level.
        """
        # should only happen once in the lifetime of the sdk
        if (
            self.config.api_context.level == ApiContextLevel.WAIT_FOR_INIT
            or self.config.api_context.permitted_access_level == ApiKeyAccessLevel.WAIT_FOR_INIT
        ):
            await self._set_context_from_api_key()

        permitted_access_level = self.config.api_context.permitted_access_level
        if required_access_level != permitted_access_level and API_ACCESS_LEVELS.index(
            required_access_level
        ) < API_ACCESS_LEVELS.index(permitted_access_level):
            msg = (
                f"You're trying to use an SDK method that requires an API Key "
                f"with access level: {required_access_level}, however the SDK is running "
                f"with an API key with level {permitted_access_level}."
            )
            raise PermitContextError(msg)

    async def _ensure_context(self, required_context: ApiContextLevel) -> None:
        """Ensure that the API context matches the required endpoint context.

        Args:
            required_context: The required API context level for the endpoint.

        Raises:
            PermitContextError: If the currently set API context level does not match the required
                context level.
        """
        # should only happen once in the lifetime of the sdk
        if (
            self.config.api_context.level == ApiContextLevel.WAIT_FOR_INIT
            or self.config.api_context.permitted_access_level == ApiKeyAccessLevel.WAIT_FOR_INIT
        ):
            await self._set_context_from_api_key()

        if self.config.api_context.level.value < required_context.value:
            msg = (
                f"You're trying to use an SDK method that requires an api context of "
                f"{required_context.name}, "
                f"however the SDK is running in a less specific context level: "
                f"{self.config.api_context.level}."
            )
            raise PermitContextError(msg)
