"""Offline wire tests for permit.api.projects and permit.api.environments (PER-16177, PER-16737).

Every public method is called through the async and the blocking client, each closed once
the call returns, with an API key of the narrowest level the method accepts. The test checks
the request it puts on the wire (method, path, query string, headers and JSON body), what
the response parses into, that the API's error response raises the matching
``PermitApiError``, and that a key one level narrower is refused before anything is sent.
Every request is served by a local ``pytest_httpserver`` and the API context is
pre-populated, so no API key and no ``/v2/api-key/scope`` lookup are needed.
"""

import re
from typing import Any, NamedTuple

import pytest
from pydantic import BaseModel
from pytest_httpserver import HTTPServer

from permit.api.context import API_ACCESS_LEVELS, ApiKeyAccessLevel
from permit.api.environments import EnvironmentsApi
from permit.api.models import (
    APIKeyRead,
    EnvironmentRead,
    EnvironmentStats,
    ErrorCode,
    ErrorDetails,
    ProjectCreate,
    ProjectRead,
    TaskResultEnvironmentRead,
    TaskStatus,
)
from permit.api.projects import ProjectsApi
from permit.config import PermitConfig
from permit.exceptions import PermitApiError, PermitContextError
from tests.utils import (
    DUPLICATE,
    FORBIDDEN,
    JSON_HEADERS,
    NOT_FOUND,
    ORG,
    PROJECT,
    ApiError,
    Call,
    call,
    invoke,
    offline_config,
    sent,
    sent_headers,
)

FLAVOURS = ["async", "sync"]
ORGANIZATION_KEY = ApiKeyAccessLevel.ORGANIZATION_LEVEL_API_KEY
PROJECT_KEY = ApiKeyAccessLevel.PROJECT_LEVEL_API_KEY
ENVIRONMENT_KEY = ApiKeyAccessLevel.ENVIRONMENT_LEVEL_API_KEY


class Case(NamedTuple):
    """One method call, the request it must send, and what it returns.

    ``call`` is the method's dotted path under ``permit.api``, and ``key`` the narrowest API
    key level the method accepts. ``response`` is the JSON the server answers with, or None
    for an empty 204; ``model`` is what it parses into (each item's, for a list), or None
    when the method returns nothing. ``error`` is the API error the error test answers with.
    """

    call: Call
    key: ApiKeyAccessLevel
    method: str
    path: str
    query: list[tuple[str, str]]
    body: Any
    response: Any
    model: type[BaseModel] | None
    error: ApiError


TIMESTAMP = "2026-01-01T00:00:00+00:00"
ORGANIZATION_ID = "6a1b2c3d-0000-4000-8000-000000000001"
PROJECT_ID = "6a1b2c3d-0000-4000-8000-000000000002"
ENVIRONMENT_ID = "6a1b2c3d-0000-4000-8000-000000000003"
DEFAULT_PAGE = [("page", "1"), ("per_page", "100")]
SECOND_PAGE = [("page", "2"), ("per_page", "10")]

PROJECTS = "/v2/projects"
ENVS = f"{PROJECTS}/web/envs"

