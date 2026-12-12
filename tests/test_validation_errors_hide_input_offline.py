"""Offline tests that what the SDK raises and warns with does not hold the values it was given.

pydantic 2's ``hide_input_in_errors`` keeps the refused value out of the error's message, but
``errors()`` and ``json()`` still return it as ``input``, which pydantic 1's did not. For a
missing field or argument that input is everything given beside it, such as a valid Elements
token or an SMTP password. The two email configuration unions also repeated it in the
message: they derived from ``RootModel`` alone, which has pydantic's default config. The
reason for a refused email address quoted parts of it, and dumping a model with a field set
to a value of another type warned with that value.

Now every way the SDK validates raises a copy of pydantic's error that holds ``"<hidden>"``
in place of each input: building a model, its ``model_validate`` methods, the arguments of
an API method, and the SDK's parsing of an answer. The copy is a ``pydantic.ValidationError``
with the same title, and the same type, location, message, context and URL of each error,
but for the tag of a discriminated union, which is ``"<hidden>"`` too, and the reason of an
email address, which is pydantic 1's fixed text. The SDK's models dump without pydantic's
warning.

The last section pins what still shows part of the input, so that a change to it is seen.
"""

import gc
import importlib
import json
import pickle
import pkgutil
import ssl
import traceback
import warnings
import weakref
from collections.abc import Callable
from typing import Annotated, Any, Literal

import pytest
from pydantic import (
    BaseModel,
    Field,
    PydanticDeprecatedSince20,
    TypeAdapter,
    ValidationError,
    ValidationInfo,
    field_validator,
)
from pydantic_core import ErrorTypeInfo, InitErrorDetails, PydanticCustomError
from pydantic_core._pydantic_core import list_all_errors
from pytest_httpserver import HTTPServer

import permit
from permit import Permit, PermitConfig
from permit.api import model_base
from permit.api.model_base import PermitBaseModel, parse_as
from permit.api.models import (
    EmailConfigurationCreate,
    EmailConfigurationRead,
    SMTPEmailConfigurationCreate,
    UserCreate,
    UserRead,
)
from permit.sync import Permit as SyncPermit
from tests.utils import FACTS

# Printable ASCII and long enough to be an Elements token, so only what a test adds to it
# makes it invalid.
SECRET = "Zq7Xv9Kp2Lm4Nb6Wc8Rt0Ys3Hd5Jf1"
HIDDEN = "<hidden>"

SMTP = {"host": "smtp.example.com", "from_address": "a@example.com", "username": "mailer"}
MAILGUN = {"from_address": "a@example.com", "region": "eu", "domain": "not a url"}


def shown(error: ValidationError) -> str:
    """Everything of ``error`` that an application could log or return."""
    return "\n".join(
        [
            str(error),
            repr(error),
            repr(error.errors()),
            repr(error.errors(include_input=True, include_context=True, include_url=True)),
            error.json(),
            error.json(include_input=True, include_context=True, include_url=True),
            repr(error.args),
            "".join(traceback.format_exception(error)),
        ]
    )


def refusal(validate: Callable[[], object]) -> ValidationError:
    """The ``ValidationError`` that ``validate`` raises."""
    with pytest.raises(ValidationError) as caught:
        validate()
    return caught.value


def assert_holds_no_input(error: ValidationError) -> None:
    assert SECRET not in shown(error)
    assert [detail["input"] for detail in error.errors()] == [HIDDEN] * error.error_count()
    assert "input_value" not in str(error)
    # pydantic's own class, and not chained to the error that holds the input.
    assert type(error) is ValidationError
    assert error.__context__ is None
    assert error.__cause__ is None


# --- models ----------------------------------------------------------------------------

