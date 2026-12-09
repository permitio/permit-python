"""Each key or id a client method puts in its URL path is one segment (PER-20642).

Every public method of ``permit.api``, ``permit.elements`` and ``permit.pdp_api`` is found by
introspection, on the async and on the blocking client, and called with generated arguments:
every string and UUID it takes, as an argument or as a field of a model argument, is a
distinct token. The tokens in the path of the request the method sends are its path
arguments. Only methods of ``permit.api`` and the Elements-route methods of
``permit.elements`` have any: the others send ids in bodies and queries.

``PATH_ARGUMENTS`` lists them. ``test_the_path_arguments_are_the_listed_ones`` fails for a
method that puts an argument in its path and is not listed there, so a method added later
must be listed, and is then covered. ``test_a_path_argument_is_one_segment_or_refused``
sends each listed argument the ``VALUES``, hostile values and valid keys, and reads the
request target as it was sent, still percent-encoded:

- a value is sent as one segment of the method's own path, which decodes back to the value;
- a value that cannot be one segment raises ``ValueError`` that names the argument, and
  nothing is sent;
- a valid key, an email or a ``"<type>:<key>"`` instance id is sent byte for byte as it is.

The methods in ``FACTS_PROXY_METHODS`` send their requests to the PDP's facts proxy when
``proxy_facts_via_pdp`` is on, which decodes the path once more before it forwards it: they
are tested that way too.

Every request is answered 404 by a local ``KeepAliveServer``, which each method raises as a
``PermitApiError``: only the request it sent matters here. The server keeps connections
open, so the thousands of calls take a few connections rather than one each. The API context
is pre-populated, so no ``/v2/api-key/scope`` lookup is sent.
"""

import asyncio
import inspect
import re
import types
from collections.abc import Callable, Iterator
from enum import Enum
from typing import Annotated, Any, NamedTuple, Union, get_args, get_origin
from urllib.parse import unquote
from uuid import UUID

import pytest
from pydantic.v1 import BaseModel

from permit import Permit
from permit.api.base import BasePermitApi
from permit.api.context import ApiContext, ApiContextLevel
from permit.config import PermitConfig
from permit.exceptions import PermitApiError
from permit.pdp_api.base import BasePdpPermitApi
from permit.sync import Permit as SyncPermit
from permit.utils.sdk_logger import MIN_SECRET_LENGTH
from tests.keepalive_server import KeepAliveServer
from tests.utils import ENVIRONMENT, FACTS, NOT_FOUND, ORG, PROJECT

# The 3.0 facade methods of permit.api, such as get_user(), warn that they are deprecated.
pytestmark = pytest.mark.filterwarnings("ignore::DeprecationWarning")

FLAVOURS = ["async", "sync"]