PROJECT_READ = {
    "key": "web",
    "name": "Web",
    "id": PROJECT_ID,
    "organization_id": ORGANIZATION_ID,
    "created_at": TIMESTAMP,
    "updated_at": TIMESTAMP,
}
ENVIRONMENT_READ = {
    "key": "dev",
    "name": "Development",
    "id": ENVIRONMENT_ID,
    "organization_id": ORGANIZATION_ID,
    "project_id": PROJECT_ID,
    "created_at": TIMESTAMP,
    "updated_at": TIMESTAMP,
}
# What the API answers a get or a list of environments with: an environment and its email
# configuration.
ENVIRONMENT_WITH_EMAIL_CONFIG = {
    **ENVIRONMENT_READ,
    "email_configuration": "6a1b2c3d-0000-4000-8000-000000000080",
}
ENVIRONMENT_STATS = {
    **ENVIRONMENT_READ,
    "pdp_configs": [
        {
            "id": "6a1b2c3d-0000-4000-8000-000000000060",
            "organization_id": ORGANIZATION_ID,
            "project_id": PROJECT_ID,
            "environment_id": ENVIRONMENT_ID,
            "client_secret": "test-client-secret",
        }
    ],
    "stats": {
        "roles": 2,
        "users": 3,
        "policies": 4,
        "resources": 1,
        "tenants": 1,
        "has_decision_logs": True,
        "members": [],
        "mau": 3,
    },
}
API_KEY = {
    "id": "6a1b2c3d-0000-4000-8000-000000000070",
    "organization_id": ORGANIZATION_ID,
    "project_id": PROJECT_ID,
    "environment_id": ENVIRONMENT_ID,
    "owner_type": "pdp_config",
    "secret": "test-api-key-secret",
    "created_at": TIMESTAMP,
}
COPY = {"target_env": {"existing": "staging"}, "conflict_strategy": "overwrite"}
COPY_TO_NEW = {"target_env": {"new": {"key": "staging", "name": "Staging"}}}
TASK_ID = "6a1b2c3d-0000-4000-8000-000000000090"
COPY_TASK = f"{ENVS}/dev/copy/async"
COPY_RESULT = f"{COPY_TASK}/{TASK_ID}/result"
# What the API answers a copy task's start or poll with, at each stage of the copy.
TASK_PROCESSING = {"task_id": TASK_ID, "status": "processing"}
TASK_SUCCEEDED = {
    "task_id": TASK_ID,
    "status": "success",
    "result": {**ENVIRONMENT_READ, "key": "staging", "name": "Staging"},
}
TASK_FAILED = {
    "task_id": TASK_ID,
    "status": "failure",
    "error": {
        "id": "6a1b2c3d0000400080000000000000ef",
        "title": "Conflict",
        "error_code": "DUPLICATE_ENTITY",
        "message": "Role 'admin' already exists in the target environment.",
    },
}

