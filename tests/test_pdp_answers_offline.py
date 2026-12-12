"""Offline tests of how the SDK reads the PDP's 200 answers (PER-17033, PER-16737).

A decision is True only when the answer's ``allow`` is the JSON boolean ``true``, and False
only when it is the JSON boolean ``false``. Any other 200 answer raises
``PermitConnectionError``, as an error status or an unreachable PDP does: a string such as
``"false"``, a number, null, a list, an object, a missing ``allow``, a body that is not a JSON
object, or a decision list of the wrong length. Nothing is coerced, and a malformed answer is
never read as a deny either. The data queries (``authorized_users()``,
``get_user_permissions()`` and ``get_user_tenants()``) raise the same error for an answer that
does not have the shape they document, instead of a raw ``AttributeError``, ``TypeError``,
pydantic ``ValidationError`` or JSON decode error.

Each call goes through the async and the blocking client, and every request is served by a
local ``pytest_httpserver``, so no API key or PDP is needed.
"""

import asyncio
import inspect
import json
from collections.abc import Callable, Iterator
from operator import attrgetter
from typing import Any, NamedTuple

import pytest
from loguru import logger
from pytest_httpserver import HTTPServer

from permit import Permit
from permit.config import LoggerConfig, PermitConfig
from permit.enforcement.enforcer import Enforcer
from permit.exceptions import PermitConnectionError
from permit.sync import Permit as SyncPermit
from permit.utils.sdk_logger import REDACTED, sdk_logger
from tests.utils import Call, call

FLAVOURS = ["async", "sync"]
CHECK = "/allowed"
CHECK_URL = "/allowed_url"
BULK = "/allowed/bulk"
AUTHORIZED_USERS = "/authorized_users"
USER_PERMISSIONS = "/user-permissions"
USER_TENANTS = "/user-tenants"
# What every error for an answer the SDK cannot read says, whatever the method.
UNREADABLE = "got status 200 from the PDP at"


class Answer(NamedTuple):
    """The body and content type of a 200 answer from the PDP."""

    body: str | bytes
    content_type: str | None = "application/json"


def json_answer(value: object) -> Answer:
    return Answer(json.dumps(value))


# Bodies that are not JSON at all. aiohttp reads an empty body as null.
NOT_JSON = {
    "empty-body": Answer(""),
    "not-json": Answer("allow: true"),
    "truncated-json": Answer('{"allow": tr'),
    "invalid-utf-8": Answer(b'{"allow": "\xff"}'),
    "html-page": Answer("<html><body>allow: true</body></html>", "text/html"),
    "json-as-text": Answer('{"allow": true}', "text/plain"),
}


def invoke(config: PermitConfig, flavour: str, target: Call) -> object:
    """Call ``permit.<target.path>`` on a new async or blocking client, then close it."""
    if flavour == "async":

        async def run() -> object:
            async with Permit(config) as permit:
                return await attrgetter(target.path)(permit)(*target.args, **target.kwargs)

        return asyncio.run(run())
    with SyncPermit(config) as permit:
        result = attrgetter(target.path)(permit)(*target.args, **target.kwargs)
    assert not inspect.isawaitable(result)
    return result


def serve(httpserver: HTTPServer, path: str, answer: Answer) -> None:
    httpserver.expect_request(path, method="POST").respond_with_data(
        answer.body, status=200, content_type=answer.content_type
    )


def assert_unreadable(
    httpserver: HTTPServer, config: PermitConfig, flavour: str, target: Call
) -> PermitConnectionError:
    """Call ``target``, which must raise PermitConnectionError after exactly one request."""
    with pytest.raises(PermitConnectionError) as raised:
        invoke(config, flavour, target)

    assert UNREADABLE in str(raised.value)
    assert raised.value.original_error is None
    assert len(httpserver.log) == 1
    return raised.value


# --- check() and check_url() ---------------------------------------------------------


CHECK_CALL = call("check", "alice", "read", "document:readme")
CHECK_URL_CALL = call("check_url", "alice", "GET", "https://app.example.com/documents/1", "t1")
# The methods that read one decision, the top-level ``allow`` of their answer, and their routes.
ONE_DECISION = {"check": (CHECK, CHECK_CALL), "check_url": (CHECK_URL, CHECK_URL_CALL)}