# Every method that puts an argument in its URL path, and those arguments: a parameter by
# its name, a field of a model argument as "<parameter>.<field>". A method of permit.api is
# named by its path under permit.api, such as "users.get"; one of permit.elements by its path
# under the client, such as "elements.get_access_request".
PATH_ARGUMENTS: dict[str, tuple[str, ...]] = {
    "access_requests.approve": (
        "access_request_id",
        "elements_config_key",
        "user_key",
        "tenant_key",
    ),
    "access_requests.cancel": (
        "access_request_id",
        "elements_config_key",
        "user_key",
        "tenant_key",
    ),
    "access_requests.create": ("elements_config_key", "user_key", "tenant_key"),
    "access_requests.deny": ("access_request_id", "elements_config_key", "user_key", "tenant_key"),
    "access_requests.get": ("access_request_id", "elements_config_key", "user_key", "tenant_key"),
    "access_requests.list": ("elements_config_key", "user_key", "tenant_key"),
    "access_requests.update_reviewer": (
        "access_request_id",
        "elements_config_key",
        "user_key",
        "tenant_key",
    ),
    "action_groups.create": ("resource_key",),
    "action_groups.delete": ("resource_key", "group_key"),
    "action_groups.get": ("resource_key", "group_key"),
    "action_groups.get_by_id": ("resource_id", "group_id"),
    "action_groups.get_by_key": ("resource_key", "group_key"),
    "action_groups.list": ("resource_key",),
    "action_groups.update": ("resource_key", "group_key"),
    "assign_role": ("user_key",),
    "condition_sets.delete": ("condition_set_key",),
    "condition_sets.get": ("condition_set_key",),
    "condition_sets.get_by_id": ("condition_set_id",),
    "condition_sets.get_by_key": ("condition_set_key",),
    "condition_sets.update": ("condition_set_key",),
    "delete_resource": ("resource_key",),
    "delete_role": ("role_key",),
    "delete_tenant": ("tenant_key",),
    "delete_user": ("user_key",),
    "elements.approve_access_request": ("access_request_id", "elements_config_key"),
    "elements.approve_operation_approval": ("operation_approval_id", "elements_config_key"),
    "elements.cancel_access_request": ("access_request_id", "elements_config_key"),
    "elements.cancel_operation_approval": ("operation_approval_id", "elements_config_key"),
    "elements.create_access_request": ("elements_config_key",),
    "elements.create_operation_approval": ("elements_config_key",),
    "elements.deny_access_request": ("access_request_id", "elements_config_key"),
    "elements.deny_operation_approval": ("operation_approval_id", "elements_config_key"),
    "elements.get_access_request": ("access_request_id", "elements_config_key"),
    "elements.get_operation_approval": ("operation_approval_id", "elements_config_key"),
    "elements.list_access_requests": ("elements_config_key",),
    "elements.list_operation_approvals": ("elements_config_key",),
    "elements.update_access_request_reviewer": ("access_request_id", "elements_config_key"),
    "elements.update_operation_approval_reviewer": (
        "operation_approval_id",
        "elements_config_key",
    ),
    "environments.copy": ("project_key", "environment_key"),
    "environments.copy_async": ("project_key", "environment_key"),
    "environments.create": ("project_key",),
    "environments.delete": ("project_key", "environment_key"),
    "environments.get": ("project_key", "environment_key"),
    "environments.get_api_key": ("project_key", "environment_key"),
    "environments.get_by_id": ("project_id", "environment_id"),
    "environments.get_by_key": ("project_key", "environment_key"),
    "environments.get_copy_result": ("project_key", "environment_key", "task_id"),
    "environments.get_stats": ("project_key", "environment_key"),
    "environments.list": ("project_key",),
    "environments.update": ("project_key", "environment_key"),
    "get_resource": ("resource_key",),
    "get_role": ("role_key",),
    "get_tenant": ("tenant_key",),
    "get_user": ("user_key",),
    "groups.assign_group": ("group_instance_key",),
    "groups.assign_role": ("group_instance_key",),
    "groups.assign_user": ("group_instance_key", "user_key"),
    "groups.delete": ("group_instance_key",),
    "groups.get": ("group_instance_key",),
    "groups.remove_group": ("group_instance_key",),
    "groups.remove_role": ("group_instance_key",),
    "groups.remove_user": ("group_instance_key", "user_key"),
    "pdps.refresh_pdp": ("pdp_id",),
    "projects.delete": ("project_key",),
    "projects.get": ("project_key",),
    "projects.get_by_id": ("project_id",),
    "projects.get_by_key": ("project_key",),
    "projects.update": ("project_key",),
    "resource_actions.create": ("resource_key",),
    "resource_actions.delete": ("resource_key", "action_key"),
    "resource_actions.get": ("resource_key", "action_key"),
    "resource_actions.get_by_id": ("resource_id", "action_id"),
    "resource_actions.get_by_key": ("resource_key", "action_key"),
    "resource_actions.list": ("resource_key",),
    "resource_actions.update": ("resource_key", "action_key"),
    "resource_attributes.create": ("resource_key",),
    "resource_attributes.delete": ("resource_key", "attribute_key"),
    "resource_attributes.get": ("resource_key", "attribute_key"),
    "resource_attributes.get_by_id": ("resource_id", "attribute_id"),
    "resource_attributes.get_by_key": ("resource_key", "attribute_key"),
    "resource_attributes.list": ("resource_key",),
    "resource_attributes.update": ("resource_key", "attribute_key"),
    "resource_instances.delete": ("instance_key",),
    "resource_instances.get": ("instance_key",),
    "resource_instances.get_by_id": ("instance_id",),
    "resource_instances.get_by_key": ("instance_key",),
    "resource_instances.update": ("instance_key",),
    "resource_relations.create": ("resource_key",),
    "resource_relations.delete": ("resource_key", "relation_key"),
    "resource_relations.get": ("resource_key", "relation_key"),
    "resource_relations.get_by_id": ("resource_id", "relation_id"),
    "resource_relations.get_by_key": ("resource_key", "relation_key"),
    "resource_relations.list": ("resource_key",),
    "resource_roles.assign_permissions": ("resource_key", "role_key"),
    "resource_roles.create": ("resource_key",),
    "resource_roles.create_role_derivation": ("resource_key", "role_key"),
    "resource_roles.delete": ("resource_key", "role_key"),
    "resource_roles.delete_role_derivation": ("resource_key", "role_key"),
    "resource_roles.get": ("resource_key", "role_key"),
    "resource_roles.get_by_id": ("resource_id", "role_id"),
    "resource_roles.get_by_key": ("resource_key", "role_key"),
    "resource_roles.list": ("resource_key",),
    "resource_roles.remove_permissions": ("resource_key", "role_key"),
    "resource_roles.update": ("resource_key", "role_key"),
    "resource_roles.update_role_derivation_conditions": ("resource_key", "role_key"),
    "resources.delete": ("resource_key",),
    "resources.get": ("resource_key",),
    "resources.get_by_id": ("resource_id",),
    "resources.get_by_key": ("resource_key",),
    "resources.replace": ("resource_key",),
    "resources.update": ("resource_key",),
    "roles.assign_permissions": ("role_key",),
    "roles.delete": ("role_key",),
    "roles.get": ("role_key",),
    "roles.get_by_id": ("role_id",),
    "roles.get_by_key": ("role_key",),
    "roles.remove_permissions": ("role_key",),
    "roles.update": ("role_key",),
    "sync_user": ("user.key",),
    "tenants.add_user": ("tenant_key",),
    "tenants.create_user": ("tenant_key",),
    "tenants.delete": ("tenant_key",),
    "tenants.delete_tenant_user": ("tenant_key", "user_key"),
    "tenants.get": ("tenant_key",),
    "tenants.get_by_id": ("tenant_id",),
    "tenants.get_by_key": ("tenant_key",),
    "tenants.list_tenant_users": ("tenant_key",),
    "tenants.update": ("tenant_key",),
    "unassign_role": ("user_key",),
    "update_resource": ("resource_key",),
    "update_role": ("role_key",),
    "update_tenant": ("tenant_key",),
    "user_attributes.delete": ("attribute_key",),
    "user_attributes.get": ("attribute_key",),
    "user_attributes.update": ("attribute_key",),
    "user_invites.approve": ("user_invite_id",),
    "user_invites.delete": ("user_invite_id",),
    "user_invites.get": ("user_invite_id",),
    "user_invites.update": ("user_invite_id",),
    "users.assign_role": ("assignment.user",),
    "users.delete": ("user_key",),
    "users.get": ("user_key",),
    "users.get_by_id": ("user_id",),
    "users.get_by_key": ("user_key",),
    "users.sync": ("user.key",),
    "users.unassign_role": ("unassignment.user",),
    "users.update": ("user_key",),
}