CASES = {
    # projects
    "projects.list": Case(
        call=call("projects.list"),
        key=ENVIRONMENT_KEY,
        method="GET",
        path=PROJECTS,
        query=DEFAULT_PAGE,
        body=None,
        response=[PROJECT_READ],
        model=ProjectRead,
        error=FORBIDDEN,
    ),
    "projects.list-page": Case(
        call=call("projects.list", page=2, per_page=10),
        key=ENVIRONMENT_KEY,
        method="GET",
        path=PROJECTS,
        query=SECOND_PAGE,
        body=None,
        response=[],
        model=ProjectRead,
        error=FORBIDDEN,
    ),
    "projects.get": Case(
        call=call("projects.get", "web"),
        key=ENVIRONMENT_KEY,
        method="GET",
        path=f"{PROJECTS}/web",
        query=[],
        body=None,
        response=PROJECT_READ,
        model=ProjectRead,
        error=NOT_FOUND,
    ),
    "projects.get_by_key": Case(
        call=call("projects.get_by_key", "web"),
        key=ENVIRONMENT_KEY,
        method="GET",
        path=f"{PROJECTS}/web",
        query=[],
        body=None,
        response=PROJECT_READ,
        model=ProjectRead,
        error=NOT_FOUND,
    ),
    "projects.get_by_id": Case(
        call=call("projects.get_by_id", PROJECT_ID),
        key=ENVIRONMENT_KEY,
        method="GET",
        path=f"{PROJECTS}/{PROJECT_ID}",
        query=[],
        body=None,
        response=PROJECT_READ,
        model=ProjectRead,
        error=NOT_FOUND,
    ),
    # The default initial environments are left for the API to create, not sent.
    "projects.create": Case(
        call=call("projects.create", {"key": "web", "name": "Web"}),
        key=ORGANIZATION_KEY,
        method="POST",
        path=PROJECTS,
        query=[],
        body={"key": "web", "name": "Web"},
        response=PROJECT_READ,
        model=ProjectRead,
        error=DUPLICATE,
    ),
    "projects.create-without-environments": Case(
        call=call("projects.create", ProjectCreate(key="web", name="Web", initial_environments=[])),
        key=ORGANIZATION_KEY,
        method="POST",
        path=PROJECTS,
        query=[],
        body={"key": "web", "name": "Web", "initial_environments": []},
        response=PROJECT_READ,
        model=ProjectRead,
        error=DUPLICATE,
    ),
    "projects.update": Case(
        call=call("projects.update", "web", {"description": "The storefront", "settings": None}),
        key=PROJECT_KEY,
        method="PATCH",
        path=f"{PROJECTS}/web",
        query=[],
        body={"description": "The storefront", "settings": None},
        response={**PROJECT_READ, "description": "The storefront"},
        model=ProjectRead,
        error=NOT_FOUND,
    ),
    "projects.delete": Case(
        call=call("projects.delete", "web"),
        key=PROJECT_KEY,
        method="DELETE",
        path=f"{PROJECTS}/web",
        query=[],
        body=None,
        response=None,
        model=None,
        error=NOT_FOUND,
    ),
    # environments
    "environments.list": Case(
        call=call("environments.list", "web"),
        key=ENVIRONMENT_KEY,
        method="GET",
        path=ENVS,
        query=DEFAULT_PAGE,
        body=None,
        response=[ENVIRONMENT_WITH_EMAIL_CONFIG],
        model=EnvironmentRead,
        error=NOT_FOUND,
    ),
    "environments.list-page": Case(
        call=call("environments.list", "web", page=2, per_page=10),
        key=ENVIRONMENT_KEY,
        method="GET",
        path=ENVS,
        query=SECOND_PAGE,
        body=None,
        response=[],
        model=EnvironmentRead,
        error=NOT_FOUND,
    ),
    "environments.get": Case(
        call=call("environments.get", "web", "dev"),
        key=ENVIRONMENT_KEY,
        method="GET",
        path=f"{ENVS}/dev",
        query=[],
        body=None,
        response=ENVIRONMENT_WITH_EMAIL_CONFIG,
        model=EnvironmentRead,
        error=NOT_FOUND,
    ),
    "environments.get_by_key": Case(
        call=call("environments.get_by_key", "web", "dev"),
        key=ENVIRONMENT_KEY,
        method="GET",
        path=f"{ENVS}/dev",
        query=[],
        body=None,
        response=ENVIRONMENT_WITH_EMAIL_CONFIG,
        model=EnvironmentRead,
        error=NOT_FOUND,
    ),
    "environments.get_by_id": Case(
        call=call("environments.get_by_id", PROJECT_ID, ENVIRONMENT_ID),
        key=ENVIRONMENT_KEY,
        method="GET",
        path=f"{PROJECTS}/{PROJECT_ID}/envs/{ENVIRONMENT_ID}",
        query=[],
        body=None,
        response=ENVIRONMENT_WITH_EMAIL_CONFIG,
        model=EnvironmentRead,
        error=NOT_FOUND,
    ),
    "environments.get_stats": Case(
        call=call("environments.get_stats", "web", "dev"),
        key=ENVIRONMENT_KEY,
        method="GET",
        path=f"{ENVS}/dev/stats",
        query=[],
        body=None,
        response=ENVIRONMENT_STATS,
        model=EnvironmentStats,
        error=NOT_FOUND,
    ),
    "environments.get_api_key": Case(
        call=call("environments.get_api_key", "web", "dev"),
        key=ENVIRONMENT_KEY,
        method="GET",
        path="/v2/api-key/web/dev",
        query=[],
        body=None,
        response=API_KEY,
        model=APIKeyRead,
        error=NOT_FOUND,
    ),
    "environments.create": Case(
        call=call("environments.create", "web", {"key": "staging", "name": "Staging"}),
        key=PROJECT_KEY,
        method="POST",
        path=ENVS,
        query=[],
        body={"key": "staging", "name": "Staging"},
        response={**ENVIRONMENT_READ, "key": "staging", "name": "Staging"},
        model=EnvironmentRead,
        error=DUPLICATE,
    ),
    "environments.update": Case(
        call=call("environments.update", "web", "dev", {"name": "Dev", "description": None}),
        key=ENVIRONMENT_KEY,
        method="PATCH",
        path=f"{ENVS}/dev",
        query=[],
        body={"name": "Dev", "description": None},
        response={**ENVIRONMENT_READ, "name": "Dev"},
        model=EnvironmentRead,
        error=NOT_FOUND,
    ),
    "environments.copy": Case(
        call=call("environments.copy", "web", "dev", COPY),
        key=PROJECT_KEY,
        method="POST",
        path=f"{ENVS}/dev/copy",
        query=[],
        body=COPY,
        response={**ENVIRONMENT_READ, "key": "staging", "name": "Staging"},
        model=EnvironmentRead,
        error=DUPLICATE,
    ),
    # The copy task is started and polled with the key copy() needs (PER-11413): the API
    # checks the copy's permissions again on every poll.
    "environments.copy_async": Case(
        call=call("environments.copy_async", "web", "dev", COPY),
        key=PROJECT_KEY,
        method="POST",
        path=COPY_TASK,
        query=[],
        body=COPY,
        response=TASK_PROCESSING,
        model=TaskResultEnvironmentRead,
        error=FORBIDDEN,
    ),
    "environments.copy_async-new-environment-and-wait": Case(
        call=call("environments.copy_async", "web", "dev", COPY_TO_NEW, wait=30),
        key=PROJECT_KEY,
        method="POST",
        path=COPY_TASK,
        query=[("wait", "30.0")],
        body=COPY_TO_NEW,
        response=TASK_SUCCEEDED,
        model=TaskResultEnvironmentRead,
        error=DUPLICATE,
    ),
    "environments.get_copy_result": Case(
        call=call("environments.get_copy_result", "web", "dev", TASK_ID),
        key=PROJECT_KEY,
        method="GET",
        path=COPY_RESULT,
        query=[],
        body=None,
        response=TASK_SUCCEEDED,
        model=TaskResultEnvironmentRead,
        error=NOT_FOUND,
    ),
    "environments.get_copy_result-wait": Case(
        call=call("environments.get_copy_result", "web", "dev", TASK_ID, wait=0.5),
        key=PROJECT_KEY,
        method="GET",
        path=COPY_RESULT,
        query=[("wait", "0.5")],
        body=None,
        response=TASK_FAILED,
        model=TaskResultEnvironmentRead,
        error=NOT_FOUND,
    ),
    # 0, the least wait, is sent: the API then answers at once, as with no wait.
    "environments.get_copy_result-zero-wait": Case(
        call=call("environments.get_copy_result", "web", "dev", TASK_ID, wait=0),
        key=PROJECT_KEY,
        method="GET",
        path=COPY_RESULT,
        query=[("wait", "0.0")],
        body=None,
        response=TASK_PROCESSING,
        model=TaskResultEnvironmentRead,
        error=NOT_FOUND,
    ),
    "environments.delete": Case(
        call=call("environments.delete", "web", "dev"),
        key=ENVIRONMENT_KEY,
        method="DELETE",
        path=f"{ENVS}/dev",
        query=[],
        body=None,
        response=None,
        model=None,
        error=NOT_FOUND,
    ),
}