# Each refuses input that holds SECRET: as the refused value itself, inside it, or beside it
# in the dict or text that pydantic gives as the input of a missing field or of invalid JSON.
MODEL_REFUSALS: dict[str, Callable[[], object]] = {
    "built-directly": lambda: UserCreate(key="user-1", email=SECRET),
    "model_validate": lambda: UserCreate.model_validate({"key": "user-1", "email": SECRET}),
    "model_validate-not-a-dict": lambda: UserCreate.model_validate(SECRET),
    "model_validate_json": lambda: UserCreate.model_validate_json(
        json.dumps({"key": "user-1", "email": SECRET})
    ),
    "model_validate_json-not-json": lambda: UserCreate.model_validate_json('{"key": "' + SECRET),
    "model_validate_strings": lambda: UserCreate.model_validate_strings(
        {"key": "user-1", "email": SECRET}
    ),
    "nested-field": lambda: UserCreate.model_validate(
        {"key": "user-1", "role_assignments": [{"role": [SECRET]}]}
    ),
    "nested-missing-field": lambda: UserCreate.model_validate(
        {"key": "user-1", "role_assignments": [{"rolle": SECRET}]}
    ),
    "api-key": lambda: PermitConfig.model_validate({"token": [SECRET]}),
    # pydantic's input of a missing field is the whole dict, the valid password included.
    "missing-field-beside-a-password": lambda: SMTPEmailConfigurationCreate.model_validate(
        {**SMTP, "password": SECRET}
    ),
    "union-smtp-password": lambda: EmailConfigurationCreate.model_validate(
        {**SMTP, "port": "not-a-port", "password": SECRET}
    ),
    "union-smtp-password-not-a-string": lambda: EmailConfigurationCreate(
        {**SMTP, "port": 25, "password": [SECRET]}  # type: ignore[arg-type]
    ),
    "union-mailgun-api-key": lambda: EmailConfigurationCreate.model_validate(
        {**MAILGUN, "api_key": SECRET}
    ),
    "union-not-a-dict": lambda: EmailConfigurationCreate.model_validate(SECRET),
    "union-read-json": lambda: EmailConfigurationRead.model_validate_json(
        json.dumps({**MAILGUN, "api_key": SECRET})
    ),
}


@pytest.mark.parametrize("validate", MODEL_REFUSALS.values(), ids=MODEL_REFUSALS.keys())
def test_a_model_error_holds_no_input(validate: Callable[[], object]) -> None:
    assert_holds_no_input(refusal(validate))


def test_a_model_error_leaves_no_reference_cycle_that_holds_the_input() -> None:
    """Once the error is dropped, reference counting alone frees the input it refused."""

    class Refused:
        """A value no model takes."""

    given = Refused()
    freed = weakref.ref(given)
    gc.disable()
    try:
        with pytest.raises(ValidationError):
            UserCreate.model_validate(given)
        del given

        assert freed() is None
    finally:
        gc.enable()


def test_a_missing_field_error_names_the_field_and_not_what_was_given_beside_it() -> None:
    error = refusal(MODEL_REFUSALS["missing-field-beside-a-password"])

    assert [(detail["type"], detail["loc"], detail["msg"]) for detail in error.errors()] == [
        ("missing", ("port",), "Field required")
    ]


def test_a_nested_error_keeps_its_location() -> None:
    error = refusal(MODEL_REFUSALS["nested-field"])

    assert [(detail["type"], detail["loc"]) for detail in error.errors()] == [
        ("string_type", ("role_assignments", 0, "role"))
    ]


def test_a_union_error_names_each_member_it_tried() -> None:
    error = refusal(MODEL_REFUSALS["union-smtp-password"])

    assert error.title == "EmailConfigurationCreate"
    assert [(detail["type"], detail["loc"]) for detail in error.errors()] == [
        ("int_parsing", ("SMTPEmailConfigurationCreate", "port")),
        ("missing", ("MailgunEmailConfigurationCreate", "api_key")),
        ("missing", ("MailgunEmailConfigurationCreate", "region")),
        ("missing", ("MailgunEmailConfigurationCreate", "domain")),
    ]


