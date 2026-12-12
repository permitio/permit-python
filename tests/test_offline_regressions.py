"""Offline regression tests.

These tests never reach the Permit REST API, a PDP, or any other remote host and
they need no API key: every request is served by a local ``pytest_httpserver``
instance, and the SDK context is pre-populated so no API-key scope lookup is
issued.
"""

import ast
import tomllib
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from decimal import Decimal
from operator import attrgetter
from pathlib import Path
from typing import Any, NamedTuple
from uuid import uuid4

import aiohttp
import pytest
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name
from packaging.version import Version
from pydantic import ValidationError
from pytest_httpserver import HTTPServer
from werkzeug import Request

import permit
from permit import Permit, Resource, User
from permit.api.context import ApiContextLevel, ApiKeyAccessLevel
from permit.api.encoders import jsonable_encoder
from permit.api.models import (
    ProjectCreate,
    RoleAssignmentCreate,
)
from permit.api.projects import ProjectsApi
from permit.api.users import UsersApi
from permit.config import PermitConfig
from permit.enforcement.enforcer import CheckQuery
from permit.exceptions import (
    PermitApiError,
    PermitConnectionError,
    PermitContextError,
    handle_api_error,
)
from permit.utils.context import ContextStore
from tests.utils import FACTS, Call, call, invoke


def role_assignment_read_payload() -> dict[str, Any]:
    now = datetime.now(UTC).isoformat()
    return {
        "id": str(uuid4()),
        "user": "user-1",
        "role": "admin",
        "tenant": "tenant-1",
        "user_id": str(uuid4()),
        "role_id": str(uuid4()),
        "tenant_id": str(uuid4()),
        "organization_id": str(uuid4()),
        "project_id": str(uuid4()),
        "environment_id": str(uuid4()),
        "created_at": now,
    }


def user_read_payload(key: str) -> dict[str, Any]:
    now = datetime.now(UTC).isoformat()
    return {
        "key": key,
        "id": str(uuid4()),
        "organization_id": str(uuid4()),
        "project_id": str(uuid4()),
        "environment_id": str(uuid4()),
        "created_at": now,
        "updated_at": now,
    }


def single_request(httpserver: HTTPServer) -> Request:
    """Return the only request the server handled, failing if there was not exactly one."""
    assert len(httpserver.log) == 1, (
        f"expected exactly one request, got {[r.url for r, _ in httpserver.log]}"
    )
    return httpserver.log[0][0]


async def test_users_sync_does_not_mutate_the_caller_dict(
    httpserver: HTTPServer, config: PermitConfig
) -> None:
    """The dict branch of users.sync() must not pop 'key' out of the caller's dict.

    So a caller may retry with the same dict.
    """
    # An invalid email keeps the dict on the dict branch of sync()'s `UserCreate | dict`.
    user = {"key": "user-1", "email": "not-an-email"}
    httpserver.expect_request(f"{FACTS}/users/user-1", method="PUT").respond_with_json(
        user_read_payload("user-1")
    )
    api = UsersApi(config)

    await api.sync(user)
    await api.sync(user)

    assert user == {"key": "user-1", "email": "not-an-email"}
    assert [request.get_json() for request, _ in httpserver.log] == [
        {"key": "user-1", "email": "not-an-email"}
    ] * 2


# pydantic 1 turned a bool into a string and pairs into a dict or a model, so permit 3 sent a
# dict whose only invalid values were of these kinds as the UserCreate it became. pydantic 2
# refuses them: users.sync() raises rather than send such a dict unconverted.
CONVERTED_BY_PYDANTIC_1 = {
    "bool-field": ({"key": "user-1", "first_name": True}, [("string_type", ("first_name",))]),
    "bool-key": ({"key": True}, [("string_type", ("key",))]),
    "bool-attribute-name": (
        {"key": "user-1", "attributes": {True: "on"}},
        [("string_type", ("attributes", True, "[key]"))],
    ),
    "bool-role": (
        {"key": "user-1", "role_assignments": [{"role": True}]},
        [("string_type", ("role_assignments", 0, "role"))],
    ),
    "pairs-for-attributes": (
        {"key": "user-1", "attributes": [("team", "ops")]},
        [("dict_type", ("attributes",))],
    ),
    "pairs-for-a-role-assignment": (
        {"key": "user-1", "role_assignments": [[("role", "admin")]]},
        [("model_type", ("role_assignments", 0))],
    ),
    "another-model-for-a-role-assignment": (
        {"key": "user-1", "role_assignments": [RoleAssignmentCreate(user="user-1", role="admin")]},
        [("model_type", ("role_assignments", 0))],
    ),
    "two-of-them": (
        {"key": "user-1", "first_name": False, "attributes": [("team", "ops")]},
        [("string_type", ("first_name",)), ("dict_type", ("attributes",))],
    ),
}


