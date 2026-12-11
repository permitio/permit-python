"""Offline tests for a 404 or 409 whose body is a plain ``{"detail": "<text>"}`` (PER-20732).

The API answers most 404s and 409s with a detailed error body (``ErrorDetails``), which
raises ``PermitNotFoundError`` or ``PermitAlreadyExistsError``. Some of its routes answer
with FastAPI's plain ``{"detail": "<text>"}`` instead, which used to raise the base
``PermitApiError``, so code that caught ``PermitNotFoundError`` to mean "it doesn't exist"
missed them. Such a body now raises the typed error too, with its ``content`` built from the
response. A 404 or 409 with any other body, and any other status, raise what they did before.
So does a 404 whose body is exactly ``{"detail": "Not Found"}``: FastAPI's default 404 body,
which an unknown route gets, as from a wrong URL, and so does a route that answers 404 without
a message. It does not tell a missing object from a wrong URL.

Each call goes through the async and the blocking client, each closed once the call returns.
Every request is served by a local ``pytest_httpserver`` and the API context is
pre-populated, so no API key and no ``/v2/api-key/scope`` lookup are needed.
"""

from typing import Any, NamedTuple

import pytest
from pytest_httpserver import HTTPServer

from permit.config import PermitConfig
from permit.exceptions import (
    DEFAULT_SUPPORT_LINK,
    PermitAlreadyExistsError,
    PermitApiDetailedError,
    PermitApiError,
    PermitNotFoundError,
)
from permit.utils.sdk_logger import REDACTED
from tests.utils import FACTS, call, error_details, invoke, offline_config

FLAVOURS = ["async", "sync"]
USER_PATH = f"{FACTS}/users/alice"
GET_USER = call("users.get", "alice")
# The API sends its request ID in this header, on its error responses.
REQUEST_ID = {"X-Request-ID": "718ce5738cf848d48845a99a192627a7"}
# A made-up key. The underscore within its first 20 characters after `permit_key_` keeps it
# from matching the gitleaks rule for real keys.
API_KEY = "permit_key_plain_detail_0123456789abcdef"


class Status(NamedTuple):
    """A status whose plain-detail body raises a typed error, and what that error holds."""

    code: int
    raises: type[PermitApiDetailedError]
    error_code: str
    reason: str
    detail: str


STATUSES = {
    "404": Status(404, PermitNotFoundError, "NOT_FOUND", "Not Found", "Task not found"),
    "409": Status(
        409, PermitAlreadyExistsError, "DUPLICATE_ENTITY", "Conflict", "Environment exists"
    ),
}


def raise_for(
    httpserver: HTTPServer,
    config: PermitConfig,
    flavour: str,
    *,
    status: int,
    body: object,
    headers: dict[str, str] | None = None,
) -> PermitApiError:
    """Answer ``users.get`` with the JSON ``body`` and ``status``; return the error it raises."""
    httpserver.expect_request(USER_PATH, method="GET").respond_with_json(
        body, status=status, headers=headers
    )
    return raised_by_get_user(httpserver, config, flavour)


def raised_by_get_user(
    httpserver: HTTPServer, config: PermitConfig, flavour: str
) -> PermitApiError:
    with pytest.raises(PermitApiError) as raised:
        invoke(config, flavour, GET_USER)
    assert len(httpserver.log) == 1
    return raised.value


@pytest.mark.parametrize("flavour", FLAVOURS)
@pytest.mark.parametrize("status", STATUSES.values(), ids=STATUSES.keys())
def test_a_detailed_body_raises_the_typed_error_as_before(
    httpserver: HTTPServer, config: PermitConfig, status: Status, flavour: str
) -> None:
    body = error_details(status.error_code, "From the body")

    error = raise_for(
        httpserver, config, flavour, status=status.code, body=body, headers=REQUEST_ID
    )

    assert type(error) is status.raises
    assert isinstance(error, PermitApiDetailedError)  # narrows the type for the fields
    assert error.code == status.error_code
    assert error.title == "From the body"
    assert error.explanation == "From the body."
    # The body's id, not the header's.
    assert error.id == body["id"]
    assert error.support_link == body["support_link"]
    assert error.details == body