def test_the_deprecated_parse_raw_holds_no_input() -> None:
    """For text that is not JSON pydantic raises an error of its own that shows the text."""
    with pytest.warns(PydanticDeprecatedSince20):
        error = refusal(lambda: UserCreate.parse_raw('{"key": "' + SECRET))  # type: ignore[deprecated]  # ty: ignore[deprecated]

    assert_holds_no_input(error)
    assert [detail["type"] for detail in error.errors()] == ["value_error.jsondecode"]


def test_the_deprecated_parse_obj_holds_no_input() -> None:
    with pytest.warns(PydanticDeprecatedSince20):
        error = refusal(lambda: UserCreate.parse_obj({"key": "user-1", "email": SECRET}))  # type: ignore[deprecated]  # ty: ignore[deprecated]

    assert_holds_no_input(error)


def test_an_error_does_not_hold_the_input_when_pickled() -> None:
    error = refusal(MODEL_REFUSALS["union-smtp-password"])

    assert SECRET.encode() not in pickle.dumps(error)


# --- what the copy keeps ---------------------------------------------------------------

# A model, and Python input or JSON text that it refuses.
KEPT_PYTHON: dict[str, tuple[type[BaseModel], object]] = {
    "missing-and-type": (UserRead, {"key": [SECRET], "id": SECRET}),
    "not-a-dict": (UserCreate, SECRET),
    "union": (EmailConfigurationCreate, {**SMTP, "port": "not-a-port", "password": SECRET}),
    "url-context": (EmailConfigurationCreate, {**MAILGUN, "api_key": SECRET}),
    "value-error": (
        PermitConfig,
        {"token": "a-key", "ssl_context": ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)},
    ),
}
KEPT_JSON: dict[str, tuple[type[BaseModel], str]] = {
    "missing-and-type": (UserRead, json.dumps({"key": [SECRET], "id": SECRET})),
    "not-an-object": (UserCreate, json.dumps(SECRET)),
    "not-json": (UserCreate, '{"key": "' + SECRET),
    "union": (EmailConfigurationRead, json.dumps({**MAILGUN, "api_key": SECRET})),
}


def assert_pydantics_own_but_for_the_input(error: ValidationError, own: ValidationError) -> None:
    assert error.title == own.title
    assert str(error) == str(own)
    assert error.json(include_input=False) == own.json(include_input=False)
    assert_holds_no_input(error)


@pytest.mark.parametrize(("model", "value"), KEPT_PYTHON.values(), ids=KEPT_PYTHON.keys())
def test_an_error_is_pydantics_own_but_for_the_input(model: type[BaseModel], value: object) -> None:
    """Compared with the error of the model's validator, which the SDK's copy is made from."""
    own = refusal(lambda: model.__pydantic_validator__.validate_python(value))

    error = refusal(lambda: model.model_validate(value))

    assert_pydantics_own_but_for_the_input(error, own)


@pytest.mark.parametrize(("model", "text"), KEPT_JSON.values(), ids=KEPT_JSON.keys())
def test_a_json_error_is_pydantics_own_but_for_the_input(model: type[BaseModel], text: str) -> None:
    """For JSON pydantic words some messages differently, such as "a valid object"."""
    own = refusal(lambda: model.__pydantic_validator__.validate_json(text))

    error = refusal(lambda: model.model_validate_json(text))

    assert_pydantics_own_but_for_the_input(error, own)


# A model, and string input that it refuses.
KEPT_STRINGS: dict[str, tuple[type[BaseModel], object]] = {
    "not-a-list": (UserCreate, {"key": "user-1", "role_assignments": SECRET}),
    "not-a-dict": (UserCreate, SECRET),
}


@pytest.mark.parametrize(("model", "value"), KEPT_STRINGS.values(), ids=KEPT_STRINGS.keys())
def test_a_strings_error_is_pydantics_own_but_for_the_input(
    model: type[BaseModel], value: object
) -> None:
    """For strings pydantic words some messages as for JSON, such as "a valid array"."""
    # pydantic-core's stub types this input as dicts of dicts, without the strings it takes.
    strings: Any = value
    own = refusal(lambda: model.__pydantic_validator__.validate_strings(strings))

    error = refusal(lambda: model.model_validate_strings(strings))

    assert_pydantics_own_but_for_the_input(error, own)


