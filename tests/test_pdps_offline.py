"""Offline tests for permit.api.pdps (PER-16337, PER-16737).

``refresh()`` and ``refresh_pdp()`` are called through the async and the blocking client, and
the tests check the request each puts on the wire (method, path, query string, headers and
JSON body) and what the response parses into. Every request is served by a local
``pytest_httpserver`` and the API context is pre-populated, so no API key and no
``/v2/api-key/scope`` lookup are needed.
"""

import asyncio
import inspect
from operator import attrgetter
from typing import Any, NamedTuple
from uuid import UUID

import pytest
from pydantic import ValidationError
from pytest_httpserver import HTTPServer

from permit import Permit
from permit.api.models import PDPDataRefreshResponse
from permit.api.pdps import PdpsApi
from permit.config import PermitConfig
from permit.exceptions import PermitApiError, PermitContextError, PermitNotFoundError
from permit.sync import Permit as SyncPermit
from tests.utils import (
    ENVIRONMENT,
    FORBIDDEN,
    JSON_HEADERS,
    NOT_FOUND,
    ORG,
    PROJECT,
    ApiError,
    Call,
    call,
    sent,
    sent_headers,
)

FLAVOURS = ["async", "sync"]
REFRESH = f"/v2/pdps/{PROJECT}/{ENVIRONMENT}/configs/refresh"
PDP_ID = "00000000-0000-4000-8000-000000000043"
REFRESH_PDP = f"/v2/pdps/{PROJECT}/{ENVIRONMENT}/configs/{PDP_ID}/refresh"

UPDATE_ID = "00000000-0000-4000-8000-000000000040"
PDP_IDS = ["00000000-0000-4000-8000-000000000041", "00000000-0000-4000-8000-000000000042"]


class Method(NamedTuple):
    """A refresh method: a call with no reason, its route, and the PDPs the API says it targets."""

    call: Call
    path: str
    pdp_ids: list[str]

    def answer(self) -> dict[str, Any]:
        return {"update_id": UPDATE_ID, "pdp_ids": self.pdp_ids}


METHODS = {
    # refresh() targets every PDP of the environment; refresh_pdp() the one it names.
    "refresh": Method(call("refresh"), REFRESH, PDP_IDS),
    "refresh_pdp": Method(call("refresh_pdp", PDP_ID), REFRESH_PDP, [PDP_ID]),
}
REFRESH_METHOD, REFRESH_PDP_METHOD = METHODS["refresh"], METHODS["refresh_pdp"]


class Case(NamedTuple):
    """One call, the refresh method it calls, and the JSON body it must send."""

    method: Method
    call: Call
    body: dict[str, Any]


CASES = {
    "refresh-no-reason": Case(REFRESH_METHOD, call("refresh"), {}),
    "refresh-reason": Case(
        REFRESH_METHOD, call("refresh", "nightly import"), {"reason": "nightly import"}
    ),
    "refresh-reason-keyword": Case(
        REFRESH_METHOD, call("refresh", reason="sync"), {"reason": "sync"}
    ),
    "refresh-reason-none": Case(REFRESH_METHOD, call("refresh", reason=None), {}),
    "refresh-reason-unicode": Case(
        REFRESH_METHOD, call("refresh", "réimport ✓"), {"reason": "réimport ✓"}
    ),
    "refresh-reason-512-characters": Case(
        REFRESH_METHOD, call("refresh", "r" * 512), {"reason": "r" * 512}
    ),
    "refresh_pdp-no-reason": Case(REFRESH_PDP_METHOD, call("refresh_pdp", PDP_ID), {}),
    "refresh_pdp-pdp-id-as-uuid": Case(REFRESH_PDP_METHOD, call("refresh_pdp", UUID(PDP_ID)), {}),
    "refresh_pdp-pdp-id-upper-case-uuid": Case(
        REFRESH_PDP_METHOD, call("refresh_pdp", UUID(PDP_ID.upper())), {}
    ),
    "refresh_pdp-reason": Case(
        REFRESH_PDP_METHOD,
        call("refresh_pdp", PDP_ID, "nightly import"),
        {"reason": "nightly import"},
    ),
    "refresh_pdp-reason-keyword": Case(
        REFRESH_PDP_METHOD, call("refresh_pdp", PDP_ID, reason="sync"), {"reason": "sync"}
    ),
    "refresh_pdp-reason-512-characters": Case(
        REFRESH_PDP_METHOD, call("refresh_pdp", PDP_ID, "r" * 512), {"reason": "r" * 512}
    ),
    "refresh_pdp-shard": Case(
        REFRESH_PDP_METHOD, call("refresh_pdp", PDP_ID, shard_id=0), {"shard_id": 0}
    ),
    "refresh_pdp-reason-and-shard": Case(
        REFRESH_PDP_METHOD,
        call("refresh_pdp", PDP_ID, "rebalance", shard_id=3),
        {"reason": "rebalance", "shard_id": 3},
    ),
    "refresh_pdp-nones": Case(
        REFRESH_PDP_METHOD, call("refresh_pdp", PDP_ID, reason=None, shard_id=None), {}
    ),
}


def invoke(config: PermitConfig, flavour: str, target: Call) -> object:
    """Call ``permit.api.pdps.<target.path>`` on the async or the blocking client."""
    permit = Permit(config) if flavour == "async" else SyncPermit(config)
    result = attrgetter(f"api.pdps.{target.path}")(permit)(*target.args, **target.kwargs)
    if flavour == "async":
        return asyncio.run(result)
    assert not inspect.isawaitable(result)
    return result