@pytest.mark.parametrize(
    ("user", "errors"), CONVERTED_BY_PYDANTIC_1.values(), ids=CONVERTED_BY_PYDANTIC_1.keys()
)
async def test_users_sync_refuses_a_dict_permit_3_sent_converted(
    httpserver: HTTPServer,
    config: PermitConfig,
    user: dict[str, object],
    errors: list[tuple[str, tuple[object, ...]]],
) -> None:
    with pytest.raises(ValidationError) as caught:
        await UsersApi(config).sync(user)

    assert caught.value.title == "UsersApi.sync"
    assert [(error["type"], error["loc"]) for error in caught.value.errors()] == [
        (error_type, (1, *loc)) for error_type, loc in errors
    ]
    assert httpserver.log == []


# A dict with another invalid value, beside these kinds or not, pydantic 1 refused too, and
# permit 3 sent it as it was.
REFUSED_BY_PYDANTIC_1_TOO = {
    "list-for-a-string": {"key": "user-1", "first_name": ["Ann"]},
    "string-for-attributes": {"key": "user-1", "attributes": "team"},
    "string-for-a-role-assignment": {"key": "user-1", "role_assignments": ["admin"]},
    "bool-beside-an-invalid-email": {"key": "user-1", "email": "not-an-email", "first_name": True},
}


@pytest.mark.parametrize(
    "user", REFUSED_BY_PYDANTIC_1_TOO.values(), ids=REFUSED_BY_PYDANTIC_1_TOO.keys()
)
async def test_users_sync_sends_a_dict_pydantic_1_refused_too_as_it_is(
    httpserver: HTTPServer, config: PermitConfig, user: dict[str, object]
) -> None:
    httpserver.expect_request(f"{FACTS}/users/user-1", method="PUT").respond_with_json(
        user_read_payload("user-1")
    )

    await UsersApi(config).sync(user)

    assert [request.get_json() for request, _ in httpserver.log] == [user]


def test_user_and_resource_aliases_work_with_isinstance() -> None:
    # Type checkers see Dict[str, Any] in these aliases, and reject them as isinstance's
    # second argument. At runtime they keep the bare dict, because isinstance rejects a
    # parameterized one: which is what this test checks.
    assert isinstance({"key": "user-1"}, User)  # ty: ignore[invalid-argument-type]
    assert isinstance("user-1", User)  # ty: ignore[invalid-argument-type]
    assert isinstance({"type": "document"}, Resource)  # ty: ignore[invalid-argument-type]
    assert isinstance("document", Resource)  # ty: ignore[invalid-argument-type]


INVALID_USER = {"key": "user-1", "email": "not-an-email"}


async def test_users_create_rejects_an_invalid_dict_before_sending_anything(
    httpserver: HTTPServer, config: PermitConfig
) -> None:
    """A dict is validated into the model, so an invalid one raises rather than being sent."""
    with pytest.raises(ValidationError, match="email"):
        await UsersApi(config).create(INVALID_USER)

    assert httpserver.log == []


@pytest.mark.parametrize(
    "path",
    [
        "relationship_tuples.bulk_create",
        "relationship_tuples.bulk_delete",
        "resource_instances.bulk_replace",
        "role_assignments.bulk_assign",
        "role_assignments.bulk_unassign",
        "roles.bulk_replace",
        "tenants.bulk_create",
        "users.bulk_create",
        "users.bulk_replace",
    ],
)
async def test_a_bulk_method_rejects_an_invalid_dict_before_sending_anything(
    httpserver: HTTPServer, config: PermitConfig, path: str
) -> None:
    """Each dict in the list is validated into the method's model as the method is called.

    So a dict without the model's required fields raises an error titled with the method,
    and nothing is sent.
    """
    method = attrgetter(path)(Permit(config).api)

    with pytest.raises(ValidationError, match="Field required") as caught:
        await method([{}])

    assert caught.value.title == method.__qualname__
    assert httpserver.log == []