@pytest.mark.parametrize("flavour", FLAVOURS)
@pytest.mark.parametrize("status", STATUSES.values(), ids=STATUSES.keys())
def test_a_plain_string_detail_raises_the_typed_error(
    httpserver: HTTPServer, config: PermitConfig, status: Status, flavour: str
) -> None:
    body = {"detail": status.detail}

    error = raise_for(
        httpserver, config, flavour, status=status.code, body=body, headers=REQUEST_ID
    )

    assert type(error) is status.raises
    # So `except PermitApiError` and `except PermitApiDetailedError` still catch it.
    assert isinstance(error, PermitApiError)
    assert isinstance(error, PermitApiDetailedError)
    assert error.status_code == status.code
    assert error.code == status.error_code
    assert error.title == status.reason
    assert error.explanation == status.detail
    assert error.id == REQUEST_ID["X-Request-ID"]
    assert error.support_link == DEFAULT_SUPPORT_LINK
    assert error.additional_info is None
    # The body the API sent, not the content built from it.
    assert error.details == body
    assert str(error) == (
        f"{status.reason} ({status.error_code})\n"
        f"{status.detail}\n"
        f"For more information: {DEFAULT_SUPPORT_LINK} "
        f"(Request ID: {REQUEST_ID['X-Request-ID']})"
    )
    # Not chained to the failed parse of the body as a detailed error.
    assert error.__cause__ is None
    assert error.__context__ is None


@pytest.mark.parametrize("flavour", FLAVOURS)
@pytest.mark.parametrize("status", STATUSES.values(), ids=STATUSES.keys())
def test_a_plain_detail_without_a_request_id_header_has_an_empty_id(
    httpserver: HTTPServer, config: PermitConfig, status: Status, flavour: str
) -> None:
    error = raise_for(
        httpserver, config, flavour, status=status.code, body={"detail": status.detail}
    )

    assert type(error) is status.raises
    assert isinstance(error, PermitApiDetailedError)  # narrows the type for `.id`
    assert error.id == ""
    # No empty "(Request ID: )" clause.
    assert str(error).endswith(f"\nFor more information: {DEFAULT_SUPPORT_LINK}")


DEFAULT_404_BODY = {"detail": "Not Found"}


@pytest.mark.parametrize("flavour", FLAVOURS)
def test_fastapis_default_404_body_raises_the_base_error(
    httpserver: HTTPServer, config: PermitConfig, flavour: str
) -> None:
    """The body an unknown route gets, as from a wrong URL, and a 404 without a message."""
    error = raise_for(
        httpserver, config, flavour, status=404, body=DEFAULT_404_BODY, headers=REQUEST_ID
    )

    assert type(error) is PermitApiError
    assert not isinstance(error, PermitNotFoundError)
    assert error.details == DEFAULT_404_BODY
    assert str(error) == "404 API Error: {'detail': 'Not Found'}"


class NearMiss(NamedTuple):
    """A body like FastAPI's default 404 body, its status, and the error it raises."""

    status: int
    body: dict[str, Any]
    raises: type[PermitApiDetailedError]


# Only the exact default body is left alone: any other text, or another key with it, is the
# API's own answer, and so is the same body with a 409, which no unknown route gets.
NEAR_MISSES = {
    "other-case": NearMiss(404, {"detail": "Not found"}, PermitNotFoundError),
    "another-key": NearMiss(404, {**DEFAULT_404_BODY, "path": "/v2/x"}, PermitNotFoundError),
    "409": NearMiss(409, DEFAULT_404_BODY, PermitAlreadyExistsError),
}


@pytest.mark.parametrize("flavour", FLAVOURS)
@pytest.mark.parametrize("near_miss", NEAR_MISSES.values(), ids=NEAR_MISSES.keys())
def test_a_body_close_to_fastapis_default_404_body_raises_the_typed_error(
    httpserver: HTTPServer, config: PermitConfig, near_miss: NearMiss, flavour: str
) -> None:
    error = raise_for(
        httpserver,
        config,
        flavour,
        status=near_miss.status,
        body=near_miss.body,
        headers=REQUEST_ID,
    )

    assert type(error) is near_miss.raises
    assert isinstance(error, PermitApiDetailedError)  # narrows the type for `.explanation`
    assert error.explanation == near_miss.body["detail"]
    assert error.details == near_miss.body


