"""Offline tests pinning the response shape ``resource_relations.list()`` parses.

``GET /v2/schema/{proj}/{env}/resources/{resource}/relations`` returns a
``PaginatedResultRelationRead`` in the published API schema, so it always answers
with a ``{"data": [...], "total_count": N}`` envelope -- never a bare array.
The SDK used to parse it as ``List[RelationRead]``, which made every ``list()`` call
raise ``ValidationError: value is not a valid list``.

The wire tests of ``tests/test_schema_offline.py`` parse the envelope; the test here
checks that a bare array is refused rather than read as an empty page.
"""

import uuid
from typing import Any

import pytest
from pydantic import ValidationError
from pytest_httpserver import HTTPServer

from tests.utils import permit_with_key_scope

ORG_ID = str(uuid.uuid4())
PROJECT_ID = str(uuid.uuid4())
ENV_ID = str(uuid.uuid4())

RESOURCE_KEY = "document"
RELATIONS_PATH = f"/v2/schema/{PROJECT_ID}/{ENV_ID}/resources/{RESOURCE_KEY}/relations"


def _relation(key: str) -> dict[str, Any]:
    """One ``RelationRead`` exactly as the backend serializes it."""
    return {
        "id": str(uuid.uuid4()),
        "key": key,
        "name": f"Relation {key} é中文",
        "description": "owns \U0001f680",
        "organization_id": ORG_ID,
        "project_id": PROJECT_ID,
        "environment_id": ENV_ID,
        "resource_id": str(uuid.uuid4()),
        "resource_key": RESOURCE_KEY,
        "subject_resource_id": str(uuid.uuid4()),
        "subject_resource": "folder",
        "object_resource_id": str(uuid.uuid4()),
        "object_resource": RESOURCE_KEY,
        "created_at": "2026-01-01T00:00:00+00:00",
        "updated_at": "2026-01-02T00:00:00+00:00",
    }


async def test_relations_list_rejects_a_bare_array(httpserver: HTTPServer) -> None:
    """A bare array is not what this endpoint returns, and must not parse as an envelope.

    This pins the contract in the other direction: the SDK surfaces a parse error rather
    than silently handing back an empty page if the response shape ever changes again.
    """
    httpserver.expect_request(RELATIONS_PATH, method="GET").respond_with_json([_relation("parent")])
    permit = permit_with_key_scope(httpserver, ORG_ID, PROJECT_ID, ENV_ID)

    with pytest.raises(ValidationError, match="model_type"):
        await permit.api.resource_relations.list(RESOURCE_KEY)
    httpserver.check_assertions()