# The methods of PATH_ARGUMENTS that send their requests to the PDP's facts proxy, at
# "/facts/...", when proxy_facts_via_pdp is on: those of users, tenants and
# resource_instances, and the deprecated methods that call them.
FACTS_PROXY_METHODS = frozenset(
    {
        "assign_role",
        "delete_tenant",
        "delete_user",
        "get_tenant",
        "get_user",
        "resource_instances.delete",
        "resource_instances.get",
        "resource_instances.get_by_id",
        "resource_instances.get_by_key",
        "resource_instances.update",
        "sync_user",
        "tenants.delete",
        "tenants.delete_tenant_user",
        "tenants.get",
        "tenants.get_by_id",
        "tenants.get_by_key",
        "tenants.list_tenant_users",
        "tenants.update",
        "unassign_role",
        "update_tenant",
        "users.assign_role",
        "users.delete",
        "users.get",
        "users.get_by_id",
        "users.get_by_key",
        "users.sync",
        "users.unassign_role",
        "users.update",
    }
)

REFUSED = ("refused",)

# Values for a path argument, and what a method must do with each:
# - "refused": raise ValueError, naming the argument, and send nothing;
# - "encoded": send one path segment, percent-encoded, that decodes back to the value;
# - "as is": send the value itself as the segment, byte for byte, as before PER-20642.
# Every value that is sent costs a connection, so the characters to encode share one value.
VALUES = {
    "../x": "refused",
    "a/b": "refused",
    "a?b": "refused",
    "a#b": "refused",
    "%2e%2e": "refused",
    "a%2Fb": "refused",
    ".": "refused",
    "..": "refused",
    "": "refused",
    # The PDP's facts proxy decodes the path, then drops a tab, LF or CR: ".." and "alice".
    ".\t.": "refused",
    "alice\n": "refused",
    "a\rb": "refused",
    "a\x00b": "refused",
    "a\x1fb": "refused",
    "a\x7fb": "refused",
    "a\\b": "refused",
    # A lone surrogate, which UTF-8 cannot encode.
    "a\ud800b": "refused",
    "a b|c<d>\u00e9": "encoded",
    "a+b;c=d,e!$&'()*": "as is",
    "doc-1": "as is",
    "user@example.com": "as is",
    "document:doc-1": "as is",
}