def test_a_custom_error_is_copied_with_its_message_and_context() -> None:
    custom = PydanticCustomError("too_many", "{count} too many", {"count": 3})
    line = InitErrorDetails(type=custom, loc=("field",), input=SECRET)
    own = ValidationError.from_exception_data("Model", [line], hide_input=True)

    error = model_base._without_input(own)

    assert error.errors() == [
        {
            "type": "too_many",
            "loc": ("field",),
            "msg": "3 too many",
            "input": HIDDEN,
            "ctx": {"count": 3},
        }
    ]
    assert str(error) == str(own)


# Addresses that email-validator's reason quotes a part of: a character of the domain, a
# label of it that was decoded, and a character before the @-sign.
QUOTED_ADDRESSES = ["alice+s3cr3t@exa_mple.com", "sécret@xn--zz-zzz.com", "a$b c@example.com"]


@pytest.mark.parametrize("address", QUOTED_ADDRESSES)
def test_the_reason_for_a_refused_email_address_is_pydantic_1s_fixed_text(address: str) -> None:
    own = refusal(
        lambda: UserCreate.__pydantic_validator__.validate_python(
            {"key": "user-1", "email": address}
        )
    )
    assert "'" in own.errors()[0]["ctx"]["reason"] or "SPACE" in own.errors()[0]["ctx"]["reason"]

    error = refusal(lambda: UserCreate(key="user-1", email=address))

    assert error.errors() == [
        {
            "type": "value_error",
            "loc": ("email",),
            "msg": "value is not a valid email address",
            "input": HIDDEN,
        }
    ]
    assert str(error) == (
        "1 validation error for UserCreate\n"
        "email\n"
        "  value is not a valid email address [type=value_error]"
    )
    assert_holds_no_input(error)


async def test_the_reason_for_an_email_address_an_api_method_refuses_is_fixed(
    config: PermitConfig,
) -> None:
    async with Permit(config) as client:
        with pytest.raises(ValidationError) as caught:
            await client.api.users.create({"key": "user-1", "email": QUOTED_ADDRESSES[0]})

    assert [detail["msg"] for detail in caught.value.errors()] == [
        "value is not a valid email address"
    ]
    assert "_" not in str(caught.value).replace("value_error", "")


class _Cat(PermitBaseModel):
    kind: Literal["cat"]


class _Dog(PermitBaseModel):
    kind: Literal["dog"]


class _Owner(PermitBaseModel):
    pet: Annotated[_Cat | _Dog, Field(discriminator="kind")]


def test_the_tag_of_a_discriminated_union_is_hidden() -> None:
    """The one error type of pydantic's whose message and context repeat a whole value."""
    error = refusal(lambda: _Owner.model_validate({"pet": {"kind": SECRET}}))

    (detail,) = error.errors()
    assert detail["type"] == "union_tag_invalid"
    assert detail["ctx"] == {
        "discriminator": "'kind'",
        "tag": HIDDEN,
        "expected_tags": "'cat', 'dog'",
    }
    assert detail["msg"] == (
        "Input tag '<hidden>' found using 'kind' does not match any of the expected tags: "
        "'cat', 'dog'"
    )
    assert_holds_no_input(error)


# Every error type of the installed pydantic but the one whose tag the SDK hides (above).
ERROR_TYPES = [info for info in list_all_errors() if info["type"] != "union_tag_invalid"]