# The cases of the methods an environment-level key cannot call.
WIDER_KEY_CASES = {name: case for name, case in CASES.items() if case.key != ENVIRONMENT_KEY}


def scoped_config(base_url: str, key: ApiKeyAccessLevel) -> PermitConfig:
    """An offline config whose API key and SDK context are at ``key``'s level.

    ``offline_config()`` gives an environment-level key in an environment context.
    """
    config = offline_config(base_url)
    context = config.api_context
    if key is ORGANIZATION_KEY:
        context._save_api_key_accessible_scope(org=ORG)
        context.set_organization_level_context(ORG)
    elif key is PROJECT_KEY:
        context._save_api_key_accessible_scope(org=ORG, project=PROJECT)
        context.set_project_level_context(ORG, PROJECT)
    return config


def public_methods(prefix: str, api: type) -> set[str]:
    return {
        f"{prefix}.{name}"
        for name, value in vars(api).items()
        if not name.startswith("_") and callable(value)
    }


def test_every_public_method_has_a_case() -> None:
    public = public_methods("projects", ProjectsApi) | public_methods(
        "environments", EnvironmentsApi
    )

    assert {case.call.path for case in CASES.values()} == public
    assert len(public) == 19


@pytest.mark.parametrize("flavour", FLAVOURS)
@pytest.mark.parametrize("case", CASES.values(), ids=CASES.keys())
def test_request_and_response(httpserver: HTTPServer, case: Case, flavour: str) -> None:
    config = scoped_config(httpserver.url_for("").rstrip("/"), case.key)
    handler = httpserver.expect_request(case.path, method=case.method)
    if case.response is None:
        handler.respond_with_data("", status=204)
    else:
        handler.respond_with_json(case.response)

    result = invoke(config, flavour, case.call)

    assert [sent(request) for request, _ in httpserver.log] == [
        {"method": case.method, "path": case.path, "query": case.query, "body": case.body}
    ]
    assert [sent_headers(request) for request, _ in httpserver.log] == [JSON_HEADERS]
    if case.model is None:
        assert result is None
    elif isinstance(case.response, list):
        assert isinstance(result, list)
        assert [type(item) for item in result] == [case.model] * len(case.response)
        assert result == [case.model.model_validate(item) for item in case.response]
    else:
        assert type(result) is case.model
        assert result == case.model.model_validate(case.response)