# A path segment as RFC 3986 allows it: what a server reads as one segment.
SEGMENT = re.compile(r"(?:[A-Za-z0-9\-._~!$&'()*+,;=:@]|%[0-9A-Fa-f]{2})+")


class Target(NamedTuple):
    """A method, by its name in ``public_methods()``, and the arguments to call it with."""

    path: str
    kwargs: dict[str, Any]


class Outcome(NamedTuple):
    """What one call did: the raw paths of the requests it sent, and the ValueError it raised."""

    paths: tuple[str, ...]
    error: ValueError | None


# --- the client and its methods ------------------------------------------------------------


@pytest.fixture
def server() -> Iterator[KeepAliveServer]:
    """A local server that answers every request 404."""
    with KeepAliveServer() as server:
        server.respond_to_all(NOT_FOUND.body, status=NOT_FOUND.status)
        yield server


def make_config(server: KeepAliveServer, *, facts_via_pdp: bool) -> PermitConfig:
    """The API and the PDP at ``server``, the facts requests sent to the PDP if ``facts_via_pdp``.

    The key is organization-level and the context is the environment, which every method of
    ``permit.api`` accepts.
    """
    context = ApiContext()
    context._save_api_key_accessible_scope(org=ORG)
    context.set_environment_level_context(ORG, PROJECT, ENVIRONMENT)
    return PermitConfig(
        token="test-token",
        api_url=server.url,
        pdp=server.url,
        api_context=context,
        proxy_facts_via_pdp=facts_via_pdp,
    )


@pytest.fixture
def config(server: KeepAliveServer) -> PermitConfig:
    """The API and the PDP at ``server``, the facts requests sent to the API."""
    return make_config(server, facts_via_pdp=False)


def public_methods(client: Permit | SyncPermit) -> dict[str, Callable[..., Any]]:
    """Every public method of a client's ``api``, ``elements`` and ``pdp_api``, and their APIs.

    A method of ``permit.api`` is named by its path under it, such as ``"users.get"``; one of
    ``permit.elements`` or ``permit.pdp_api`` by its path under the client, such as
    ``"elements.login_as"``. ``permit.api`` has no API of either name.
    """
    return {
        **_methods(client.api, ""),
        **_methods(client.elements, "elements."),
        **_methods(client.pdp_api, "pdp_api."),
    }