@pytest.mark.parametrize("info", ERROR_TYPES, ids=[info["type"] for info in ERROR_TYPES])
def test_every_error_type_of_pydantic_is_copied_as_it_is(info: ErrorTypeInfo) -> None:
    """Also on a pydantic release with error types that the releases before it did not have."""
    line = InitErrorDetails(type=info["type"], loc=("field", 0), input=SECRET)
    context = info["example_context"]
    if context:
        line["ctx"] = context
    own = ValidationError.from_exception_data("Model", [line], hide_input=True)

    error = model_base._without_input(own)

    assert error.errors(include_input=False) == own.errors(include_input=False)
    assert str(error) == str(own)
    assert [detail["input"] for detail in error.errors()] == [HIDDEN]


# pydantic 2.13.5's and 2.14.4's error types that have a context, each read for what the
# context holds:
# a part of the schema (a limit, a pattern, the expected values, a class name), the fixed
# text of one of pydantic's parsers with at most a position, a count or one character of the
# input (see the last section), the text of an exception that a validator raised, or the
# text of one that the object given as input raised while pydantic read it. Only the tag of
# `union_tag_invalid` is a value of the input, and the SDK hides it.
REVIEWED_CONTEXTS = {
    "assertion_error",
    "bytes_invalid_encoding",
    "bytes_too_long",
    "bytes_too_short",
    "dataclass_exact_type",
    "dataclass_type",
    "date_from_datetime_parsing",
    "date_parsing",
    "datetime_from_date_parsing",
    "datetime_object_invalid",
    "datetime_parsing",
    "decimal_max_digits",
    "decimal_max_places",
    "decimal_whole_digits",
    "enum",
    "get_attribute_error",
    "greater_than",
    "greater_than_equal",
    "is_instance_of",
    "is_subclass_of",
    "iteration_error",
    "json_invalid",
    "less_than",
    "less_than_equal",
    "literal_error",
    "mapping_type",
    "model_type",
    "multiple_of",
    "named_tuple_type",
    "needs_python_object",
    "no_such_attribute",
    "string_pattern_mismatch",
    "string_too_long",
    "string_too_short",
    "time_delta_parsing",
    "time_parsing",
    "timezone_offset",
    "too_long",
    "too_short",
    "union_tag_invalid",
    "union_tag_not_found",
    "url_parsing",
    "url_scheme",
    "url_syntax_violation",
    "url_too_long",
    "uuid_parsing",
    "uuid_version",
    "value_error",
}


def test_no_error_type_of_pydantic_has_a_context_that_was_not_reviewed() -> None:
    """A new one may repeat the input, as the tag of ``union_tag_invalid`` does: read it."""
    with_context = {info["type"] for info in list_all_errors() if info.get("example_context")}

    assert with_context - REVIEWED_CONTEXTS == set()


# --- API methods -----------------------------------------------------------------------

# A method by its path, and arguments it refuses that hold SECRET.
REFUSED_CALLS: dict[str, tuple[str, tuple[object, ...], dict[str, object]]] = {
    "key-not-a-string": ("api.users.get", ([SECRET],), {}),
    "model-field": ("api.users.create", ({"key": "user-1", "email": SECRET},), {}),
    "model-missing-field": ("api.users.assign_role", ({"user": SECRET},), {}),
    "elements-token": (
        "elements.list_access_requests",
        (),
        {"elements_config_key": "element", "elements_token": f"{SECRET} x"},
    ),
    "missing-argument": ("elements.list_access_requests", (), {"elements_token": SECRET}),
    # pydantic's input of a missing argument is every argument, the valid token included.
    "missing-argument-beside-a-valid-token": (
        "elements.get_access_request",
        (),
        {"elements_config_key": "element", "elements_token": SECRET},
    ),
}


def _method(client: object, path: str) -> Callable[..., Any]:
    for name in path.split("."):
        client = getattr(client, name)
    assert callable(client)
    return client


@pytest.mark.parametrize(("path", "args", "kwargs"), REFUSED_CALLS.values(), ids=REFUSED_CALLS)
async def test_a_refused_argument_is_not_in_the_error(
    httpserver: HTTPServer,
    config: PermitConfig,
    path: str,
    args: tuple[object, ...],
    kwargs: dict[str, object],
) -> None:
    async with Permit(config) as client:
        with pytest.raises(ValidationError) as caught:
            await _method(client, path)(*args, **kwargs)

    assert_holds_no_input(caught.value)
    assert httpserver.log == []


