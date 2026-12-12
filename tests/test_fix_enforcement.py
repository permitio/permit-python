"""Offline regression tests for the enforcement layer (group B).

Every request is served by a local ``pytest_httpserver``: no network, no API
key and no PDP container. The assertions are on the exact JSON body the SDK
puts on the wire, because that body is what decides an authorization outcome.
"""

import json
from collections.abc import Callable
from typing import Any

import pytest
from pytest_httpserver import HTTPServer
from werkzeug import Request, Response

from permit.config import LoggerConfig, PermitConfig
from permit.enforcement.enforcer import Enforcer
from permit.enforcement.interfaces import AuthorizedUsersResult, UserInput


@pytest.fixture
def pdp_url(httpserver: HTTPServer) -> str:
    return httpserver.url_for("").rstrip("/")


@pytest.fixture
def enforcer(pdp_url: str) -> Enforcer:
    return Enforcer(
        PermitConfig(
            token="offline-test-token",
            pdp=pdp_url,
            api_url="http://localhost:1",
            log=LoggerConfig(level="debug", enable=False),
        )
    )


def _recorder(bodies: list[Any], payload: object) -> Callable[[Request], Response]:
    def handler(request: Request) -> Response:
        bodies.append(json.loads(request.get_data()))
        return Response(json.dumps(payload), content_type="application/json")

    return handler


# --- bug 1: unguarded `from pydantic import parse_obj_as` --------------------


@pytest.mark.asyncio
async def test_authorized_users_parses_pdp_response(
    httpserver: HTTPServer, enforcer: Enforcer
) -> None:
    """Before the fix this raised TypeError under pydantic v2.

    ``AuthorizedUsersResult`` was a pydantic v1 model in permit 3.x, so the v2 ``parse_obj_as``
    shim called ``BaseModel.validate(cls, obj)`` on it:
    "BaseModel.validate() takes 2 positional arguments but 3 were given".
    """
    bodies: list[Any] = []
    pdp_response = {
        "resource": "document:readme",
        "tenant": "default",
        "users": {
            "user_a": [
                {
                    "user": "user_a",
                    "tenant": "default",
                    "resource": "document:readme",
                    "role": "editor",
                }
            ]
        },
    }
    httpserver.expect_request("/authorized_users", method="POST").respond_with_handler(
        _recorder(bodies, pdp_response)
    )

    result = await enforcer.authorized_users("read", "document:readme", {"attr": 1})

    assert isinstance(result, AuthorizedUsersResult)
    assert result.resource == "document:readme"
    assert result.tenant == "default"
    assert result.users["user_a"][0].role == "editor"
    assert bodies == [
        {
            "action": "read",
            "resource": {
                "type": "document",
                "key": "readme",
                "tenant": "default",
                "context": {"tenant": "default"},
            },
            "context": {"attr": 1},
        }
    ]


# --- bug 2: context dropped by bulk_check / filter_objects -------------------


@pytest.mark.asyncio
async def test_bulk_check_sends_per_check_context(
    httpserver: HTTPServer, enforcer: Enforcer
) -> None:
    """A per-check ``context`` must reach the wire, not be silently discarded."""
    bodies: list[Any] = []
    httpserver.expect_request("/allowed/bulk", method="POST").respond_with_handler(
        _recorder(bodies, {"allow": [{"allow": True}, {"allow": False}]})
    )

    decisions = await enforcer.bulk_check(
        [
            {
                "user": "user_a",
                "action": "read",
                "resource": "document:a",
                "context": {"ip": "10.0.0.1"},
            },
            {
                "user": "user_b",
                "action": "read",
                "resource": "document:b",
                "context": None,
            },
        ]
    )

    assert decisions == [True, False]
    assert [entry["context"] for entry in bodies[0]] == [{"ip": "10.0.0.1"}, {}]


@pytest.mark.asyncio
async def test_bulk_check_merges_per_check_context_over_method_context(
    httpserver: HTTPServer, enforcer: Enforcer
) -> None:
    """Precedence: per-check context wins over the method-level context."""
    bodies: list[Any] = []
    httpserver.expect_request("/allowed/bulk", method="POST").respond_with_handler(
        _recorder(bodies, {"allow": [{"allow": True}]})
    )

    await enforcer.bulk_check(
        [
            {
                "user": "user_a",
                "action": "read",
                "resource": "document:a",
                "context": {"region": "eu", "nested": {"b": 2}},
            }
        ],
        context={"region": "us", "source": "api", "nested": {"a": 1}},
    )

    assert bodies[0][0]["context"] == {
        "region": "eu",
        "source": "api",
        "nested": {"a": 1, "b": 2},
    }


@pytest.mark.asyncio
async def test_bulk_check_uses_method_context_when_check_has_none(
    httpserver: HTTPServer, enforcer: Enforcer
) -> None:
    bodies: list[Any] = []
    httpserver.expect_request("/allowed/bulk", method="POST").respond_with_handler(
        _recorder(bodies, {"allow": [{"allow": True}]})
    )

    await enforcer.bulk_check(
        [{"user": "user_a", "action": "read", "resource": "document:a", "context": None}],
        context={"region": "us"},
    )

    assert bodies[0][0]["context"] == {"region": "us"}