def _methods(api: object, prefix: str) -> dict[str, Callable[..., Any]]:
    methods: dict[str, Callable[..., Any]] = {}
    for name in dir(type(api)):
        if name.startswith("_"):
            continue
        value = getattr(api, name)
        if isinstance(value, (BasePermitApi, BasePdpPermitApi)):
            methods.update(_methods(value, f"{prefix}{name}."))
        elif inspect.ismethod(value):
            methods[f"{prefix}{name}"] = value
    return methods


Build = Callable[[dict[str, Callable[..., Any]]], list[Target]]


def sent(server: KeepAliveServer, before: int) -> tuple[str, ...]:
    """The path of each request target after the first ``before`` requests, as it was sent."""
    return tuple(request.path for request in server.requests[before:])


def run(config: PermitConfig, flavour: str, server: KeepAliveServer, build: Build) -> list[Outcome]:
    """Call each target ``build`` makes from the client's methods, on one new client.

    ``flavour`` is "async" for ``permit.Permit`` or "sync" for ``permit.sync.Permit``.
    """
    if flavour == "async":
        return asyncio.run(_run_async(config, server, build))
    outcomes = []
    with SyncPermit(config) as permit:
        methods = public_methods(permit)
        for target in build(methods):
            before = len(server.requests)
            try:
                result = methods[target.path](**target.kwargs)
            except ValueError as error:
                outcomes.append(Outcome(sent(server, before), error))
                continue
            except PermitApiError:
                result = None
            assert not inspect.isawaitable(result)
            outcomes.append(Outcome(sent(server, before), None))
    return outcomes


async def _run_async(config: PermitConfig, server: KeepAliveServer, build: Build) -> list[Outcome]:
    outcomes = []
    async with Permit(config) as permit:
        methods = public_methods(permit)
        for target in build(methods):
            before = len(server.requests)
            try:
                # Arguments are validated when the method is called, before it is awaited.
                await methods[target.path](**target.kwargs)
            except ValueError as error:
                outcomes.append(Outcome(sent(server, before), error))
                continue
            except PermitApiError:
                pass
            outcomes.append(Outcome(sent(server, before), None))
    return outcomes


# --- generated arguments ---------------------------------------------------------------------


class Tokens:
    """A distinct token for every string or UUID a call takes, by the argument it fills.

    Given ``slot`` and ``value``, the argument ``slot`` gets ``value`` instead of its token,
    and every other argument the same token as without them.
    """

    def __init__(self, slot: str | None = None, value: object = None) -> None:
        self.slots: dict[str, str] = {}
        self._slot = slot
        self._value = value

    def text(self, slot: str) -> object:
        # As long as the shortest Elements token the SDK takes, so it is not refused.
        return self._fill(slot, f"zq{len(self.slots):02d}qz".ljust(MIN_SECRET_LENGTH, "z"))

    def uuid(self, slot: str) -> object:
        return self._fill(slot, UUID(f"7a9c0000-0000-4000-8000-{len(self.slots):012d}"))

    def _fill(self, slot: str, token: object) -> object:
        self.slots[str(token)] = slot
        return self._value if slot == self._slot else token

    def token(self, slot: str) -> str:
        """The token of the argument ``slot``."""
        (token,) = [token for token, name in self.slots.items() if name == slot]
        return token

    def in_paths(self, paths: tuple[str, ...]) -> tuple[str, ...]:
        """The arguments whose token is in one of ``paths``."""
        return tuple(slot for token, slot in self.slots.items() if any(token in p for p in paths))


def _members(annotation: object) -> tuple[object, ...]:
    """The types ``annotation`` allows: the members of a union, or the annotation itself."""
    if get_origin(annotation) is Annotated:
        return _members(get_args(annotation)[0])
    if get_origin(annotation) in (Union, types.UnionType):
        return tuple(m for m in get_args(annotation) if m is not type(None))
    return (annotation,)