async def test_a_refused_argument_leaves_no_reference_cycle_that_holds_the_client(
    config: PermitConfig,
) -> None:
    """Once the error is dropped, reference counting alone frees the client's sessions."""
    client = Permit(config)
    freed = weakref.ref(client._api_sessions)
    path, args, kwargs = REFUSED_CALLS["key-not-a-string"]
    gc.disable()
    try:
        with pytest.raises(ValidationError):
            await _method(client, path)(*args, **kwargs)
        del client

        assert freed() is None
    finally:
        gc.enable()


@pytest.mark.parametrize(("path", "args", "kwargs"), REFUSED_CALLS.values(), ids=REFUSED_CALLS)
def test_a_refused_argument_is_not_in_the_error_of_the_blocking_client(
    httpserver: HTTPServer,
    config: PermitConfig,
    path: str,
    args: tuple[object, ...],
    kwargs: dict[str, object],
) -> None:
    with SyncPermit(config) as client:
        error = refusal(lambda: _method(client, path)(*args, **kwargs))

    assert_holds_no_input(error)
    assert httpserver.log == []


# users.sync() refuses a dict whose only invalid values are ones pydantic 1 converted, such as
# True for a name. It raises UserCreate's errors for the dict, and pydantic's own errors hold the
# values they refuse.
CONVERTED_DICT = {"key": "user-1", "first_name": True, "attributes": [("token", SECRET)]}


async def test_a_dict_users_sync_refuses_is_not_in_the_error(
    httpserver: HTTPServer, config: PermitConfig
) -> None:
    async with Permit(config) as client:
        with pytest.raises(ValidationError) as caught:
            await client.api.users.sync(CONVERTED_DICT)

    assert_holds_no_input(caught.value)
    assert caught.value.error_count() == 2
    assert httpserver.log == []


def test_a_dict_users_sync_refuses_is_not_in_the_error_of_the_blocking_client(
    httpserver: HTTPServer, config: PermitConfig
) -> None:
    with SyncPermit(config) as client:
        error = refusal(lambda: client.api.users.sync(CONVERTED_DICT))

    assert_holds_no_input(error)
    assert error.error_count() == 2
    assert httpserver.log == []


async def test_an_argument_error_is_pydantics_own_but_for_the_input(config: PermitConfig) -> None:
    async with Permit(config) as client:
        with pytest.raises(ValidationError) as caught:
            await client.elements.list_access_requests(
                elements_config_key="element", elements_token=f"{SECRET} x"
            )

    (detail,) = caught.value.errors()
    assert caught.value.title == "ElementsApi.list_access_requests"
    assert detail["type"] == "string_pattern_mismatch"
    assert detail["loc"] == ("elements_token",)
    assert detail["ctx"] == {"pattern": r"^[!-~]+\Z"}
    assert detail["url"].endswith("/v/string_pattern_mismatch")


async def test_a_missing_argument_error_names_the_argument_and_not_the_others(
    config: PermitConfig,
) -> None:
    async with Permit(config) as client:
        with pytest.raises(ValidationError) as caught:
            await client.elements.get_access_request(  # type: ignore[call-arg]  # ty: ignore[missing-argument]
                elements_config_key="element", elements_token=SECRET
            )

    assert [(d["type"], d["loc"], d["msg"]) for d in caught.value.errors()] == [
        ("missing_argument", ("access_request_id",), "Missing required argument")
    ]
    assert_holds_no_input(caught.value)


def test_validated_call_refuses_a_function_that_is_not_async() -> None:
    def blocking(key: str) -> str:
        return key

    with pytest.raises(TypeError, match="validated_call takes an async def function"):
        model_base.validated_call(blocking)


# --- answers ---------------------------------------------------------------------------

