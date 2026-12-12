"""Offline check that permit 4.0 sends what permit 3.2.0 sent, and parses what it parsed.

permit 4.0 moved the SDK's models from pydantic's ``pydantic.v1`` layer to native pydantic 2
models (PER-16236). tests/wire_compat.py makes a fixed set of SDK calls against a local
server and records, for each, the requests it sent, the response served and the result or
error it gave. tests/fixtures/wire_compat_3_2_0.json is that record made with permit 3.2.0
(the ``v3.2.0`` tag) installed in a throwaway environment, once with pydantic 1.10 and once
with pydantic 2's ``pydantic.v1`` layer: the two were identical. Each case here runs the same
call with this checkout, on the async client and on the blocking one, and compares.

Every request must be the same: method, path, query, content type and JSON body, which
leaves out the fields that were never set and sends ``null`` for each one set to None. The
results and errors must be the same too, except for the differences ``EXPECTED_CHANGES``
lists, and for the calls ``EXPECTED_REFUSALS`` lists, which 4.0 refuses before sending
anything. The migration notes for 4.0 describe each.
"""

import json
import sys
from pathlib import Path
from typing import Any

import pytest
from pydantic import VERSION, BaseModel

from tests import wire_compat

GOLDEN_PATH = Path(__file__).resolve().parent / "fixtures" / "wire_compat_3_2_0.json"
GOLDEN: dict[str, dict[str, Any]] = json.loads(GOLDEN_PATH.read_text(encoding="utf-8"))

# pydantic.v1 works on Python 3.14 from pydantic 2.13 on (MIGRATION.md, V2).
PYDANTIC_V1_WORKS = sys.version_info < (3, 14) or tuple(map(int, VERSION.split(".")[:2])) >= (2, 13)
# Calls 3.2.0 sent, which 4.0 refuses before sending anything, as MIGRATION.md's M6 says: a
# dict for users.sync() whose only invalid values are ones pydantic 1 converted. Each with
# the location and type of its one error.
EXPECTED_REFUSALS = {
    "users.sync.bool_field": ("1.first_name", "string_type"),
    "users.sync.bool_key": ("1.key", "string_type"),
    "users.sync.pairs_field": ("1.attributes", "dict_type"),
    "users.sync.pairs_role_assignment": ("1.role_assignments.0", "model_type"),
}
NAMES = [
    pytest.param(
        name,
        marks=pytest.mark.skipif(
            not PYDANTIC_V1_WORKS, reason="pydantic.v1 needs pydantic 2.13 or later on Python 3.14"
        ),
    )
    if name in wire_compat.PYDANTIC_V1_CASES
    else name
    for name in sorted(set(GOLDEN) - set(EXPECTED_REFUSALS))
]

NOT_FOUND_MESSAGE = "Something went wrong (NOT_FOUND)\nIt did.\nTry again.\nFor more information: "
NOT_FOUND_REQUEST = "(Request ID: 6a1b2c3d0000400080000000000000ee)"

# What 4.0 gives differently from 3.2.0, as (case, path to the value, 3.2.0's, 4.0's).
EXPECTED_CHANGES = [
    # pydantic 2 validates `ValidationError.loc: List[Union[str, int]]` in its smart union
    # mode, which keeps the int the API sent; pydantic 1 tried str first and made it "0".
    (
        "users.create.unprocessable",
        ("error", "content", "fields", "detail", 0, "fields", "loc", 2),
        "0",
        0,
    ),
    # pydantic 2's AnyUrl writes a URL with no path with a "/" path, and so does the
    # error's message, which ends with the support link.
    (
        "users.get.not_found",
        ("error", "content", "fields", "support_link", "str"),
        "https://docs.permit.io",
        "https://docs.permit.io/",
    ),
    (
        "users.get.not_found",
        ("error", "message"),
        f"{NOT_FOUND_MESSAGE}https://docs.permit.io {NOT_FOUND_REQUEST}",
        f"{NOT_FOUND_MESSAGE}https://docs.permit.io/ {NOT_FOUND_REQUEST}",
    ),
]