CHECK_DECISIONS = {
    "allow-true": (json_answer({"allow": True}), True),
    "allow-false": (json_answer({"allow": False}), False),
    # A tolerant reader: the PDP's other fields are ignored.
    "allow-true-with-other-fields": (
        json_answer({"allow": True, "query": {"user": {"key": "alice"}}, "debug": {}}),
        True,
    ),
    "allow-false-with-other-fields": (
        json_answer({"allow": False, "result": True, "reason": "no role"}),
        False,
    ),
}

# 200 answers that hold no decision. Before PER-17033 a truthy one allowed and the rest denied.
NOT_A_DECISION = {
    "allow-string-true": {"allow": "true"},
    "allow-string-false": {"allow": "false"},
    "allow-empty-string": {"allow": ""},
    "allow-one": {"allow": 1},
    "allow-zero": {"allow": 0},
    "allow-float": {"allow": 1.0},
    "allow-null": {"allow": None},
    "allow-empty-list": {"allow": []},
    "allow-list": {"allow": [True]},
    "allow-empty-object": {"allow": {}},
    "allow-object": {"allow": {"allow": True}},
    "missing-allow": {},
    "other-fields-only": {"decision": True, "query": {}},
    "allow-under-result": {"result": {"allow": True}},
    "body-list": [{"allow": True}],
    "body-string": "true",
    "body-null": None,
    "body-true": True,
    "body-false": False,
    "body-number": 1,
}
CHECK_UNREADABLE = {
    **{name: json_answer(body) for name, body in NOT_A_DECISION.items()},
    **NOT_JSON,
}


@pytest.mark.parametrize("flavour", FLAVOURS)
@pytest.mark.parametrize(("path", "target"), ONE_DECISION.values(), ids=ONE_DECISION.keys())
@pytest.mark.parametrize(
    ("answer", "decision"), CHECK_DECISIONS.values(), ids=CHECK_DECISIONS.keys()
)
def test_check_returns_the_boolean_the_pdp_answered(
    *,
    httpserver: HTTPServer,
    config: PermitConfig,
    path: str,
    target: Call,
    answer: Answer,
    decision: bool,
    flavour: str,
) -> None:
    serve(httpserver, path, answer)

    assert invoke(config, flavour, target) is decision
    assert len(httpserver.log) == 1


@pytest.mark.parametrize("flavour", FLAVOURS)
@pytest.mark.parametrize(("path", "target"), ONE_DECISION.values(), ids=ONE_DECISION.keys())
@pytest.mark.parametrize("answer", CHECK_UNREADABLE.values(), ids=CHECK_UNREADABLE.keys())
def test_check_raises_for_an_answer_that_is_not_a_boolean_decision(
    *,
    httpserver: HTTPServer,
    config: PermitConfig,
    path: str,
    target: Call,
    answer: Answer,
    flavour: str,
) -> None:
    serve(httpserver, path, answer)

    error = assert_unreadable(httpserver, config, flavour, target)

    assert f"permit.{target.path}()" in str(error)


# --- bulk_check() -------------------------------------------------------------------


BULK_QUERIES = [
    {"user": "alice", "action": "read", "resource": "document:a"},
    {"user": "bob", "action": "read", "resource": "document:b"},
]
BULK_CALL = call("bulk_check", BULK_QUERIES)
ALLOW = {"allow": True}
DENY = {"allow": False}

BULK_DECISIONS = {
    "allow-list": (json_answer({"allow": [ALLOW, DENY]}), [True, False]),
    "result-wrapper": (json_answer({"result": {"allow": [DENY, ALLOW]}}), [False, True]),
    "items-with-other-fields": (
        json_answer({"allow": [{"allow": True, "query": {}}, {"allow": False, "debug": {}}]}),
        [True, False],
    ),
}

