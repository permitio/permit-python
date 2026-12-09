"""Offline tests for API errors whose ``error_code`` the SDK does not declare (PER-18041).

The API adds error codes over time. A code missing from the SDK's ``ErrorCode`` used to fail
the parse of the error body, so the call raised a bare ``PermitApiError`` instead of the typed
error for its status. ``ErrorCode`` is now open: an unknown string parses to an ``ErrorCode``
named after it, so each status keeps its exception and ``.code`` holds the string the API
sent. A body whose ``error_code`` is missing or not a string still raises the base
``PermitApiError`` with the body as it came.

Each call goes through the async and the blocking client, each closed once the call returns.
Every request is served by a local ``pytest_httpserver`` and the API context is
pre-populated, so no API key and no ``/v2/api-key/scope`` lookup are needed.
"""

from typing import Any, NamedTuple

import pytest
from pytest_httpserver import HTTPServer

from permit import ErrorCode
from permit.config import PermitConfig
from permit.exceptions import (
    PermitAlreadyExistsError,
    PermitApiDetailedError,
    PermitApiError,
    PermitError,
    PermitNotFoundError,
)
from tests.utils import FACTS, call, error_details, invoke

FLAVOURS = ["async", "sync"]
USER_PATH = f"{FACTS}/users/alice"
GET_USER = call("users.get", "alice")
UNKNOWN_CODE = "SOME_CODE_ADDED_LATER"


class Mapping(NamedTuple):
    """An error status and the exception the SDK raises for it with an ``ErrorDetails`` body."""

    status: int
    raises: type[PermitApiDetailedError]


# No 429: conftest.py makes every request retry it, with backoff, for the whole session.
MAPPINGS = {
    "400": Mapping(400, PermitApiDetailedError),
    "401": Mapping(401, PermitApiDetailedError),
    "403": Mapping(403, PermitApiDetailedError),
    "404": Mapping(404, PermitNotFoundError),
    "409": Mapping(409, PermitAlreadyExistsError),
    "500": Mapping(500, PermitApiDetailedError),
}


def raise_for(
    httpserver: HTTPServer,
    config: PermitConfig,
    flavour: str,
    *,
    body: dict[str, Any],
    status: int,
) -> PermitApiError:
    """Answer ``users.get`` with ``body`` and ``status``, and return the error it raises."""
    httpserver.expect_request(USER_PATH, method="GET").respond_with_json(body, status=status)
    with pytest.raises(PermitApiError) as raised:
        invoke(config, flavour, GET_USER)
    assert len(httpserver.log) == 1
    return raised.value


@pytest.mark.parametrize("flavour", FLAVOURS)
@pytest.mark.parametrize("mapping", MAPPINGS.values(), ids=MAPPINGS.keys())
def test_an_unknown_error_code_raises_the_typed_error_for_its_status(
    httpserver: HTTPServer, config: PermitConfig, mapping: Mapping, flavour: str
) -> None:
    body = error_details(UNKNOWN_CODE, "Something new")

    error = raise_for(httpserver, config, flavour, body=body, status=mapping.status)

    assert type(error) is mapping.raises
    # So `except PermitApiDetailedError` and `except PermitError` catch it too, as they catch
    # a declared code.
    assert isinstance(error, PermitApiDetailedError)
    assert isinstance(error, PermitError)
    assert error.status_code == mapping.status
    assert error.code == UNKNOWN_CODE
    # The check `.code`'s docstring gives: `in ErrorCode` answers differently by Python version.
    assert error.code not in {code.value for code in ErrorCode}
    assert isinstance(error.content.error_code, ErrorCode)
    assert error.content.error_code.value == UNKNOWN_CODE
    assert error.title == "Something new"
    assert error.id == body["id"]
    assert error.details == body
    assert str(error) == (
        f"Something new ({UNKNOWN_CODE})\n"
        "Something new.\n"
        f"For more information: https://docs.permit.io/errors (Request ID: {body['id']})"
    )


@pytest.mark.parametrize("flavour", FLAVOURS)
def test_a_403_lets_callers_branch_on_the_code_the_api_sent(
    httpserver: HTTPServer, config: PermitConfig, flavour: str
) -> None:
    """A code this SDK declares. The unknown-code test's "403" case sends one it has never seen."""
    body = error_details("POLICY_GUARD_PROTECTED", "Forbidden")

    error = raise_for(httpserver, config, flavour, body=body, status=403)

    assert type(error) is PermitApiDetailedError
    assert isinstance(error, PermitApiDetailedError)  # narrows the type for `.code`
    assert error.code == ErrorCode.POLICY_GUARD_PROTECTED
    assert error.code in {code.value for code in ErrorCode}


@pytest.mark.parametrize("flavour", FLAVOURS)
def test_the_message_shows_the_plain_code_on_every_python(
    httpserver: HTTPServer, config: PermitConfig, flavour: str
) -> None:
    """Formatting the member itself shows ``ErrorCode.NOT_FOUND`` from Python 3.11 on."""
    body = error_details("NOT_FOUND", "Not found")

    error = raise_for(httpserver, config, flavour, body=body, status=404)

    assert isinstance(error, PermitNotFoundError)
    assert error.content.error_code is ErrorCode.NOT_FOUND
    assert str(error).splitlines()[0] == "Not found (NOT_FOUND)"


def without_error_code() -> dict[str, Any]:
    body = error_details(UNKNOWN_CODE, "Something new")
    del body["error_code"]
    return body


# Bodies that are not an ErrorDetails: the error code is missing or is not a string.
NOT_ERROR_DETAILS = {
    "missing": without_error_code(),
    "null": {**error_details(UNKNOWN_CODE, "Something new"), "error_code": None},
    "number": {**error_details(UNKNOWN_CODE, "Something new"), "error_code": 404},
    "boolean": {**error_details(UNKNOWN_CODE, "Something new"), "error_code": True},
    "list": {**error_details(UNKNOWN_CODE, "Something new"), "error_code": [UNKNOWN_CODE]},
    "object": {
        **error_details(UNKNOWN_CODE, "Something new"),
        "error_code": {"code": UNKNOWN_CODE},
    },
}


# The body fails to parse before the SDK looks at the status, so each body goes with a
# different status: every status is covered once, not crossed with every body.
BASE_ERROR_CASES = [
    pytest.param(body, mapping.status, id=f"{kind}-{mapping.status}")
    for (kind, body), mapping in zip(NOT_ERROR_DETAILS.items(), MAPPINGS.values(), strict=True)
]


@pytest.mark.parametrize("flavour", FLAVOURS)
@pytest.mark.parametrize(("body", "status"), BASE_ERROR_CASES)
def test_an_error_code_that_is_missing_or_not_a_string_raises_the_base_error(
    httpserver: HTTPServer, config: PermitConfig, body: dict[str, Any], status: int, flavour: str
) -> None:
    error = raise_for(httpserver, config, flavour, body=body, status=status)

    assert type(error) is PermitApiError
    assert error.status_code == status
    assert error.details == body