def model_fields(value: object) -> dict[str, Any] | None:
    """A pydantic 2 model's class name, declared field values, set fields and extra fields."""
    if not isinstance(value, BaseModel):
        return None
    fields = type(value).model_fields
    return {
        "model": type(value).__name__,
        "fields": {name: getattr(value, name) for name in fields},
        "set": [name for name in value.model_fields_set if name in fields],
        "extra": dict(value.model_extra or {}),
    }


def with_change(outcome: dict[str, Any], path: tuple[str | int, ...], value: object) -> None:
    """Set the value at ``path`` in ``outcome``."""
    *parents, last = path
    target: Any = outcome
    for key in parents:
        target = target[key]
    target[last] = value


def lookup(outcome: dict[str, Any], path: tuple[str | int, ...]) -> object:
    """The value at ``path`` in ``outcome``."""
    target: Any = outcome
    for key in path:
        target = target[key]
    return target


def assert_same_json(found: object, expected: object) -> None:
    """Assert that ``found`` and ``expected`` are the same JSON, each value with its JSON type.

    ``==`` takes True for 1 and 2.0 for 2, which the API tells apart: a bool field refuses 1.
    Their JSON text does too. ``==`` runs first for pytest's diff of the two.
    """
    assert found == expected
    assert json.dumps(found, sort_keys=True) == json.dumps(expected, sort_keys=True)


@pytest.fixture(scope="module", params=["async", "blocking"])
def outcomes(request: pytest.FixtureRequest) -> dict[str, dict[str, Any]]:
    """Each case's outcome with this checkout, round-tripped through JSON like the record.

    Once with the async client, which made the record, and once with the blocking client,
    whose calls must send the same requests and give the same results.
    """
    responses = {name: recorded["response"] for name, recorded in GOLDEN.items()}
    blocking = request.param == "blocking"
    found: dict[str, dict[str, Any]] = json.loads(
        json.dumps(wire_compat.run(responses, model_fields, blocking=blocking))
    )
    return found


def test_the_record_covers_every_case() -> None:
    assert sorted(GOLDEN) == sorted(wire_compat.CASES), "record with scripts/record_wire_compat.py"


def test_the_record_holds_each_kind_of_call() -> None:
    """The record has creates, updates, lists, deletes, decisions and API errors."""
    methods = {
        request["method"] for recorded in GOLDEN.values() for request in recorded["requests"]
    }
    errors = sorted(name for name, recorded in GOLDEN.items() if "error" in recorded)

    assert methods == {"GET", "POST", "PUT", "PATCH", "DELETE"}
    assert errors == [
        "users.create.unprocessable",
        "users.get.not_found",
        "users.get.unknown_error_code",
    ]


@pytest.mark.parametrize("name", NAMES)
def test_the_requests_are_the_ones_3_2_0_sent(
    outcomes: dict[str, dict[str, Any]], name: str
) -> None:
    assert_same_json(outcomes[name]["requests"], GOLDEN[name]["requests"])


@pytest.mark.parametrize("name", sorted(EXPECTED_REFUSALS))
def test_a_call_3_2_0_sent_converted_is_refused_and_sends_nothing(
    outcomes: dict[str, dict[str, Any]], name: str
) -> None:
    location, error_type = EXPECTED_REFUSALS[name]
    error = outcomes[name]["error"]

    assert GOLDEN[name]["requests"] != []
    assert outcomes[name]["requests"] == []
    assert error["type"] == "ValidationError"
    assert error["message"].startswith(f"1 validation error for UsersApi.sync\n{location}\n")
    assert f"[type={error_type}]" in error["message"]


@pytest.mark.parametrize("name", NAMES)
def test_the_result_is_the_one_3_2_0_gave_but_for_the_expected_changes(
    outcomes: dict[str, dict[str, Any]], name: str
) -> None:
    expected = json.loads(json.dumps(GOLDEN[name]))
    for case, path, before, after in EXPECTED_CHANGES:
        if case == name:
            assert lookup(expected, path) == before, "the record no longer holds this change"
            with_change(expected, path, after)

    assert_same_json(outcomes[name], expected)


def test_each_expected_change_names_a_recorded_case() -> None:
    assert {case for case, *_ in EXPECTED_CHANGES} <= set(GOLDEN)
    assert set(EXPECTED_REFUSALS) <= set(GOLDEN)