async def test_users_assign_role_keeps_explicitly_provided_resource_instance(
    httpserver: HTTPServer, config: PermitConfig
) -> None:
    httpserver.expect_request(f"{FACTS}/users/user-1/roles", method="POST").respond_with_json(
        role_assignment_read_payload()
    )

    await UsersApi(config).assign_role(
        RoleAssignmentCreate(
            user="user-1", role="admin", tenant="tenant-1", resource_instance="doc:readme"
        )
    )

    assert single_request(httpserver).get_json() == {
        "role": "admin",
        "tenant": "tenant-1",
        "resource_instance": "doc:readme",
    }


@pytest.mark.parametrize(
    ("permitted", "required"),
    [
        (ApiKeyAccessLevel.ORGANIZATION_LEVEL_API_KEY, ApiKeyAccessLevel.ENVIRONMENT_LEVEL_API_KEY),
        (ApiKeyAccessLevel.ORGANIZATION_LEVEL_API_KEY, ApiKeyAccessLevel.PROJECT_LEVEL_API_KEY),
        (ApiKeyAccessLevel.PROJECT_LEVEL_API_KEY, ApiKeyAccessLevel.ENVIRONMENT_LEVEL_API_KEY),
        (ApiKeyAccessLevel.ENVIRONMENT_LEVEL_API_KEY, ApiKeyAccessLevel.ENVIRONMENT_LEVEL_API_KEY),
        (ApiKeyAccessLevel.PROJECT_LEVEL_API_KEY, ApiKeyAccessLevel.PROJECT_LEVEL_API_KEY),
        (
            ApiKeyAccessLevel.ORGANIZATION_LEVEL_API_KEY,
            ApiKeyAccessLevel.ORGANIZATION_LEVEL_API_KEY,
        ),
    ],
)
async def test_ensure_access_level_accepts_a_key_broad_enough_for_the_endpoint(
    config: PermitConfig, permitted: ApiKeyAccessLevel, required: ApiKeyAccessLevel
) -> None:
    api = UsersApi(config)
    api.config.api_context._permitted_access_level = permitted

    await api._ensure_access_level(required)


@pytest.mark.parametrize(
    ("permitted", "required"),
    [
        (ApiKeyAccessLevel.ENVIRONMENT_LEVEL_API_KEY, ApiKeyAccessLevel.ORGANIZATION_LEVEL_API_KEY),
        (ApiKeyAccessLevel.ENVIRONMENT_LEVEL_API_KEY, ApiKeyAccessLevel.PROJECT_LEVEL_API_KEY),
        (ApiKeyAccessLevel.PROJECT_LEVEL_API_KEY, ApiKeyAccessLevel.ORGANIZATION_LEVEL_API_KEY),
    ],
)
async def test_ensure_access_level_rejects_a_key_too_narrow_for_the_endpoint(
    config: PermitConfig, permitted: ApiKeyAccessLevel, required: ApiKeyAccessLevel
) -> None:
    api = UsersApi(config)
    api.config.api_context._permitted_access_level = permitted

    with pytest.raises(PermitContextError):
        await api._ensure_access_level(required)


async def test_projects_create_with_an_environment_key_is_refused_before_sending(
    httpserver: HTTPServer, config: PermitConfig
) -> None:
    """Creating a project needs an organization key: an environment key fails before sending."""
    with pytest.raises(PermitContextError):
        await ProjectsApi(config).create(ProjectCreate(key="project-1", name="Project 1"))

    assert httpserver.log == []


SCOPE_ORGANIZATION = "6a1b2c3d-0000-4000-8000-0000000000c1"
SCOPE_PROJECT = "6a1b2c3d-0000-4000-8000-0000000000c2"
SCOPE_ENVIRONMENT = "6a1b2c3d-0000-4000-8000-0000000000c3"


class KeyScope(NamedTuple):
    """An answer of ``/v2/api-key/scope``, and the context the SDK sets from it."""

    answer: dict[str, str | None]
    key_level: ApiKeyAccessLevel
    context_level: ApiContextLevel
    context: tuple[str | None, str | None, str | None]