ANSWER_REFUSALS: dict[str, Callable[[], object]] = {
    "model": lambda: parse_as(UserRead, {"key": SECRET}),
    "list": lambda: parse_as(list[UserRead], [{"key": SECRET}]),
    "not-a-list": lambda: parse_as(list[UserRead], SECRET),
    "dict": lambda: parse_as(dict[str, UserRead], {"user-1": {"key": [SECRET]}}),
    "union": lambda: parse_as(EmailConfigurationRead, {**MAILGUN, "api_key": SECRET}),
}


@pytest.mark.parametrize("validate", ANSWER_REFUSALS.values(), ids=ANSWER_REFUSALS.keys())
def test_an_answer_the_sdk_cannot_parse_is_not_in_the_error(validate: Callable[[], object]) -> None:
    assert_holds_no_input(refusal(validate))


def test_the_error_of_an_answer_keeps_the_title_and_locations() -> None:
    error = refusal(ANSWER_REFUSALS["list"])

    assert error.title == "list[UserRead]"
    assert {detail["type"] for detail in error.errors()} == {"missing"}
    assert error.errors()[0]["loc"] == (0, "id")


async def test_an_answer_of_the_api_is_not_in_the_error(
    httpserver: HTTPServer, config: PermitConfig
) -> None:
    httpserver.expect_request(f"{FACTS}/users/user-1", method="GET").respond_with_json(
        {"key": "user-1", "email": SECRET}
    )

    async with Permit(config) as client:
        with pytest.raises(ValidationError) as caught:
            await client.api.users.get("user-1")

    assert_holds_no_input(caught.value)
    # The traceback still leads to where the SDK parsed the answer.
    assert "parse_as" in [frame.name for frame in traceback.extract_tb(caught.value.__traceback__)]


# --- dumps -----------------------------------------------------------------------------


def _changed_after_validation() -> UserCreate:
    """A model with a field set to a value of another type, which pydantic does not check."""
    user = UserCreate(key="user-1")
    user.role_assignments = [{"role": SECRET}]  # type: ignore[list-item]  # ty: ignore[invalid-assignment]
    return user


def test_dumping_a_model_changed_after_validation_does_not_warn_with_the_value() -> None:
    user = _changed_after_validation()
    dumped = {"key": "user-1", "role_assignments": [{"role": SECRET}]}

    with warnings.catch_warnings():
        warnings.simplefilter("error")

        assert user.model_dump(exclude_unset=True) == dumped
        assert json.loads(user.model_dump_json(exclude_unset=True)) == dumped


@pytest.mark.parametrize("deprecated_dump", ["dict", "json"])
def test_the_deprecated_dict_and_json_do_not_warn_with_the_value(deprecated_dump: str) -> None:
    user = _changed_after_validation()

    with pytest.warns(PydanticDeprecatedSince20) as caught:
        getattr(user, deprecated_dump)()

    assert SECRET not in "".join(str(warning.message) for warning in caught)


def test_pydantics_warning_with_the_value_is_there_for_who_asks_for_it() -> None:
    user = _changed_after_validation()

    with pytest.warns(UserWarning, match="Pydantic serializer warnings") as caught:
        user.model_dump(warnings=True)

    assert SECRET in str(caught[0].message)


# --- what keeps every model and method covered -----------------------------------------


def _sdk_models() -> set[type[BaseModel]]:
    for module in pkgutil.walk_packages(permit.__path__, "permit."):
        importlib.import_module(module.name)
    found: set[type[BaseModel]] = set()
    pending: list[type[BaseModel]] = [BaseModel]
    while pending:
        for subclass in pending.pop().__subclasses__():
            if subclass not in found:
                found.add(subclass)
                pending.append(subclass)
    # Leave out the classes pydantic makes for a parametrized generic, such as
    # `RootModel[Union[...]]`, whose module is the SDK's from pydantic 2.14 on: the SDK's
    # models derive from them, but the SDK does not validate with them.
    return {
        model
        for model in found
        if model.__module__.split(".")[0] == "permit"
        and model.__pydantic_generic_metadata__["origin"] is None
    }