@pytest.mark.parametrize("flavour", FLAVOURS)
@pytest.mark.parametrize("case", CASES.values(), ids=CASES.keys())
def test_an_api_error_raises_the_matching_permit_api_error(
    httpserver: HTTPServer, case: Case, flavour: str
) -> None:
    config = scoped_config(httpserver.url_for("").rstrip("/"), case.key)
    httpserver.expect_request(case.path, method=case.method).respond_with_json(
        case.error.body, status=case.error.status
    )

    with pytest.raises(PermitApiError) as raised:
        invoke(config, flavour, case.call)

    assert type(raised.value) is case.error.raises
    assert raised.value.status_code == case.error.status
    assert raised.value.details == case.error.body
    assert len(httpserver.log) == 1


@pytest.mark.parametrize("flavour", FLAVOURS)
@pytest.mark.parametrize("case", WIDER_KEY_CASES.values(), ids=WIDER_KEY_CASES.keys())
def test_a_narrower_api_key_is_refused_before_sending(
    httpserver: HTTPServer, case: Case, flavour: str
) -> None:
    narrower = API_ACCESS_LEVELS[API_ACCESS_LEVELS.index(case.key) + 1]
    config = scoped_config(httpserver.url_for("").rstrip("/"), narrower)

    with pytest.raises(PermitContextError, match=re.escape(f"access level: {case.key}")):
        invoke(config, flavour, case.call)

    assert httpserver.log == []


# --- copy tasks ------------------------------------------------------------------------


def project_config(base_url: str) -> PermitConfig:
    return scoped_config(base_url, PROJECT_KEY)


@pytest.mark.parametrize("flavour", FLAVOURS)
def test_copy_async_reads_the_202_the_api_answers_a_started_copy_with(
    httpserver: HTTPServer, flavour: str
) -> None:
    httpserver.expect_request(COPY_TASK, method="POST").respond_with_json(
        TASK_PROCESSING, status=202
    )

    task = invoke(
        project_config(httpserver.url_for("").rstrip("/")),
        flavour,
        call("environments.copy_async", "web", "dev", COPY),
    )

    assert type(task) is TaskResultEnvironmentRead
    assert task.task_id == TASK_ID
    assert task.status is TaskStatus.processing
    assert task.result is None
    assert task.error is None


@pytest.mark.parametrize("flavour", FLAVOURS)
def test_get_copy_result_returns_the_copied_environment_once_the_copy_succeeded(
    httpserver: HTTPServer, flavour: str
) -> None:
    httpserver.expect_request(COPY_RESULT, method="GET").respond_with_json(TASK_SUCCEEDED)

    task = invoke(
        project_config(httpserver.url_for("").rstrip("/")),
        flavour,
        call("environments.get_copy_result", "web", "dev", TASK_ID),
    )

    assert type(task) is TaskResultEnvironmentRead
    assert task.status is TaskStatus.success
    assert type(task.result) is EnvironmentRead
    assert (task.result.key, task.result.name) == ("staging", "Staging")
    assert task.error is None


