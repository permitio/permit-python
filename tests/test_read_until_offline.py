"""The read retries the e2e tests use after a write: tests/utils.py's ``read_until``.

The API serves role reads from a replica that can trail a write (PER-21191), so a read right
after a write can answer 404 or the role as it was. Here a local ``httpserver`` answers the
SDK's ``roles.get`` with a planned list of answers, the last of which it repeats: a 404, a
stale role, the role as written, or another error. The helpers must read again past a 404
or a stale answer, raise any other error at once, and fail with what they waited for and
the last answer once their time is up. The timeouts are a fraction of a second.
"""

import json
from typing import Any

import pytest
from pytest_httpserver import HTTPServer
from werkzeug import Request, Response

from permit import Permit, RoleRead
from permit.config import PermitConfig
from permit.exceptions import PermitApiError
from permit.sync import Permit as SyncPermit
from tests.utils import (
    FORBIDDEN,
    NOT_FOUND,
    SCHEMA,
    ApiError,
    read_until,
    read_until_gone,
    read_until_gone_blocking,
)

ROLE_PATH = f"{SCHEMA}/roles/admin"
SHORT_TIMEOUT = 0.3


def role(name: str) -> dict[str, Any]:
    return {
        "key": "admin",
        "name": name,
        "id": "6a1b2c3d-0000-4000-8000-000000000106",
        "organization_id": "6a1b2c3d-0000-4000-8000-000000000001",
        "project_id": "6a1b2c3d-0000-4000-8000-000000000002",
        "environment_id": "6a1b2c3d-0000-4000-8000-000000000003",
        "created_at": "2026-01-02T03:04:05Z",
        "updated_at": "2026-01-02T03:04:05Z",
    }


Answer = dict[str, Any] | ApiError


def answer_with(httpserver: HTTPServer, answers: list[Answer]) -> list[Request]:
    """Answer the role's GET with each of ``answers`` in turn, then the last one again."""
    requests: list[Request] = []

    def handler(request: Request) -> Response:
        answer = answers[min(len(requests), len(answers) - 1)]
        requests.append(request)
        if isinstance(answer, ApiError):
            return Response(
                json.dumps(answer.body), status=answer.status, content_type="application/json"
            )
        return Response(json.dumps(answer), content_type="application/json")

    httpserver.expect_request(ROLE_PATH, method="GET").respond_with_handler(handler)
    return requests


def renamed(role_read: RoleRead) -> bool:
    return role_read.name == "New"


async def test_read_until_reads_again_past_a_404_and_a_stale_answer(
    httpserver: HTTPServer, config: PermitConfig
) -> None:
    requests = answer_with(httpserver, [NOT_FOUND, role("Old"), role("New")])

    async with Permit(config) as permit:
        answer = await read_until(lambda: permit.api.roles.get("admin"), renamed, "the rename")

    assert answer.name == "New"
    assert len(requests) == 3


async def test_read_until_returns_the_first_answer_that_matches_without_waiting(
    httpserver: HTTPServer, config: PermitConfig
) -> None:
    requests = answer_with(httpserver, [role("New")])

    async with Permit(config) as permit:
        await read_until(lambda: permit.api.roles.get("admin"), renamed, "the rename")

    assert len(requests) == 1


@pytest.mark.parametrize(
    ("answers", "last"),
    [([role("Old")], r"RoleRead\(.*name='Old'"), ([NOT_FOUND], r"a 404: Not found")],
    ids=["stale", "not found"],
)
async def test_read_until_fails_with_what_it_waited_for_and_the_last_answer(
    httpserver: HTTPServer, config: PermitConfig, answers: list[Answer], last: str
) -> None:
    requests = answer_with(httpserver, answers)

    async with Permit(config) as permit:
        with pytest.raises(
            pytest.fail.Exception, match=rf"^Waited 0\.3 s for the rename; .*{last}"
        ):
            await read_until(
                lambda: permit.api.roles.get("admin"), renamed, "the rename", timeout=SHORT_TIMEOUT
            )

    # It read more than once, and stopped at its deadline.
    assert len(requests) > 1


async def test_read_until_raises_any_other_error_at_once(
    httpserver: HTTPServer, config: PermitConfig
) -> None:
    requests = answer_with(httpserver, [FORBIDDEN, role("New")])

    async with Permit(config) as permit:
        with pytest.raises(FORBIDDEN.raises) as raised:
            await read_until(lambda: permit.api.roles.get("admin"), renamed, "the rename")

    assert raised.value.status_code == 403
    assert len(requests) == 1


async def test_read_until_gone_reads_again_while_the_object_is_still_found(
    httpserver: HTTPServer, config: PermitConfig
) -> None:
    requests = answer_with(httpserver, [role("Old"), role("Old"), NOT_FOUND])

    async with Permit(config) as permit:
        await read_until_gone(lambda: permit.api.roles.get("admin"), "the delete")

    assert len(requests) == 3


async def test_read_until_gone_fails_with_the_object_it_still_found(
    httpserver: HTTPServer, config: PermitConfig
) -> None:
    answer_with(httpserver, [role("Old")])

    async with Permit(config) as permit:
        with pytest.raises(
            pytest.fail.Exception, match=r"^Waited 0\.3 s for the delete; .*RoleRead\("
        ):
            await read_until_gone(
                lambda: permit.api.roles.get("admin"), "the delete", timeout=SHORT_TIMEOUT
            )


async def test_read_until_gone_raises_any_other_error_at_once(
    httpserver: HTTPServer, config: PermitConfig
) -> None:
    requests = answer_with(httpserver, [FORBIDDEN, NOT_FOUND])

    async with Permit(config) as permit:
        with pytest.raises(PermitApiError) as raised:
            await read_until_gone(lambda: permit.api.roles.get("admin"), "the delete")

    assert raised.value.status_code == 403
    assert len(requests) == 1


def test_read_until_gone_blocking_reads_again_while_the_object_is_still_found(
    httpserver: HTTPServer, config: PermitConfig
) -> None:
    requests = answer_with(httpserver, [role("Old"), NOT_FOUND])

    with SyncPermit(config) as permit:
        read_until_gone_blocking(lambda: permit.api.roles.get("admin"), "the delete")

    assert len(requests) == 2


def test_read_until_gone_blocking_raises_any_other_error_at_once(
    httpserver: HTTPServer, config: PermitConfig
) -> None:
    requests = answer_with(httpserver, [FORBIDDEN, NOT_FOUND])

    with SyncPermit(config) as permit, pytest.raises(PermitApiError) as raised:
        read_until_gone_blocking(lambda: permit.api.roles.get("admin"), "the delete")

    assert raised.value.status_code == 403
    assert len(requests) == 1


def test_read_until_gone_blocking_fails_once_its_time_is_up(
    httpserver: HTTPServer, config: PermitConfig
) -> None:
    answer_with(httpserver, [role("Old")])

    with (
        SyncPermit(config) as permit,
        pytest.raises(pytest.fail.Exception, match=r"^Waited 0\.3 s for the delete; "),
    ):
        read_until_gone_blocking(
            lambda: permit.api.roles.get("admin"), "the delete", timeout=SHORT_TIMEOUT
        )