KEY_SCOPES = {
    "environment-key": KeyScope(
        {
            "organization_id": SCOPE_ORGANIZATION,
            "project_id": SCOPE_PROJECT,
            "environment_id": SCOPE_ENVIRONMENT,
        },
        ApiKeyAccessLevel.ENVIRONMENT_LEVEL_API_KEY,
        ApiContextLevel.ENVIRONMENT,
        (SCOPE_ORGANIZATION, SCOPE_PROJECT, SCOPE_ENVIRONMENT),
    ),
    "project-key": KeyScope(
        {"organization_id": SCOPE_ORGANIZATION, "project_id": SCOPE_PROJECT},
        ApiKeyAccessLevel.PROJECT_LEVEL_API_KEY,
        ApiContextLevel.PROJECT,
        (SCOPE_ORGANIZATION, SCOPE_PROJECT, None),
    ),
    "organization-key": KeyScope(
        {"organization_id": SCOPE_ORGANIZATION, "project_id": None, "environment_id": None},
        ApiKeyAccessLevel.ORGANIZATION_LEVEL_API_KEY,
        ApiContextLevel.ORGANIZATION,
        (SCOPE_ORGANIZATION, None, None),
    ),
}


@pytest.mark.parametrize("flavour", ["async", "sync"])
@pytest.mark.parametrize("scope", KEY_SCOPES.values(), ids=KEY_SCOPES.keys())
def test_the_first_call_sets_the_context_from_the_scope_of_the_api_key(
    httpserver: HTTPServer, flavour: str, scope: KeyScope
) -> None:
    """With no context set, the first call that needs one reads the API key's scope.

    The context is then the key's own level: its organization, and the project and the
    environment of a narrower key.
    """
    url = httpserver.url_for("").rstrip("/")
    config = PermitConfig(token="test-token", api_url=url, pdp=url)
    httpserver.expect_oneshot_request("/v2/api-key/scope", method="GET").respond_with_json(
        scope.answer
    )
    httpserver.expect_oneshot_request("/v2/projects", method="GET").respond_with_json([])

    invoke(config, flavour, call("projects.list"))

    api_context = config.api_context
    assert api_context.permitted_access_level == scope.key_level
    assert api_context.level == scope.context_level
    assert (api_context.organization, api_context.project, api_context.environment) == (
        scope.context
    )
    assert [request.path for request, _ in httpserver.log] == ["/v2/api-key/scope", "/v2/projects"]


async def test_every_sdk_client_sends_the_standard_bearer_scheme(
    httpserver: HTTPServer, config: PermitConfig
) -> None:
    """The enforcer, REST API client and PDP API client must all send "Bearer <token>"."""
    httpserver.expect_request("/allowed", method="POST").respond_with_json({"allow": True})
    httpserver.expect_request(f"{FACTS}/users", method="GET").respond_with_json(
        {"data": [], "total_count": 0, "page_count": 0}
    )
    httpserver.expect_request("/local/role_assignments", method="GET").respond_with_json([])
    permit = Permit(config)

    await permit.check("user-1", "read", "document")
    await permit.api.users.list()
    await permit.pdp_api.role_assignments.list()

    # Read the raw header from the log: expect_request(headers=...) matches the
    # Authorization scheme case-insensitively, so it would also accept "bearer".
    sent = {request.path: request.headers.get("Authorization") for request, _ in httpserver.log}
    assert sent == {
        "/allowed": "Bearer test-token",
        f"{FACTS}/users": "Bearer test-token",
        "/local/role_assignments": "Bearer test-token",
    }


def test_context_store_exposes_no_silently_ignored_transform_api() -> None:
    """register_transform()/transform() were dead: the enforcer never consulted them."""
    assert not hasattr(ContextStore, "register_transform")
    assert not hasattr(ContextStore, "transform")


def test_context_store_derives_context_by_deep_merging_the_base_context() -> None:
    store = ContextStore()
    store.add({"tenant": "t1", "attributes": {"region": "eu"}})

    derived = store.get_derived_context({"attributes": {"tier": "gold"}})

    assert derived == {"tenant": "t1", "attributes": {"region": "eu", "tier": "gold"}}


async def _response_for(
    httpserver: HTTPServer, status: int, body: str, content_type: str | None = None
) -> AsyncIterator[aiohttp.ClientResponse]:
    """Perform one real (localhost) request and hand the live aiohttp response to the caller."""
    httpserver.expect_request("/probe", method="GET").respond_with_data(
        body,
        status=status,
        content_type=content_type or "application/json",
        headers={"Location": "http://elsewhere.test/"},
    )
    url = httpserver.url_for("/probe")
    async with (
        aiohttp.ClientSession() as session,
        session.get(url, allow_redirects=False) as response,
    ):
        yield response