@pytest.mark.parametrize("flavour", FLAVOURS)
def test_get_copy_result_returns_a_failed_copy_with_its_error_rather_than_raising(
    httpserver: HTTPServer, flavour: str
) -> None:
    """The poll succeeds; the copy it reports on failed, so its error is in the result."""
    httpserver.expect_request(COPY_RESULT, method="GET").respond_with_json(TASK_FAILED)

    task = invoke(
        project_config(httpserver.url_for("").rstrip("/")),
        flavour,
        call("environments.get_copy_result", "web", "dev", TASK_ID),
    )

    assert type(task) is TaskResultEnvironmentRead
    assert task.status is TaskStatus.failure
    assert task.result is None
    assert type(task.error) is ErrorDetails
    assert task.error.error_code is ErrorCode.DUPLICATE_ENTITY
    assert task.error.message == "Role 'admin' already exists in the target environment."


@pytest.mark.parametrize("flavour", FLAVOURS)
def test_get_copy_result_keeps_fields_the_sdk_does_not_know(
    httpserver: HTTPServer, flavour: str
) -> None:
    httpserver.expect_request(COPY_RESULT, method="GET").respond_with_json(
        {**TASK_PROCESSING, "progress": 0.4}
    )

    task = invoke(
        project_config(httpserver.url_for("").rstrip("/")),
        flavour,
        call("environments.get_copy_result", "web", "dev", TASK_ID),
    )

    assert type(task) is TaskResultEnvironmentRead
    assert task.status is TaskStatus.processing
    assert task.model_dump()["progress"] == 0.4


@pytest.mark.parametrize("flavour", FLAVOURS)
@pytest.mark.parametrize(
    "wait",
    [-1, -0.5, float("inf"), float("-inf"), float("nan")],
    ids=["negative", "negative-fraction", "infinity", "negative-infinity", "nan"],
)
@pytest.mark.parametrize("method", ["environments.copy_async", "environments.get_copy_result"])
def test_a_wait_that_is_negative_or_not_finite_is_refused_before_sending(
    httpserver: HTTPServer, method: str, wait: float, flavour: str
) -> None:
    """Each is a float pydantic accepts but no wait, and no query can hold inf or nan."""
    argument = COPY if method == "environments.copy_async" else TASK_ID
    target = call(method, "web", "dev", argument, wait=wait)

    with pytest.raises(ValueError, match="wait must be a finite number of seconds") as raised:
        invoke(project_config(httpserver.url_for("").rstrip("/")), flavour, target)

    assert type(raised.value) is ValueError
    assert repr(wait) in str(raised.value)
    assert httpserver.log == []


@pytest.mark.parametrize("flavour", FLAVOURS)
@pytest.mark.parametrize(
    "target",
    [
        call("environments.copy_async", "web", "dev", COPY),
        call("environments.get_copy_result", "web", "dev", TASK_ID),
    ],
    ids=["copy_async", "get_copy_result"],
)
def test_a_copy_task_call_goes_to_the_api_even_with_proxy_facts_via_pdp(
    httpserver: HTTPServer, httpserver_ipv4: HTTPServer, target: Call, flavour: str
) -> None:
    config = project_config(httpserver.url_for("").rstrip("/"))
    config.pdp = httpserver_ipv4.url_for("").rstrip("/")
    config.proxy_facts_via_pdp = True
    httpserver.expect_request(COPY_TASK, method="POST").respond_with_json(TASK_PROCESSING)
    httpserver.expect_request(COPY_RESULT, method="GET").respond_with_json(TASK_PROCESSING)

    invoke(config, flavour, target)

    assert len(httpserver.log) == 1
    assert [sent_headers(request) for request, _ in httpserver.log] == [JSON_HEADERS]
    assert httpserver_ipv4.log == []