def _is_text(annotation: object) -> bool:
    if annotation is Any or annotation is UUID:
        return True
    return (
        isinstance(annotation, type)
        and issubclass(annotation, str)
        and not issubclass(annotation, Enum)
    )


def _is_model(annotation: object) -> bool:
    return isinstance(annotation, type) and issubclass(annotation, BaseModel)


def admits_text(annotation: object) -> bool:
    """Whether ``annotation`` allows a string or a UUID."""
    return any(_is_text(member) for member in _members(annotation))


def sample(annotation: object, slot: str, tokens: Tokens) -> object:
    """A value of type ``annotation`` for the argument ``slot``, its strings and UUIDs tokens.

    Raises:
        TypeError: For a type it cannot make a value of. Teach it the type.
    """
    members = _members(annotation)
    # Of a union, a model shows the fields it puts in the path, and a string shows itself.
    models = [m for m in members if _is_model(m)]
    texts = [m for m in members if _is_text(m)]
    kind = (models or texts or list(members))[0]
    if kind is UUID:
        return tokens.uuid(slot)
    if _is_text(kind):
        return tokens.text(slot)
    if isinstance(kind, type) and issubclass(kind, Enum):
        return next(iter(kind))
    if kind in SCALARS:
        return SCALARS[kind]
    return _sample_container(kind, slot, tokens)


# A value of each scalar type a method takes besides strings and UUIDs.
SCALARS: dict[object, object] = {bool: True, int: 1, float: 1.0}


def _sample_container(kind: object, slot: str, tokens: Tokens) -> object:
    if kind is list or get_origin(kind) is list:
        (item,) = get_args(kind) or (str,)
        return [sample(item, f"{slot}[0]", tokens)]
    if kind is dict or get_origin(kind) is dict:
        return {}
    if isinstance(kind, type) and issubclass(kind, BaseModel):
        values: dict[str, Any] = {
            name: sample(field.outer_type_, f"{slot}.{name}", tokens)
            for name, field in kind.__fields__.items()
            if field.required or admits_text(field.outer_type_)
        }
        # construct() skips validation, so a hostile value reaches the method as it is.
        return kind.construct(**values)
    msg = f"No sample value of {kind!r} for {slot}: teach sample() the type."
    raise TypeError(msg)


def arguments(method: Callable[..., Any], tokens: Tokens) -> dict[str, Any]:
    """Keyword arguments for ``method``: every required one, and every one a string can fill."""
    return {
        name: sample(parameter.annotation, name, tokens)
        for name, parameter in inspect.signature(method, eval_str=True).parameters.items()
        if parameter.default is inspect.Parameter.empty or admits_text(parameter.annotation)
    }


def accepted(method: Callable[..., Any], slot: str) -> Callable[[object], bool]:
    """Whether the method's own argument validation lets a value of the argument ``slot`` in.

    An argument annotated narrower than ``str``, such as a UUID or a constrained key, refuses
    more values than ``path_segment()`` does, with pydantic's ``ValidationError``, a
    ``ValueError``. A field of a model argument is built unvalidated, so it lets anything in.
    """
    model = getattr(getattr(method, "__func__", method), "model", None)
    field = None if model is None else model.__fields__.get(slot)
    if field is None:
        return lambda _value: True
    return lambda value: field.validate(value, {}, loc=slot)[1] is None


def describe(outcome: Outcome, baseline: Outcome, token: str, name: str) -> tuple[object, ...]:
    """What a call did with the value that stood where ``baseline`` had ``token``.

    ``REFUSED``: it raised a ``ValueError`` naming ``name`` and sent nothing.
    ``("segment", <segment>)``: it sent ``baseline``'s requests, the value one RFC 3986 path
    segment, other than "." and "..", where the token was.
    Otherwise what it sent and raised.
    """
    if outcome.error is not None and not outcome.paths and name in str(outcome.error):
        return REFUSED
    segment = _segment(outcome.paths, baseline.paths, token)
    if outcome.error is None and segment is not None:
        return ("segment", segment)
    return ("sent", outcome.paths, "raised", repr(outcome.error))