NOT_TWO_DECISIONS = {
    # The list does not hold one decision per query.
    "shorter-list": {"allow": [ALLOW]},
    "longer-list": {"allow": [ALLOW, DENY, ALLOW]},
    "empty-list": {"allow": []},
    "shorter-result-list": {"result": {"allow": [ALLOW]}},
    # The decisions are not a list.
    "allow-true": {"allow": True},
    "allow-object": {"allow": {"allow": True}},
    "allow-null": {"allow": None},
    "allow-string": {"allow": "[true, true]"},
    "allow-null-beside-result": {"allow": None, "result": {"allow": [ALLOW, ALLOW]}},
    "result-list": {"result": [ALLOW, ALLOW]},
    "result-without-allow": {"result": {}},
    "missing-allow": {},
    "body-list": [ALLOW, ALLOW],
    "body-string": "true",
    "body-null": None,
    "body-true": True,
    # An item is not an object with a boolean allow. A good first item is not returned alone.
    "items-booleans": {"allow": [True, True]},
    "item-null": {"allow": [ALLOW, None]},
    "item-string-allow": {"allow": [ALLOW, {"allow": "true"}]},
    "item-string-false-allow": {"allow": [{"allow": "false"}, ALLOW]},
    "item-number-allow": {"allow": [ALLOW, {"allow": 1}]},
    "item-null-allow": {"allow": [ALLOW, {"allow": None}]},
    "item-object-allow": {"allow": [ALLOW, {"allow": ALLOW}]},
    "item-missing-allow": {"allow": [ALLOW, {}]},
    "result-item-string-allow": {"result": {"allow": [ALLOW, {"allow": "true"}]}},
}
BULK_UNREADABLE = {
    **{name: json_answer(body) for name, body in NOT_TWO_DECISIONS.items()},
    **NOT_JSON,
}


@pytest.mark.parametrize("flavour", FLAVOURS)
@pytest.mark.parametrize(
    ("answer", "decisions"), BULK_DECISIONS.values(), ids=BULK_DECISIONS.keys()
)
def test_bulk_check_returns_the_booleans_the_pdp_answered_in_query_order(
    httpserver: HTTPServer,
    config: PermitConfig,
    answer: Answer,
    decisions: list[bool],
    flavour: str,
) -> None:
    serve(httpserver, BULK, answer)

    result = invoke(config, flavour, BULK_CALL)

    assert result == decisions
    assert isinstance(result, list)
    assert [type(decision) for decision in result] == [bool, bool]
    assert len(httpserver.log) == 1


@pytest.mark.parametrize("flavour", FLAVOURS)
def test_bulk_check_of_no_queries_returns_an_empty_list(
    httpserver: HTTPServer, config: PermitConfig, flavour: str
) -> None:
    serve(httpserver, BULK, json_answer({"allow": []}))

    assert invoke(config, flavour, call("bulk_check", [])) == []
    assert len(httpserver.log) == 1


@pytest.mark.parametrize("flavour", FLAVOURS)
@pytest.mark.parametrize("answer", BULK_UNREADABLE.values(), ids=BULK_UNREADABLE.keys())
def test_bulk_check_raises_for_the_whole_call_when_an_answer_is_not_one_boolean_per_query(
    httpserver: HTTPServer, config: PermitConfig, answer: Answer, flavour: str
) -> None:
    serve(httpserver, BULK, answer)

    error = assert_unreadable(httpserver, config, flavour, BULK_CALL)

    assert "permit.bulk_check()" in str(error)


# Where the error for an unreadable answer sends the operator to look.
CHECK_THE_URL = "Check that the PDP URL points at a Permit PDP"
CHECK_THE_LOGS = "Check the PDP's logs."


@pytest.mark.parametrize("flavour", FLAVOURS)
@pytest.mark.parametrize(
    ("answer", "length"),
    [(json_answer(NOT_TWO_DECISIONS[name]), 1) for name in ("shorter-list", "shorter-result-list")]
    + [(json_answer(NOT_TWO_DECISIONS["longer-list"]), 3)],
    ids=["shorter-list", "shorter-result-list", "longer-list"],
)
def test_the_error_for_a_decision_list_of_the_wrong_length_gives_both_lengths(
    httpserver: HTTPServer, config: PermitConfig, answer: Answer, length: int, flavour: str
) -> None:
    serve(httpserver, BULK, answer)

    error = assert_unreadable(httpserver, config, flavour, BULK_CALL)

    message = str(error)
    assert f"decision list has length {length}, not 2 (one decision per query)," in message
    assert CHECK_THE_URL in message
    assert CHECK_THE_LOGS not in message