def test_every_model_of_the_sdk_is_a_permit_base_model() -> None:
    """A regeneration writes the two email unions as bare ``RootModel``s: a hand fix."""
    models = _sdk_models()

    assert EmailConfigurationCreate in models
    assert sorted(m.__name__ for m in models if not issubclass(m, PermitBaseModel)) == []


def test_every_validate_and_dump_method_of_pydantic_is_overridden() -> None:
    """A pydantic release that adds one fails here, until ``PermitBaseModel`` overrides it."""
    methods = {name for name in dir(BaseModel) if name.startswith(("model_validate", "model_dump"))}

    assert methods >= {
        "model_validate",
        "model_validate_json",
        "model_validate_strings",
        "model_dump",
        "model_dump_json",
    }
    assert methods - set(vars(PermitBaseModel)) == set()
    assert "__init__" in vars(PermitBaseModel)


def test_no_model_of_the_sdk_validates_an_assignment() -> None:
    """Assigning to a field would then validate too, and nothing hides the input of that."""
    validating = [m.__name__ for m in _sdk_models() if m.model_config.get("validate_assignment")]

    assert sorted(validating) == []


class _Inner(PermitBaseModel):
    number: int

    @field_validator("number")
    @classmethod
    def _add_the_context(cls, number: int, info: ValidationInfo) -> int:
        add: int = (info.context or {}).get("add", 0)
        return number + add


class _Outer(PermitBaseModel):
    inner: _Inner


def test_pydantic_still_validates_a_nested_model_itself() -> None:
    """Not through ``__init__``, which would validate it apart, without the caller's context."""
    outer = _Outer.model_validate({"inner": {"number": 1}}, context={"add": 10})

    assert outer.inner.number == 11


# --- what still shows part of the input ------------------------------------------------


def test_limit_a_location_names_the_key_of_the_input_it_is_under() -> None:
    """As in permit 3.x, and in the message: it is how an error says where it is."""
    error = refusal(lambda: parse_as(dict[str, UserRead], {SECRET: {"key": ["user-1"]}}))

    assert error.errors()[0]["loc"][0] == SECRET
    assert [detail["input"] for detail in error.errors()] == [HIDDEN] * error.error_count()


def test_limit_a_parser_message_names_one_character_of_the_input() -> None:
    answer = {"key": "user-1", "id": SECRET}

    details = refusal(lambda: parse_as(UserRead, answer)).errors()

    uuid_error = next(detail for detail in details if detail["type"] == "uuid_parsing")
    # The position counts from 0 from pydantic 2.14 on, from 1 before.
    assert "found `Z` at " in uuid_error["ctx"]["error"]
    assert SECRET not in repr(details)


def test_limit_a_validator_that_is_not_the_sdks_holds_the_input() -> None:
    """A ``TypeAdapter``, a model or a framework of the application's validates its own way."""
    adapter = TypeAdapter(list[UserCreate])

    error = refusal(lambda: adapter.validate_python([{"key": "user-1", "email": SECRET}]))

    assert error.errors()[0]["input"] == SECRET
    assert error.errors(include_input=False)[0]["loc"] == (0, "email")


def test_limit_a_serializer_that_is_not_the_sdks_warns_with_the_value() -> None:
    adapter = TypeAdapter(list[UserCreate])

    with pytest.warns(UserWarning, match="Pydantic serializer warnings") as caught:
        adapter.dump_python([_changed_after_validation()])

    assert SECRET in str(caught[0].message)


def test_limit_the_frames_of_the_traceback_hold_the_arguments() -> None:
    """As for any exception: a traceback printed with each frame's values shows them."""
    error = refusal(lambda: UserCreate(key="user-1", email=SECRET))

    values = [dict(frame.f_locals) for frame, _ in traceback.walk_tb(error.__traceback__)]

    assert SECRET in repr(values)