def _segment(paths: tuple[str, ...], baseline: tuple[str, ...], token: str) -> str | None:
    """The one segment ``paths`` have where ``baseline`` has ``token``, if they have it.

    None if they differ from ``baseline`` in anything else, or the segment is not one RFC 3986
    allows, or is "." or "..".
    """
    if len(paths) != len(baseline):
        return None
    segments = set()
    for path, expected in zip(paths, baseline, strict=True):
        before, found, after = expected.partition(token)
        if not found:
            if path != expected:
                return None
            continue
        if not (path.startswith(before) and path.endswith(after)):
            return None
        segments.add(path[len(before) : len(path) - len(after)])
    if len(segments) != 1:
        return None
    (segment,) = segments
    return segment if SEGMENT.fullmatch(segment) and segment not in (".", "..") else None


# --- the tests -----------------------------------------------------------------------------


@pytest.mark.parametrize("flavour", FLAVOURS)
@pytest.mark.parametrize("facts_via_pdp", [False, True], ids=["api", "facts-via-pdp"])
def test_the_path_arguments_are_the_listed_ones(
    server: KeepAliveServer, flavour: str, *, facts_via_pdp: bool
) -> None:
    config = make_config(server, facts_via_pdp=facts_via_pdp)
    tokens: dict[str, Tokens] = {}

    def build(methods: dict[str, Callable[..., Any]]) -> list[Target]:
        for name in sorted(methods):
            tokens[name] = Tokens()
        return [Target(name, arguments(methods[name], tokens[name])) for name in tokens]

    outcomes = dict(zip(tokens, run(config, flavour, server, build), strict=True))

    # Each method sends a request with the generated arguments, so none goes unread.
    assert {name: o for name, o in outcomes.items() if o.error or not o.paths} == {}
    found = {name: tokens[name].in_paths(outcome.paths) for name, outcome in outcomes.items()}
    assert {name: slots for name, slots in found.items() if slots} == PATH_ARGUMENTS
    via_facts_proxy = {
        name
        for name in PATH_ARGUMENTS
        if any(path.startswith("/facts/") for path in outcomes[name].paths)
    }
    assert via_facts_proxy == (FACTS_PROXY_METHODS if facts_via_pdp else set())


SLOTS = [
    (method, slot, facts_via_pdp)
    for facts_via_pdp in (False, True)
    for method, slots in PATH_ARGUMENTS.items()
    for slot in slots
    if not facts_via_pdp or method in FACTS_PROXY_METHODS
]


@pytest.mark.parametrize("flavour", FLAVOURS)
@pytest.mark.parametrize(
    "target",
    SLOTS,
    ids=[f"{method}-{slot}{'-facts-via-pdp' * via_pdp}" for method, slot, via_pdp in SLOTS],
)
def test_a_path_argument_is_one_segment_or_refused(
    server: KeepAliveServer, target: tuple[str, str, bool], flavour: str
) -> None:
    method, slot, facts_via_pdp = target
    config = make_config(server, facts_via_pdp=facts_via_pdp)
    values = list(VALUES)
    baseline_tokens = Tokens()
    checks: list[Callable[[object], bool]] = []

    def build(methods: dict[str, Callable[..., Any]]) -> list[Target]:
        checks.append(accepted(methods[method], slot))
        return [Target(method, arguments(methods[method], baseline_tokens))] + [
            Target(method, arguments(methods[method], Tokens(slot, value))) for value in values
        ]

    baseline, *outcomes = run(config, flavour, server, build)

    assert baseline.error is None
    assert baseline.paths
    token = baseline_tokens.token(slot)
    described = {
        value: _kind(value, describe(outcome, baseline, token, slot))
        for value, outcome in zip(values, outcomes, strict=True)
    }
    (accepts,) = checks
    assert described == {
        value: REFUSED if kind == "refused" or not accepts(value) else (kind, value)
        for value, kind in VALUES.items()
    }