@pytest.mark.parametrize("flavour", FLAVOURS)
@pytest.mark.parametrize(
    "answer",
    [json_answer({"allow": []}), json_answer({"result": {"allow": []}})],
    ids=["allow-list", "result-wrapper"],
)
@pytest.mark.parametrize(
    ("target", "queries"),
    [
        (BULK_CALL, 2),
        (call("filter_objects", "alice", "read", {}, [{"type": "document", "key": "a"}]), 1),
    ],
    ids=["bulk_check", "filter_objects"],
)
def test_the_error_for_an_empty_decision_list_points_at_the_pdps_logs(
    *,
    httpserver: HTTPServer,
    config: PermitConfig,
    answer: Answer,
    target: Call,
    queries: int,
    flavour: str,
) -> None:
    """A container PDP older than 0.9.0 answers [] when its policy engine gives no bulk result.

    Its URL is right and no proxy rewrote the answer, so the error does not send the operator
    to look there.
    """
    serve(httpserver, BULK, answer)

    error = assert_unreadable(httpserver, config, flavour, target)

    message = str(error)
    assert f"decision list is empty, not of length {queries} (one decision per query)," in message
    assert "when its policy engine gives no bulk result" in message
    assert CHECK_THE_LOGS in message
    assert CHECK_THE_URL not in message


# --- filter_objects() ---------------------------------------------------------------


RESOURCES: list[dict[str, Any]] = [
    {"type": "document", "key": "a", "tenant": "t1"},
    {"type": "document", "key": "b", "tenant": "t1"},
    {"type": "document", "key": "c", "tenant": "t1"},
]
FILTER_CALL = call("filter_objects", "alice", "read", {}, RESOURCES)


@pytest.mark.parametrize("flavour", FLAVOURS)
def test_filter_objects_keeps_only_the_objects_the_pdp_allowed(
    httpserver: HTTPServer, config: PermitConfig, flavour: str
) -> None:
    serve(httpserver, BULK, json_answer({"allow": [ALLOW, DENY, ALLOW]}))

    assert invoke(config, flavour, FILTER_CALL) == [RESOURCES[0], RESOURCES[2]]
    assert len(httpserver.log) == 1


FILTER_UNREADABLE = {
    "item-string-true-allow": json_answer({"allow": [ALLOW, {"allow": "true"}, ALLOW]}),
    "item-number-allow": json_answer({"allow": [{"allow": 1}, ALLOW, ALLOW]}),
    "shorter-list": json_answer({"allow": [ALLOW, ALLOW]}),
    "longer-list": json_answer({"allow": [ALLOW, ALLOW, ALLOW, ALLOW]}),
    "body-null": json_answer(None),
    "not-json": NOT_JSON["not-json"],
}


@pytest.mark.parametrize("flavour", FLAVOURS)
@pytest.mark.parametrize("answer", FILTER_UNREADABLE.values(), ids=FILTER_UNREADABLE.keys())
def test_filter_objects_raises_rather_than_return_part_of_the_list(
    httpserver: HTTPServer, config: PermitConfig, answer: Answer, flavour: str
) -> None:
    serve(httpserver, BULK, answer)

    assert_unreadable(httpserver, config, flavour, FILTER_CALL)