@pytest.mark.asyncio
async def test_filter_objects_forwards_caller_context(
    httpserver: HTTPServer, enforcer: Enforcer
) -> None:
    """Before the fix every check went out with ``"context": {}``.

    A context-dependent ABAC policy therefore evaluated against an empty
    context and could return the wrong subset.
    """
    bodies: list[Any] = []
    httpserver.expect_request("/allowed/bulk", method="POST").respond_with_handler(
        _recorder(bodies, {"allow": [{"allow": True}, {"allow": False}]})
    )

    resources: list[dict[str, Any]] = [
        {"type": "document", "key": "a", "tenant": "t1", "attributes": {"owner": "user_a"}},
        {"type": "document", "key": "b", "tenant": "t1", "attributes": {"owner": "user_b"}},
    ]
    allowed = await enforcer.filter_objects(
        "user_a", "read", {"location": "eu", "mfa": True}, resources
    )

    assert allowed == [resources[0]]
    assert [entry["context"] for entry in bodies[0]] == [
        {"location": "eu", "mfa": True},
        {"location": "eu", "mfa": True},
    ]


@pytest.mark.asyncio
async def test_filter_objects_keeps_per_resource_context_on_the_resource(
    httpserver: HTTPServer, enforcer: Enforcer
) -> None:
    """A resource-level ``context`` stays on the resource, not on the query."""
    bodies: list[Any] = []
    httpserver.expect_request("/allowed/bulk", method="POST").respond_with_handler(
        _recorder(bodies, {"allow": [{"allow": True}]})
    )

    await enforcer.filter_objects(
        "user_a",
        "read",
        {"location": "eu"},
        [{"type": "document", "key": "a", "tenant": "t1", "context": {"branch": "main"}}],
    )

    entry = bodies[0][0]
    assert entry["context"] == {"location": "eu"}
    assert entry["resource"]["context"] == {"branch": "main", "tenant": "t1"}


USER_PERMISSIONS = {
    "document:doc-1": {
        "tenant": {"key": "t1", "attributes": {}},
        "resource": {"key": "doc-1", "type": "document", "attributes": {"owner": "user_a"}},
        "permissions": ["document:read", "document:update"],
    }
}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "pdp_response",
    [USER_PERMISSIONS, {"result": {"permissions": USER_PERMISSIONS}}],
    ids=["bare", "result.permissions"],
)
async def test_get_user_permissions_unwraps_both_pdp_response_shapes(
    httpserver: HTTPServer, enforcer: Enforcer, pdp_response: dict[str, Any]
) -> None:
    """The PDP answers with the permissions map itself or with it under ``result.permissions``."""
    bodies: list[Any] = []
    httpserver.expect_request("/user-permissions", method="POST").respond_with_handler(
        _recorder(bodies, pdp_response)
    )

    result = await enforcer.get_user_permissions("user_a", ["t1"], ["document:doc-1"], ["document"])

    assert result == USER_PERMISSIONS
    assert bodies == [
        {
            "user": {"key": "user_a"},
            "tenants": ["t1"],
            "resources": ["document:doc-1"],
            "resource_types": ["document"],
        }
    ]


# --- bug 3: snake_case user fields silently dropped --------------------------


def test_user_input_accepts_snake_case_and_alias() -> None:
    assert UserInput(key="u1", first_name="John", last_name="Doe", email="a@b.c").model_dump(
        exclude_unset=True
    ) == {
        "key": "u1",
        "first_name": "John",
        "last_name": "Doe",
        "email": "a@b.c",
    }
    assert UserInput(key="u1", firstName="John", lastName="Doe").model_dump(exclude_unset=True) == {
        "key": "u1",
        "first_name": "John",
        "last_name": "Doe",
    }


@pytest.mark.asyncio
async def test_check_sends_snake_case_user_fields(
    httpserver: HTTPServer, enforcer: Enforcer
) -> None:
    """The PDP reads ``first_name``/``last_name``; both spellings must reach it."""
    bodies: list[Any] = []
    httpserver.expect_request("/allowed", method="POST").respond_with_handler(
        _recorder(bodies, {"allow": True})
    )

    decision = await enforcer.check(
        {"key": "u1", "first_name": "John", "last_name": "Doe", "attributes": {"tier": "gold"}},
        "read",
        "document:a",
    )

    assert decision is True
    assert bodies[0]["user"] == {
        "key": "u1",
        "first_name": "John",
        "last_name": "Doe",
        "attributes": {"tier": "gold"},
    }


@pytest.mark.asyncio
async def test_bulk_check_sends_snake_case_user_fields(
    httpserver: HTTPServer, enforcer: Enforcer
) -> None:
    bodies: list[Any] = []
    httpserver.expect_request("/allowed/bulk", method="POST").respond_with_handler(
        _recorder(bodies, {"allow": [{"allow": True}]})
    )

    await enforcer.bulk_check(
        [
            {
                "user": {"key": "u1", "first_name": "John"},
                "action": "read",
                "resource": "document:a",
                "context": None,
            }
        ]
    )

    assert bodies[0][0]["user"] == {"key": "u1", "first_name": "John"}


# --- the caller's objects are left alone ------------------------------------


@pytest.mark.asyncio
async def test_check_does_not_modify_the_callers_resource_context(
    httpserver: HTTPServer, enforcer: Enforcer
) -> None:
    """The tenant is written into the context the SDK sends, not into the caller's dict.

    ``ResourceInput.context`` is annotated ``dict[Any, Any]``, which pydantic
    validates into a copy. A bare ``dict`` keeps the caller's object instead, and the
    tenant that ``_normalize_resource`` adds would then leak into it.
    """
    bodies: list[Any] = []
    httpserver.expect_request("/allowed", method="POST").respond_with_handler(
        _recorder(bodies, {"allow": True})
    )
    context: dict[str, Any] = {"region": "eu"}
    resource = {"type": "document", "key": "readme", "tenant": "t1", "context": context}

    assert await enforcer.check("user-1", "read", resource) is True

    assert context == {"region": "eu"}
    assert bodies[0]["resource"]["context"] == {"region": "eu", "tenant": "t1"}