@pytest.mark.parametrize("status", [200, 201, 204, 299])
async def test_handle_api_error_accepts_success_statuses(
    httpserver: HTTPServer, status: int
) -> None:
    async for response in _response_for(httpserver, status, ""):
        await handle_api_error(response)  # accepted: does not raise


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
async def test_handle_api_error_rejects_redirect_statuses(
    httpserver: HTTPServer, status: int
) -> None:
    """A redirect the client did not follow is not a successful API response."""
    async for response in _response_for(
        httpserver, status, "<html>Moved</html>", content_type="text/html"
    ):
        with pytest.raises(PermitApiError) as exc_info:
            await handle_api_error(response)
        assert exc_info.value.status_code == status


def test_check_query_context_is_optional() -> None:
    # bulk_check reads each check's context with .get(), so a query without one
    # is valid and the TypedDict must not make type checkers demand it.
    assert CheckQuery.__required_keys__ == {"user", "action", "resource"}
    assert CheckQuery.__optional_keys__ == {"context"}


# How each decision call reports the status: "got an error: 501" (check), "status code: 501"
# (get_user_permissions and bulk_check, which filter_objects calls). The message also holds
# the PDP's URL, and a random httpserver port can contain 501, so a bare "501" proves nothing.
NOT_IMPLEMENTED = r"(?:status code|got an error): 501\b"


@pytest.mark.parametrize(
    ("pdp_path", "target"),
    [
        pytest.param(
            "/allowed",
            call("check", "user-1", "read", {"type": "document", "tenant": "t1"}),
            id="check",
        ),
        pytest.param(
            "/user-permissions",
            call("get_user_permissions", "user-1", tenants=["t1"]),
            id="get_user_permissions",
        ),
        pytest.param(
            "/allowed/bulk",
            call(
                "filter_objects",
                "user-1",
                "read",
                {},
                [{"type": "document", "key": "doc-1", "tenant": "t1"}],
            ),
            id="filter_objects",
        ),
    ],
)
async def test_a_pdp_answering_501_raises_a_connection_error_naming_the_status(
    httpserver: HTTPServer, config: PermitConfig, pdp_path: str, target: Call
) -> None:
    """A PDP that does not implement a decision call answers 501 (Not Implemented).

    The SDK must raise rather than return a decision, and say which status it got.
    """
    httpserver.expect_request(pdp_path, method="POST").respond_with_json(
        {"detail": "not implemented"}, status=501
    )

    with pytest.raises(PermitConnectionError, match=NOT_IMPLEMENTED):
        await attrgetter(target.path)(Permit(config))(*target.args, **target.kwargs)

    assert single_request(httpserver).path == pdp_path


PYPROJECT = Path(__file__).resolve().parents[1] / "pyproject.toml"
UV_LOCK = PYPROJECT.with_name("uv.lock")


def runtime_requirement(name: str, python_version: str) -> Requirement:
    """Return the one pyproject.toml dependency on `name` that applies on `python_version`.

    The build backend writes [project].dependencies to the wheel's Requires-Dist, which
    is what a consumer's installer evaluates. Each entry is parsed with packaging, so
    one that is not a valid requirement fails here.
    """
    with PYPROJECT.open("rb") as file:
        dependencies = tomllib.load(file)["project"]["dependencies"]
    requirements = [Requirement(dependency) for dependency in dependencies]
    environment = {"python_version": python_version, "python_full_version": f"{python_version}.0"}
    matching = [
        requirement
        for requirement in requirements
        if requirement.name == name
        and (requirement.marker is None or requirement.marker.evaluate(environment))
    ]
    assert len(matching) == 1, (
        f"expected one {name} requirement on Python {python_version}, got {matching}"
    )
    return matching[0]


def pydantic_release_candidates() -> list[str]:
    """Return the release numbers 1.0.0-1.10.29, 2.0.0-2.19.29 and 3.0.0, plus "2.0".

    That covers every pydantic 1 and 2 release so far, so a test can ask which of
    them a specifier allows without reaching PyPI. "2.0" is how pydantic spelled
    its 2.0.0 release.
    """
    candidates = ["2.0", "3.0.0"]
    for major, minor_count in ((1, 11), (2, 20)):
        for minor in range(minor_count):
            candidates.extend(f"{major}.{minor}.{patch}" for patch in range(30))
    return candidates