async def test_filter_objects_keeps_an_object_only_for_a_decision_that_is_true(
    config: PermitConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """filter_objects() does not rely on bulk_check() having checked each decision's type."""
    enforcer = Enforcer(config)

    async def truthy_decisions(*_: object, **__: object) -> list[object]:
        return ["true", 1, True]

    monkeypatch.setattr(enforcer, "bulk_check", truthy_decisions)

    assert await enforcer.filter_objects("alice", "read", {}, RESOURCES) == [RESOURCES[2]]


async def test_filter_objects_never_pairs_an_object_with_another_objects_decision(
    config: PermitConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """filter_objects() does not rely on bulk_check() having checked the number of decisions."""
    enforcer = Enforcer(config)

    async def two_decisions(*_: object, **__: object) -> list[bool]:
        return [True, True]

    monkeypatch.setattr(enforcer, "bulk_check", two_decisions)

    with pytest.raises(ValueError, match="zip"):
        await enforcer.filter_objects("alice", "read", {}, RESOURCES)


# --- authorized_users(), get_user_permissions() and get_user_tenants() --------------


ASSIGNMENT = {"user": "alice", "tenant": "t1", "resource": "document:readme", "role": "viewer"}
AUTHORIZED = {"resource": "document:readme", "tenant": "t1", "users": {"alice": [ASSIGNMENT]}}
PERMISSIONS = {"__tenant:t1": {"tenant": {"key": "t1"}, "permissions": ["document:read"]}}
TENANTS = [{"key": "t1", "attributes": {"tier": "gold"}}]


class DataQuery(NamedTuple):
    """A data query, its PDP route, and 200 answers whose shape it must reject.

    ``as_data`` turns the query's result into plain JSON data, reading a model through its
    ``dict()``, so a result that is not the documented model fails.
    """

    call: Call
    path: str
    wrong_shapes: dict[str, object]
    as_data: Callable[[Any], object]


DATA_QUERIES = {
    "authorized_users": DataQuery(
        call("authorized_users", "read", "document:readme"),
        AUTHORIZED_USERS,
        {
            "body-list": [AUTHORIZED],
            "body-string": "users",
            "body-null": None,
            "body-number": 1,
            "empty-object": {},
            "users-list": {**AUTHORIZED, "users": [ASSIGNMENT]},
            "users-null": {**AUTHORIZED, "users": None},
            "assignment-without-role": {
                **AUTHORIZED,
                "users": {"alice": [{k: v for k, v in ASSIGNMENT.items() if k != "role"}]},
            },
        },
        lambda result: result.model_dump(),
    ),
    "get_user_permissions": DataQuery(
        call("get_user_permissions", "alice"),
        USER_PERMISSIONS,
        {
            "body-list": [PERMISSIONS],
            # A string holds "result", so a substring test would read it as the wrapper.
            "body-string": "result",
            "body-null": None,
            "body-true": True,
            "body-number": 1,
            "result-list": {"result": [PERMISSIONS]},
            "result-null": {"result": None},
            "result-without-permissions": {"result": {}},
            "result-permissions-list": {"result": {"permissions": [PERMISSIONS]}},
            "result-permissions-null": {"result": {"permissions": None}},
        },
        lambda permissions: permissions,
    ),
    "get_user_tenants": DataQuery(
        call("get_user_tenants", "alice"),
        USER_TENANTS,
        {
            "body-object": {"tenants": TENANTS},
            "body-string": "t1",
            "body-null": None,
            "body-number": 1,
            "item-number": [1],
            "item-null": [None],
            "item-without-key": [{"attributes": {}}],
            "item-key-object": [{"key": {"key": "t1"}}],
        },
        lambda tenants: [tenant.model_dump() for tenant in tenants],
    ),
}
# Answers of the shape each query documents, and the data it returns for them.
DATA_ANSWERS: dict[str, dict[str, tuple[object, object]]] = {
    "authorized_users": {"result": (AUTHORIZED, AUTHORIZED)},
    "get_user_permissions": {
        "permissions": (PERMISSIONS, PERMISSIONS),
        "result-wrapper": ({"result": {"permissions": PERMISSIONS}}, PERMISSIONS),
        "no-permissions": ({}, {}),
    },
    "get_user_tenants": {"tenants": (TENANTS, TENANTS), "no-tenants": ([], [])},
}
DATA_UNREADABLE = [
    pytest.param(query, json_answer(body), id=f"{method}-{name}")
    for method, query in DATA_QUERIES.items()
    for name, body in query.wrong_shapes.items()
] + [
    pytest.param(query, answer, id=f"{method}-{name}")
    for method, query in DATA_QUERIES.items()
    for name, answer in NOT_JSON.items()
]


@pytest.mark.parametrize("flavour", FLAVOURS)
@pytest.mark.parametrize(
    ("query", "body", "data"),
    [
        pytest.param(DATA_QUERIES[method], body, data, id=f"{method}-{name}")
        for method, answers in DATA_ANSWERS.items()
        for name, (body, data) in answers.items()
    ],
)
def test_a_data_query_returns_the_data_of_an_answer_of_the_shape_it_documents(
    *,
    httpserver: HTTPServer,
    config: PermitConfig,
    query: DataQuery,
    body: object,
    data: object,
    flavour: str,
) -> None:
    serve(httpserver, query.path, json_answer(body))

    assert query.as_data(invoke(config, flavour, query.call)) == data
    assert len(httpserver.log) == 1


@pytest.mark.parametrize("flavour", FLAVOURS)
@pytest.mark.parametrize(("query", "answer"), DATA_UNREADABLE)
def test_a_data_query_raises_a_connection_error_for_an_answer_of_the_wrong_shape(
    httpserver: HTTPServer, config: PermitConfig, query: DataQuery, answer: Answer, flavour: str
) -> None:
    serve(httpserver, query.path, answer)

    error = assert_unreadable(httpserver, config, flavour, query.call)

    assert f"permit.{query.call.path}()" in str(error)


def test_every_case_table_holds_the_cases_the_decision_lists() -> None:
    """A sentinel: the parametrized tests above run each case PER-17033 names."""
    assert {"allow-string-true", "allow-string-false", "allow-one", "allow-zero"} <= set(
        NOT_A_DECISION
    )
    assert {"allow-null", "allow-empty-list", "allow-empty-object", "missing-allow"} <= set(
        NOT_A_DECISION
    )
    assert {"body-list", "body-string", "body-null", "body-true"} <= set(NOT_A_DECISION)
    assert {"shorter-list", "longer-list", "allow-true", "items-booleans"} <= set(NOT_TWO_DECISIONS)
    assert {"item-string-allow", "result-item-string-allow"} <= set(NOT_TWO_DECISIONS)
    assert set(DATA_QUERIES) == set(DATA_ANSWERS)
    assert all(query.wrong_shapes for query in DATA_QUERIES.values())
    assert len(NOT_JSON) >= 5


# --- the log record and the error message -------------------------------------------


NOT_JSON_PROBLEMS = {
    "not-json": "the answer is not valid JSON",
    "invalid-utf-8": "the answer is not valid JSON",
    "html-page": "the answer is labelled text/html, not JSON",
    "json-as-text": "the answer is labelled text/plain, not JSON",
}


@pytest.mark.parametrize("flavour", FLAVOURS)
@pytest.mark.parametrize(
    ("answer", "problem"),
    [(NOT_JSON[name], problem) for name, problem in NOT_JSON_PROBLEMS.items()],
    ids=NOT_JSON_PROBLEMS.keys(),
)
def test_the_error_for_a_body_that_is_not_json_says_why(
    httpserver: HTTPServer, config: PermitConfig, answer: Answer, problem: str, flavour: str
) -> None:
    serve(httpserver, CHECK, answer)

    error = assert_unreadable(httpserver, config, flavour, CHECK_CALL)

    assert f"but {problem}, so the SDK cannot read an answer from it" in str(error)


# Long enough for the SDK to redact it.
SECRET = "Zq7Xv9Kp2Lm4Nb6Wc8Rt0Ys3Hd5Jf1"


@pytest.fixture
def error_records() -> Iterator[list[str]]:
    """The messages of the ERROR records the SDK logs during the test.

    The client the test creates logs at ERROR and up; the SDK logger's settings and
    loguru's switch for the package are put back afterwards.
    """
    saved = vars(sdk_logger).copy()
    logger.enable("permit")
    messages: list[str] = []
    sink_id = logger.add(
        lambda message: messages.append(message.record["message"]), level="ERROR", filter="permit"
    )
    yield messages
    logger.remove(sink_id)
    vars(sdk_logger).update(saved)
    if saved["_disabled_package"]:
        logger.disable("permit")


@pytest.mark.parametrize("flavour", FLAVOURS)
def test_the_unreadable_answer_is_logged_at_error_and_raised_redacted_and_truncated(
    httpserver: HTTPServer, error_records: list[str], flavour: str
) -> None:
    """The API key is replaced before the body is cut, so no part of it shows."""
    url = httpserver.url_for("").rstrip("/")
    config = PermitConfig(
        token=SECRET, api_url=url, pdp=url, log=LoggerConfig(enable=True, level="error")
    )
    # The body is shown cut to 1,000 characters. Cut before the key were replaced, it would
    # end with the key's first 15 characters; replaced first, the whole "[REDACTED]" shows.
    prefix = "{'allow': '"
    body = {"allow": "x" * (985 - len(prefix)) + SECRET + "y" * 50_000}
    serve(httpserver, CHECK, json_answer(body))

    error = assert_unreadable(httpserver, config, flavour, CHECK_CALL)

    message = str(error)
    assert error_records == [f"[Permit] {message}"]
    assert f"Response body: {prefix}{'x' * (985 - len(prefix))}{REDACTED}yyyyy" in message
    assert SECRET[:4] not in message
    assert "y" * 6 not in message
    assert len(message) < 2_000