def _kind(value: str, described: tuple[object, ...]) -> tuple[object, ...]:
    """``("as is", value)`` or ``("encoded", <decoded>)`` for a segment, else ``described``."""
    if described[0] != "segment":
        return described
    segment = str(described[1])
    return ("as is", segment) if segment == value else ("encoded", unquote(segment))


# users.sync() takes a dict that is not a valid UserCreate and sends it as it is, its "key"
# in the path. A dict that is a valid UserCreate becomes one, which the other tests cover.
USER_SYNC_KEYS = {
    "encoded": ({"key": "a b"}, ("segment", "a%20b")),
    "slash": ({"key": "../x"}, REFUSED),
    "question-mark": ({"key": "a?b"}, REFUSED),
    "backslash": ({"key": "a\\b"}, REFUSED),
    "not-a-string": ({"key": ["user"]}, REFUSED),
}


@pytest.mark.parametrize("flavour", FLAVOURS)
@pytest.mark.parametrize(("user", "expected"), USER_SYNC_KEYS.values(), ids=USER_SYNC_KEYS.keys())
def test_users_sync_sends_the_key_of_a_dict_as_one_segment_or_refuses_it(
    server: KeepAliveServer,
    config: PermitConfig,
    user: dict[str, object],
    expected: tuple[object, ...],
    flavour: str,
) -> None:
    def build(_methods: dict[str, Callable[..., Any]]) -> list[Target]:
        return [Target("users.sync", {"user": user})]

    (outcome,) = run(config, flavour, server, build)

    baseline = Outcome((f"{FACTS}/users/zq00qz",), None)
    assert describe(outcome, baseline, "zq00qz", "user['key']") == expected


# The API methods put the context's project and environment in their paths as they are, so the
# context refuses one that cannot be one segment, before it changes anything.
CONTEXT_VALUES = ["", ".", "..", "a/b", "a?b", "%2e%2e", ".\t.", "alice\n", "a\\b", "a\ud800b"]
VALID_CONTEXTS = {
    "keys": (PROJECT, ENVIRONMENT),
    "uuids": (
        "4f8e9b6a-2c1d-4e3f-9a8b-7c6d5e4f3a2b",
        "0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d",
    ),
}


def _org_level_context() -> ApiContext:
    context = ApiContext()
    context._save_api_key_accessible_scope(org=ORG)
    return context


@pytest.mark.parametrize("value", CONTEXT_VALUES, ids=repr)
@pytest.mark.parametrize("argument", ["project", "environment"])
def test_the_environment_context_refuses_a_value_that_is_not_one_segment(
    argument: str, value: str
) -> None:
    context = _org_level_context()
    keys = {"project": PROJECT, "environment": ENVIRONMENT, argument: value}

    with pytest.raises(ValueError, match=rf"^{argument} must not"):
        context.set_environment_level_context(ORG, keys["project"], keys["environment"])

    assert (context.level, context.project, context.environment) == (
        ApiContextLevel.WAIT_FOR_INIT,
        None,
        None,
    )


@pytest.mark.parametrize("value", CONTEXT_VALUES, ids=repr)
def test_the_project_context_refuses_a_project_that_is_not_one_segment(value: str) -> None:
    context = _org_level_context()

    with pytest.raises(ValueError, match=r"^project must not"):
        context.set_project_level_context(ORG, value)

    assert (context.level, context.project) == (ApiContextLevel.WAIT_FOR_INIT, None)


@pytest.mark.parametrize(
    ("project", "environment"), VALID_CONTEXTS.values(), ids=VALID_CONTEXTS.keys()
)
def test_the_context_takes_project_and_environment_keys_and_uuids(
    project: str, environment: str
) -> None:
    context = _org_level_context()

    context.set_environment_level_context(ORG, project, environment)
    assert (context.level, context.project, context.environment) == (
        ApiContextLevel.ENVIRONMENT,
        project,
        environment,
    )
    context.set_project_level_context(ORG, project)
    assert (context.level, context.project) == (ApiContextLevel.PROJECT, project)