PYDANTIC_CANDIDATES = pydantic_release_candidates()


@pytest.mark.parametrize("python_version", ["3.11", "3.12", "3.13", "3.14"])
def test_pydantic_requirement_allows_no_release_affected_by_cve_2024_3772(
    python_version: str,
) -> None:
    # CVE-2024-3772 (ReDoS in email validation) is fixed in pydantic 2.4.0 and 1.10.13.
    specifier = runtime_requirement("pydantic", python_version).specifier
    affected = [
        candidate for candidate in PYDANTIC_CANDIDATES if Version(candidate) < Version("2.4.0")
    ]

    assert list(specifier.filter(affected)) == []


@pytest.mark.parametrize(
    ("python_version", "floor"),
    [
        # Below 2.10.0 the offline suite fails (pyproject.toml says how).
        ("3.11", "2.10.0"),
        ("3.12", "2.10.0"),
        ("3.13", "2.10.0"),
        # pydantic 2.11 and older have no Python 3.14 builds.
        ("3.14", "2.12.0"),
    ],
)
def test_pydantic_requirement_allows_every_pydantic_2_from_its_floor_up(
    python_version: str, floor: str
) -> None:
    specifier = runtime_requirement("pydantic", python_version).specifier
    allowed = [Version(candidate) for candidate in specifier.filter(PYDANTIC_CANDIDATES)]

    assert allowed == [
        Version(candidate)
        for candidate in PYDANTIC_CANDIDATES
        if Version(candidate).major == 2 and Version(candidate) >= Version(floor)
    ]


@pytest.mark.parametrize(
    ("name", "python_version", "broken"),
    [
        # `import permit` raises AttributeError from typing_extensions.ParamSpec.
        ("typing-extensions", "3.13", "4.11.0"),
        # typing_extensions.TypedDict loses every key, so CheckQuery has none.
        ("typing-extensions", "3.14", "4.13.2"),
        # `import loguru` warns that asyncio.iscoroutinefunction is going away.
        ("loguru", "3.14", "0.7.2"),
    ],
)
def test_runtime_floor_excludes_versions_broken_on_a_supported_python(
    name: str, python_version: str, broken: str
) -> None:
    assert not runtime_requirement(name, python_version).specifier.contains(broken)


def test_multidict_floor_excludes_the_releases_with_cve_2026_104874() -> None:
    # multidict 6.7.0 to 6.9.0 leak references in the items-view union and subtraction
    # (CVE-2026-104874, GHSA-54p9-h82j-f925), fixed in 6.9.1. The dependency audit scans
    # the floor, so it cannot see an advisory that affects only releases above it.
    specifier = runtime_requirement("multidict", "3.11").specifier

    for affected in ("6.7.0", "6.8.0", "6.9.0"):
        assert not specifier.contains(affected), affected


def test_dnspython_floor_excludes_the_releases_with_high_advisories() -> None:
    # email-validator, which pydantic[email] installs, allows dnspython from 2.0.0.
    # CVE-2026-114605 is fixed in 2.9.0 and CVE-2026-128089 in 2.9.2.
    # The audit's lowest trees found both (PER-20598).
    for python_version in ("3.11", "3.14"):
        specifier = runtime_requirement("dnspython", python_version).specifier
        for affected in ("1.15.0", "2.0.0", "2.8.0", "2.9.1"):
            assert not specifier.contains(affected), (python_version, affected)
        assert specifier.contains("2.9.2"), python_version


def test_idna_floor_excludes_the_releases_with_advisories() -> None:
    # yarl and email-validator allow idna from 2.0. CVE-2024-3651 is fixed in 3.7 and
    # CVE-2026-45409 in 3.15, both MEDIUM. The audit's lowest trees found both (PER-20598).
    for python_version in ("3.11", "3.14"):
        specifier = runtime_requirement("idna", python_version).specifier
        for affected in ("2.0", "3.6", "3.14"):
            assert not specifier.contains(affected), (python_version, affected)
        assert specifier.contains("3.21"), python_version