def test_every_public_method_is_tested() -> None:
    public = {
        name
        for name, value in vars(PdpsApi).items()
        if not name.startswith("_") and callable(value)
    }

    assert public == set(METHODS)


@pytest.mark.parametrize("flavour", FLAVOURS)
@pytest.mark.parametrize("case", CASES.values(), ids=CASES.keys())
def test_a_refresh_posts_the_reason_and_shard_to_its_route(
    httpserver: HTTPServer, config: PermitConfig, case: Case, flavour: str
) -> None:
    httpserver.expect_request(case.method.path, method="POST").respond_with_json(
        case.method.answer()
    )

    invoke(config, flavour, case.call)

    assert [sent(request) for request, _ in httpserver.log] == [
        {"method": "POST", "path": case.method.path, "query": [], "body": case.body}
    ]
    assert [sent_headers(request) for request, _ in httpserver.log] == [JSON_HEADERS]


@pytest.mark.parametrize("flavour", FLAVOURS)
@pytest.mark.parametrize("method", METHODS.values(), ids=METHODS.keys())
def test_a_refresh_returns_the_update_id_and_the_targeted_pdps(
    httpserver: HTTPServer, config: PermitConfig, method: Method, flavour: str
) -> None:
    httpserver.expect_request(method.path, method="POST").respond_with_json(method.answer())

    result = invoke(config, flavour, method.call)

    assert type(result) is PDPDataRefreshResponse
    assert result.update_id == UUID(UPDATE_ID)
    assert result.pdp_ids == [UUID(pdp_id) for pdp_id in method.pdp_ids]


@pytest.mark.parametrize("flavour", FLAVOURS)
@pytest.mark.parametrize("method", METHODS.values(), ids=METHODS.keys())
def test_a_refresh_goes_to_the_api_even_with_proxy_facts_via_pdp(
    *,
    httpserver: HTTPServer,
    pdp_server: HTTPServer,
    split_config: PermitConfig,
    method: Method,
    flavour: str,
) -> None:
    """The PDPs are refreshed by the Permit API, so the request never goes to a PDP."""
    split_config.proxy_facts_via_pdp = True
    httpserver.expect_request(method.path, method="POST").respond_with_json(method.answer())

    invoke(split_config, flavour, method.call)

    assert [sent(request)["path"] for request, _ in httpserver.log] == [method.path]
    assert [sent_headers(request) for request, _ in httpserver.log] == [JSON_HEADERS]
    assert pdp_server.log == []


API_ERRORS = {
    "refresh-read-only-key": (REFRESH_METHOD, FORBIDDEN),
    # The API answers with a plain detail, not a detailed error body.
    "refresh-no-pdp-configuration": (
        REFRESH_METHOD,
        ApiError(
            404, {"detail": "No PDP configurations found in this environment"}, PermitNotFoundError
        ),
    ),
    "refresh_pdp-read-only-key": (REFRESH_PDP_METHOD, FORBIDDEN),
    "refresh_pdp-no-such-pdp-configuration": (REFRESH_PDP_METHOD, NOT_FOUND),
}


@pytest.mark.parametrize("flavour", FLAVOURS)
@pytest.mark.parametrize(("method", "error"), API_ERRORS.values(), ids=API_ERRORS.keys())
def test_a_refresh_raises_the_matching_permit_api_error(
    httpserver: HTTPServer, config: PermitConfig, method: Method, error: ApiError, flavour: str
) -> None:
    httpserver.expect_request(method.path, method="POST").respond_with_json(
        error.body, status=error.status
    )

    with pytest.raises(PermitApiError) as raised:
        invoke(config, flavour, method.call)

    assert type(raised.value) is error.raises
    assert raised.value.status_code == error.status
    assert raised.value.details == error.body
    assert len(httpserver.log) == 1


@pytest.mark.parametrize("flavour", FLAVOURS)
@pytest.mark.parametrize(
    "target",
    [
        call("refresh", "r" * 513),
        call("refresh_pdp", PDP_ID, "r" * 513),
        call("refresh_pdp", PDP_ID, shard_id=-1),
    ],
    ids=[
        "refresh-reason-over-512-characters",
        "refresh_pdp-reason-over-512-characters",
        "refresh_pdp-negative-shard",
    ],
)
def test_a_refresh_rejects_an_invalid_refresh_before_sending(
    httpserver: HTTPServer, config: PermitConfig, target: Call, flavour: str
) -> None:
    with pytest.raises(ValidationError):
        invoke(config, flavour, target)

    assert httpserver.log == []


@pytest.mark.parametrize("flavour", FLAVOURS)
@pytest.mark.parametrize("method", METHODS.values(), ids=METHODS.keys())
def test_a_refresh_refuses_a_project_context_before_sending(
    httpserver: HTTPServer, config: PermitConfig, method: Method, flavour: str
) -> None:
    """A project-level key needs the SDK's API context set to an environment first."""
    config.api_context._save_api_key_accessible_scope(org=ORG, project=PROJECT)
    config.api_context.set_project_level_context(ORG, PROJECT)

    with pytest.raises(PermitContextError):
        invoke(config, flavour, method.call)

    assert httpserver.log == []