NOT_PLAIN_DETAIL: dict[str, Any] = {
    "detail-list": {"detail": [{"loc": ["path", "task_id"], "msg": "missing", "type": "x"}]},
    "detail-object": {"detail": {"message": "Task not found"}},
    "detail-null": {"detail": None},
    "no-detail": {"message": "Task not found"},
    "json-string": "Task not found",
    "json-list": [{"detail": "Task not found"}],
}


@pytest.mark.parametrize("flavour", FLAVOURS)
@pytest.mark.parametrize("body", NOT_PLAIN_DETAIL.values(), ids=NOT_PLAIN_DETAIL.keys())
@pytest.mark.parametrize("status", STATUSES.values(), ids=STATUSES.keys())
def test_a_json_body_without_a_string_detail_raises_the_base_error(
    httpserver: HTTPServer, config: PermitConfig, status: Status, body: object, flavour: str
) -> None:
    error = raise_for(
        httpserver, config, flavour, status=status.code, body=body, headers=REQUEST_ID
    )

    assert type(error) is PermitApiError
    assert error.status_code == status.code
    assert error.details == body


class Answer(NamedTuple):
    """A response body and its Content-Type."""

    text: str
    content_type: str


# A proxy's page, such as one from a wrong base URL, and a body labelled JSON that is not.
NOT_JSON = {
    "html": Answer("<html><body><h1>404 Not Found</h1></body></html>", "text/html"),
    "truncated-json": Answer('{"detail": "Task not', "application/json"),
}


@pytest.mark.parametrize("flavour", FLAVOURS)
@pytest.mark.parametrize("answer", NOT_JSON.values(), ids=NOT_JSON.keys())
@pytest.mark.parametrize("status", STATUSES.values(), ids=STATUSES.keys())
def test_a_body_that_is_not_json_raises_the_base_error(
    httpserver: HTTPServer, config: PermitConfig, status: Status, answer: Answer, flavour: str
) -> None:
    httpserver.expect_request(USER_PATH, method="GET").respond_with_data(
        answer.text, status=status.code, headers=REQUEST_ID, content_type=answer.content_type
    )

    error = raised_by_get_user(httpserver, config, flavour)

    assert type(error) is PermitApiError
    assert error.status_code == status.code
    assert error.details == {"details": answer.text}


# No 429: conftest.py makes every request retry it, with backoff, for the whole session.
OTHER_STATUSES = [400, 401, 403, 405, 422, 500]


@pytest.mark.parametrize("flavour", FLAVOURS)
@pytest.mark.parametrize("status", OTHER_STATUSES)
def test_a_plain_string_detail_with_another_status_raises_the_base_error(
    httpserver: HTTPServer, config: PermitConfig, status: int, flavour: str
) -> None:
    body = {"detail": "Task not found"}

    error = raise_for(httpserver, config, flavour, status=status, body=body, headers=REQUEST_ID)

    assert type(error) is PermitApiError
    assert error.status_code == status
    assert error.details == body


@pytest.fixture
def keyed_config(httpserver: HTTPServer) -> PermitConfig:
    """An offline config whose API key is ``API_KEY``, so the SDK replaces it."""
    config = offline_config(httpserver.url_for("").rstrip("/"))
    config.token = API_KEY
    return config


@pytest.mark.parametrize("flavour", FLAVOURS)
@pytest.mark.parametrize("status", STATUSES.values(), ids=STATUSES.keys())
def test_an_api_key_echoed_in_a_plain_detail_is_replaced(
    httpserver: HTTPServer, keyed_config: PermitConfig, status: Status, flavour: str
) -> None:
    body = {"detail": f"rejected key: Bearer {API_KEY}"}

    error = raise_for(
        httpserver,
        keyed_config,
        flavour,
        status=status.code,
        body=body,
        headers={"X-Request-ID": f"id-{API_KEY}"},
    )

    assert type(error) is status.raises
    assert isinstance(error, PermitApiDetailedError)  # narrows the type for the fields
    for shown in (str(error), repr(error), repr(error.content), repr(error.details)):
        assert API_KEY not in shown
        assert API_KEY.lower() not in shown
    assert error.explanation == f"rejected key: Bearer {REDACTED}"
    assert error.id == f"id-{REDACTED}"
    assert error.details == {"detail": f"rejected key: Bearer {REDACTED}"}
