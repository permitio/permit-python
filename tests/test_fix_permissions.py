"""Offline tests pinning the permission strings the SDK puts on the wire.

A role's ``permissions`` list has two different formats, and the server decides
which one applies from the kind of role:

* a top level (tenant) role takes ``"{resource_key}:{action_key}"`` -- the server
  splits the string on the first colon;
* a *resource* role takes a bare ``"{action_key}"`` -- the role already belongs to
  a resource, so the server reads the whole string as an action key of that
  resource, and returns it in the same form.

Sending ``"document:read"`` for a resource role therefore asks for an action keyed
``"document:read"`` and fails with ``MISSING_PERMISSIONS ... 'document:document:read'``
-- the doubled prefix is the server quoting the resource it searched plus the key it
was given, not the SDK concatenating anything.

The SDK forwards each permission string byte-for-byte, for both role kinds: the wire tests
of ``tests/test_schema_offline.py`` pin the bodies of ``roles.create()`` and of the resource
role methods, and the test here pins the one input a helpful strip would change.
"""

import json
import uuid
from typing import Any

from pytest_httpserver import HTTPServer

from permit.api.models import ResourceRoleCreate
from tests.utils import permit_with_key_scope

ORG_ID = str(uuid.uuid4())
PROJECT_ID = str(uuid.uuid4())
ENV_ID = str(uuid.uuid4())

RESOURCE_KEY = "document"
ROLE_KEY = "editor"

RESOURCE_ROLES_PATH = f"/v2/schema/{PROJECT_ID}/{ENV_ID}/resources/{RESOURCE_KEY}/roles"


def _resource_role_response(permissions: list[str]) -> dict[str, Any]:
    """One ``ResourceRoleRead`` as the backend serializes it (bare action keys)."""
    return {
        "id": str(uuid.uuid4()),
        "key": ROLE_KEY,
        "name": "Editor",
        "description": "can edit a document",
        "permissions": permissions,
        "extends": [],
        "attributes": {},
        "organization_id": ORG_ID,
        "project_id": PROJECT_ID,
        "environment_id": ENV_ID,
        "resource_id": str(uuid.uuid4()),
        "resource": RESOURCE_KEY,
        "created_at": "2026-01-01T00:00:00+00:00",
        "updated_at": "2026-01-02T00:00:00+00:00",
    }


def _sent_body(httpserver: HTTPServer, path: str, method: str) -> dict[str, Any]:
    """The JSON body of the single request the SDK made to ``path``."""
    requests = [
        request
        for request, _response in httpserver.log
        if request.path == path and request.method == method
    ]
    assert len(requests) == 1, f"expected exactly one {method} {path}, got {len(requests)}"
    body: dict[str, Any] = json.loads(requests[0].get_data(as_text=True))
    return body


async def test_resource_role_create_does_not_strip_a_caller_supplied_prefix(
    httpserver: HTTPServer,
) -> None:
    """A caller who sends ``resource:action`` gets it on the wire, verbatim.

    The SDK must not paper over the format mismatch: the server's
    ``MISSING_PERMISSIONS ... 'document:document:read'`` is the signal that tells a
    caller they used the top level role format for a resource role.
    """
    httpserver.expect_request(RESOURCE_ROLES_PATH, method="POST").respond_with_json(
        _resource_role_response([f"{RESOURCE_KEY}:read"])
    )
    permit = permit_with_key_scope(httpserver, ORG_ID, PROJECT_ID, ENV_ID)

    await permit.api.resource_roles.create(
        RESOURCE_KEY,
        ResourceRoleCreate(key=ROLE_KEY, name="Editor", permissions=[f"{RESOURCE_KEY}:read"]),
    )

    assert _sent_body(httpserver, RESOURCE_ROLES_PATH, "POST")["permissions"] == [
        f"{RESOURCE_KEY}:read"
    ]
    httpserver.check_assertions()