def test_every_runtime_floor_but_pydantics_is_the_release_uv_lock_pins() -> None:
    # The floor is the release uv.lock pins, per CONTRIBUTING ("Dependencies"). Dependabot's
    # uv updates move only uv.lock, so this test catches a floor left behind. pydantic is the
    # exception: its floors are the lowest releases that pass the suite on each Python, which
    # the compatibility job's floor legs test, and uv.lock pins a newer one.
    with PYPROJECT.open("rb") as file:
        dependencies = tomllib.load(file)["project"]["dependencies"]
    with UV_LOCK.open("rb") as file:
        packages = tomllib.load(file)["package"]
    locked: dict[str, list[Version]] = {}
    for package in packages:
        locked.setdefault(canonicalize_name(package["name"]), []).append(
            Version(package["version"])
        )

    lagging = []
    for requirement in map(Requirement, dependencies):
        name = canonicalize_name(requirement.name)
        if name == "pydantic":
            continue
        assert requirement.marker is None, (
            f"{requirement}: this test compares one floor per package with the lowest release"
            " uv.lock resolves on any Python, so it cannot check a requirement split by marker"
        )
        floors = [Version(spec.version) for spec in requirement.specifier if spec.operator == ">="]
        assert len(floors) == 1, f"{requirement}: expected one >= floor, got {floors}"
        assert name in locked, f"{name} is a runtime dependency that uv.lock does not resolve"
        lowest_locked = min(locked[name])
        if floors[0] < lowest_locked:
            lagging.append(
                f"{name}>={floors[0]} is below the {lowest_locked} that uv.lock resolves:"
                " raise the floor by hand (CONTRIBUTING, Dependencies)"
            )
    assert not lagging, "\n".join(lagging)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (Decimal(1), 1),
        (Decimal("1E+2"), 100),
        (Decimal("1.0"), 1.0),
        (Decimal("-2.5"), -2.5),
    ],
)
def test_jsonable_encoder_encodes_decimals(value: Decimal, expected: float) -> None:
    encoded = jsonable_encoder({"value": value})["value"]

    assert encoded == expected
    assert type(encoded) is type(expected)


@pytest.mark.parametrize("value", ["NaN", "-NaN", "sNaN", "Infinity", "-Infinity"])
def test_jsonable_encoder_rejects_non_finite_decimals(value: str) -> None:
    # JSON has no NaN or Infinity, so the encoder refuses them instead of letting
    # an invalid request body reach the API. It used to raise an unrelated
    # TypeError from comparing the Decimal's str exponent with 0.
    with pytest.raises(TypeError, match="JSON has no NaN or Infinity"):
        jsonable_encoder({"value": Decimal(value)})


PERMIT_PACKAGE = Path(permit.__file__).resolve().parent


def pydantic_v1_imports(tree: ast.AST) -> list[int]:
    """Return, in order, the lines that import ``pydantic.v1`` or a module under it.

    A ``from`` import counts each name it takes as a module too, so ``from pydantic import
    v1`` is found. A relative import names a module of the package itself, not pydantic.
    """
    lines = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            modules = [node.module, *(f"{node.module}.{alias.name}" for alias in node.names)]
        elif isinstance(node, ast.Import):
            modules = [alias.name for alias in node.names]
        else:
            continue
        if any(module == "pydantic.v1" or module.startswith("pydantic.v1.") for module in modules):
            lines.append(node.lineno)
    return sorted(lines)


def test_sdk_does_not_import_the_pydantic_v1_layer() -> None:
    """The SDK's models are pydantic 2 models: a pydantic.v1 one would not validate among them.

    pydantic 2 refuses a pydantic.v1 model inside a pydantic 2 one, and pydantic 3 drops the
    layer.
    """
    offenders = {}
    for path in sorted([*PERMIT_PACKAGE.rglob("*.py"), *PERMIT_PACKAGE.rglob("*.pyi")]):
        lines = pydantic_v1_imports(ast.parse(path.read_text(encoding="utf-8")))
        if lines:
            offenders[path.relative_to(PERMIT_PACKAGE.parent).as_posix()] = lines

    assert offenders == {}


def test_the_pydantic_v1_import_scan_finds_each_form() -> None:
    source = "\n".join(  # noqa: FLY002 - one item per source line keeps the line numbers readable
        [
            "from pydantic import BaseModel",
            "from pydantic.v1 import Field",
            "import pydantic.v1",
            "from pydantic.v1.fields import ModelField",
            "def lazy():",
            "    import pydantic.v1 as v1",
            "from pydantic.v10 import x",
            "from pydantic import v1",
            "from pydantic import BaseModel, v1 as pv1",
            "from .pydantic import v1",
        ]
    )

    assert pydantic_v1_imports(ast.parse(source)) == [2, 3, 4, 6, 8, 9]
