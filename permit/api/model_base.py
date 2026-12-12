"""The base class of the SDK's pydantic models, and how the SDK validates with pydantic."""

import functools
import inspect
import sys
from collections.abc import Callable
from typing import (
    TYPE_CHECKING,
    Annotated,
    Any,
    Literal,
    ParamSpec,
    Self,
    TypeVar,
    cast,
    get_args,
    get_origin,
)

from pydantic import BaseModel, ConfigDict, TypeAdapter, ValidationError, validate_call
from pydantic_core import InitErrorDetails, PydanticCustomError

_T = TypeVar("_T")
_P = ParamSpec("_P")
_Method = TypeVar("_Method", bound=Callable[..., Any])

HIDDEN_INPUT = "<hidden>"
"""What a validation error the SDK raises holds in place of each value it refused."""

# pydantic 1's whole message for a refused email address, and the start of pydantic 2's, which
# goes on with email-validator's reason.
_EMAIL_MESSAGE = "value is not a valid email address"

# How the SDK validates: `hide_input_in_errors` keeps the input, which may be an API key, a
# user's Elements token or personal data, out of a ValidationError's message, as pydantic 1's
# messages left it out. That setting reaches neither `errors()` and `json()` nor the reason for
# a refused email address, so the SDK raises a copy of the error without them
# (`_without_input`). `coerce_numbers_to_str` takes a number where a string is expected, such
# as the user key 123 as "123", as pydantic 1 did, so a call that worked with permit 3 sends
# the same request.
_CONFIG = ConfigDict(hide_input_in_errors=True, coerce_numbers_to_str=True)

# What the SDK's validated methods (`@validated_call`) validate their arguments with. The
# argument types with a pattern, such as `permit.api.access_requests.ScopeKey`, select the
# engine that matches it themselves.
VALIDATE_CALL_CONFIG = ConfigDict(hide_input_in_errors=True, coerce_numbers_to_str=True)


_MIGRATION_GUIDE = (
    "https://github.com/permitio/permit-python/blob/main/MIGRATION.md"
    "#m2-subclasses-are-pydantic-2-models"
)

# The attribute pydantic.v1's `@validator` and `@root_validator` each set on the classmethod
# they return, by which pydantic.v1 finds a model's validators, and the pydantic 2 decorator
# that does the same.
_V1_VALIDATORS = (
    ("__validator_config__", "@validator", "@pydantic.field_validator"),
    ("__root_validator_config__", "@root_validator", "@pydantic.model_validator"),
)


def _pydantic_v1_uses(model: type[BaseModel]) -> list[str]:
    """Say what ``model`` defines with pydantic.v1 that pydantic 2 would not apply as it says."""
    # Only code that imports pydantic.v1 loads these, as a `Config` derived from its
    # BaseConfig or a field made with its Field does: the SDK does not import it.
    v1_config = sys.modules.get("pydantic.v1.config")
    v1_fields = sys.modules.get("pydantic.v1.fields")
    uses: list[str] = []
    for attribute, value in vars(model).items():
        if isinstance(value, classmethod):
            uses.extend(
                f"{model.__name__}.{attribute} is a pydantic.v1 {decorator}, which pydantic 2"
                f" does not run. Use {replacement}."
                for marker, decorator, replacement in _V1_VALIDATORS
                if hasattr(value, marker)
            )
        elif (
            attribute == "Config"
            and v1_config is not None
            and isinstance(value, type)
            and issubclass(value, v1_config.BaseConfig)
        ):
            uses.append(
                f"{model.__name__}.Config derives from pydantic.v1's BaseConfig, whose pydantic 1"
                " defaults, such as extra='ignore', pydantic 2 would set over the SDK model's"
                " settings. Set model_config = pydantic.ConfigDict(...)."
            )
    if v1_fields is not None:
        uses.extend(_pydantic_v1_field_uses(model, v1_fields.FieldInfo))
    return uses


def _pydantic_v1_field_uses(model: type[BaseModel], v1_field_info: type) -> list[str]:
    """Say which fields of ``model`` have a pydantic.v1 ``Field(...)``, which pydantic 2 ignores."""
    uses: list[str] = []
    for name, field in model.model_fields.items():
        if isinstance(field.default, v1_field_info):
            uses.append(
                f"{model.__name__}.{name} has a pydantic.v1 Field as its default, which"
                " pydantic 2 would take as the default value itself, without its constraints"
                " or alias. Use pydantic.Field."
            )
        # pydantic moves the metadata of an outer `Annotated` to the field, and keeps an inner
        # one, such as in `Annotated[str, ...] | None`, in the annotation.
        if any(isinstance(item, v1_field_info) for item in field.metadata) or _annotates_with(
            field.annotation, v1_field_info
        ):
            uses.append(
                f"{model.__name__}.{name} has a pydantic.v1 Field in its annotation, which"
                " pydantic 2 ignores, constraints and alias included. Use pydantic.Field."
            )
    return uses


def _annotates_with(annotation: object, metadata_type: type) -> bool:
    """Whether an `Annotated` anywhere in ``annotation`` has metadata of ``metadata_type``."""
    if get_origin(annotation) is Annotated:
        base, *metadata = get_args(annotation)
        if any(isinstance(item, metadata_type) for item in metadata):
            return True
        return _annotates_with(base, metadata_type)
    return any(_annotates_with(arg, metadata_type) for arg in get_args(annotation))


def _without_input(
    error: ValidationError, input_type: Literal["python", "json"] = "python"
) -> ValidationError:
    """A copy of ``error`` that does not hold the values it refused.

    `hide_input_in_errors` keeps the input out of the message only: ``errors()`` and
    ``json()`` of pydantic's own error still return it, for a missing field or argument all
    of what was given beside it. The copy has the same title and traceback, and each of its
    errors the same type, location, message, context and URL, but for the two messages that
    repeat the input: the tag a discriminated union does not know, and the reason for a
    refused email address.

    Args:
        error: The error pydantic raised.
        input_type: ``"json"`` when pydantic validated JSON text or strings, for which it
            words some messages differently.

    Returns:
        The copy, whose ``input`` of every error is ``HIDDEN_INPUT``.
    """
    lines: list[InitErrorDetails] = []
    for detail in error.errors():
        context = detail.get("ctx")
        if "url" not in detail:
            # Not one of pydantic's own error types, which all have a URL, but a
            # PydanticCustomError: its message is already written.
            message = detail["msg"]
            if context is not None and message == f"{_EMAIL_MESSAGE}: {context.get('reason')}":
                # pydantic's error for an EmailStr. The reason is email-validator's, which can
                # quote part of the address, such as the characters it does not allow.
                message, context = _EMAIL_MESSAGE, None
            # pydantic types the type and the message as LiteralString, for text written in
            # code. These are the text it gave for the error.
            custom = PydanticCustomError(detail["type"], message, context)  # ty: ignore[invalid-argument-type]
            lines.append(InitErrorDetails(type=custom, loc=detail["loc"], input=HIDDEN_INPUT))
            continue
        line = InitErrorDetails(type=detail["type"], loc=detail["loc"], input=HIDDEN_INPUT)
        if context is not None:
            if detail["type"] == "union_tag_invalid":
                # The one type of pydantic's whose message and context repeat a whole value
                # of the input: the tag that names no member of a discriminated union.
                context = {**context, "tag": HIDDEN_INPUT}
            line["ctx"] = context
        lines.append(line)
    hidden = ValidationError.from_exception_data(error.title, lines, input_type, hide_input=True)
    return hidden.with_traceback(error.__traceback__)


def _input_hidden(
    input_type: Literal["python", "json"] = "python",
) -> Callable[[Callable[_P, _T]], Callable[_P, _T]]:
    """Make a function that validates raise its ``ValidationError`` without the input.

    The function raises ``_without_input()`` of the error it would have raised, outside the
    ``except`` block that caught it, so that the error with the input is not the
    ``__context__`` of the one without.

    Args:
        input_type: ``"json"`` when the function validates JSON text or strings.

    Returns:
        The decorator.
    """

    def decorator(validate: Callable[_P, _T]) -> Callable[_P, _T]:
        @functools.wraps(validate)
        def validate_hiding_input(*args: _P.args, **kwargs: _P.kwargs) -> _T:
            try:
                return validate(*args, **kwargs)
            except ValidationError as error:
                hidden = _without_input(error, input_type)
            # The error's traceback holds this frame, so the frame must not keep the error:
            # that cycle would keep the arguments until the garbage collector runs.
            try:
                raise hidden
            finally:
                del hidden

        return validate_hiding_input

    return decorator


class PermitBaseModel(BaseModel):
    """The base class of the SDK's models.

    A pydantic 2 model whose validation errors leave out the input. A
    `pydantic.ValidationError` it raises names each failing field and why it failed, but
    leaves out the value, which may be an API key, a token or a user's personal data: its
    message doesn't repeat the value, and what its `errors()` and `json()` return holds
    `"<hidden>"` in place of it. The reason for a refused email address is "value is not a
    valid email address", as with pydantic 1, without email-validator's detail, which can
    quote part of the address. A string field takes a number too, as the string it writes,
    as with pydantic 1. Every model of `permit.api.models` derives from it, as do the SDK's
    own models, such as `PermitConfig`.

    `model_dump()` and `model_dump_json()` do not warn about a field that was set, after the
    model was validated, to a value of another type: they dump it as it is, as pydantic 1
    did. pydantic 2's warning repeats the value; `warnings=True` asks for it.

    The errors and warnings of a validator or serializer that is not the model's own still
    hold the values: those of a `pydantic.TypeAdapter` of the model, of a model of yours with
    a field of this one, or of a framework that validates a request as this model. So does
    the error of an assignment to a subclass whose `model_config` sets `validate_assignment`,
    in its `errors()` and `json()`, or `frozen`, in its message too.

    A subclass that uses pydantic.v1's `@validator` or `@root_validator`, has a `Config`
    derived from pydantic.v1's `BaseConfig`, or a field with a pydantic.v1 `Field(...)` as
    its default or in its annotation, raises TypeError when it is created: pydantic 2 does
    not run those validators, would set all of pydantic 1's defaults from that `Config`, and
    would take that `Field` object itself as the default, or ignore it in an annotation, so
    the subclass would not validate as its code says. A `Field` in an annotation that
    pydantic can resolve only later, when the model is rebuilt, such as one that names a
    class defined further down, is not found.
    """

    model_config = _CONFIG

    @classmethod
    def __pydantic_init_subclass__(cls, **kwargs: Any) -> None:
        uses = _pydantic_v1_uses(cls)
        if uses:
            raise TypeError(
                "\n".join(
                    [
                        (
                            f"{cls.__name__} cannot subclass a permit model, a pydantic 2 model,"
                            " with pydantic.v1's validators, config or fields:"
                        ),
                        *(f"- {use}" for use in uses),
                        f"See M2 in permit's migration guide: {_MIGRATION_GUIDE}",
                    ]
                )
            )
        super().__pydantic_init_subclass__(**kwargs)

    # Every way pydantic validates into a model but assignment, which pydantic does only when
    # a subclass sets `validate_assignment`, and so raises a ValidationError that holds the
    # input, and the two ways it dumps one, which warn with a value. The deprecated
    # `parse_obj`, `parse_file`, `from_orm` and `validate` raise theirs through
    # `model_validate`, and `dict` and `json` dump through these two. Each override takes
    # what it is given and passes it on, since pydantic's parameters differ between the
    # releases the SDK supports, and is defined only at runtime, so that type checkers keep
    # reading pydantic's signatures.
    if not TYPE_CHECKING:

        @_input_hidden()
        def __init__(self, /, *args: Any, **data: Any) -> None:
            """Validate as pydantic does, and leave the input out of the error."""
            super().__init__(*args, **data)

        # pydantic's mark of its own `__init__`. Without it pydantic calls `__init__` for
        # every model it validates, a nested one and one given to `model_validate` included.
        __init__.__pydantic_base_init__ = True
        # pydantic builds a model's signature, which FastAPI's `Depends()`, `help()` and IDEs
        # read, from that of its `__init__`: without this one, each would take `*args`.
        __init__.__signature__ = inspect.signature(BaseModel.__init__)

        @classmethod
        @_input_hidden()
        def model_validate(cls, *args: Any, **kwargs: Any) -> Self:
            """Validate as pydantic does, and leave the input out of the error."""
            return super().model_validate(*args, **kwargs)

        @classmethod
        @_input_hidden("json")
        def model_validate_json(cls, *args: Any, **kwargs: Any) -> Self:
            """Validate as pydantic does, and leave the input out of the error."""
            return super().model_validate_json(*args, **kwargs)

        @classmethod
        @_input_hidden("json")
        def model_validate_strings(cls, *args: Any, **kwargs: Any) -> Self:
            """Validate as pydantic does, and leave the input out of the error."""
            return super().model_validate_strings(*args, **kwargs)

        @classmethod
        @_input_hidden()
        def parse_raw(cls, *args: Any, **kwargs: Any) -> Self:
            """Validate as pydantic does, and leave the input out of the error.

            Deprecated by pydantic, which says what to call instead in the warning it issues.
            For text that is not JSON it raises an error of its own, with the whole text as
            the input.
            """
            return super().parse_raw(*args, **kwargs)

        def model_dump(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
            """Dump as pydantic does, without its warning for a value of another type."""
            kwargs.setdefault("warnings", False)
            return super().model_dump(*args, **kwargs)

        def model_dump_json(self, *args: Any, **kwargs: Any) -> str:
            """Dump as pydantic does, without its warning for a value of another type."""
            kwargs.setdefault("warnings", False)
            return super().model_dump_json(*args, **kwargs)


def validated_call(method: _Method) -> _Method:
    """Validate the arguments of an SDK method, and keep them out of the error.

    pydantic's ``validate_call`` with ``VALIDATE_CALL_CONFIG``, except that the
    ``ValidationError`` holds ``HIDDEN_INPUT`` in place of each argument it refused, and of
    all the arguments when one is missing.

    Args:
        method: An ``async def`` method. pydantic validates its arguments when the coroutine
            runs.

    Returns:
        ``method``, validating.

    Raises:
        TypeError: If ``method`` is not an ``async def`` function.
    """
    if not inspect.iscoroutinefunction(method):
        msg = f"validated_call takes an async def function, not {method!r}."
        raise TypeError(msg)
    validated = validate_call(config=VALIDATE_CALL_CONFIG)(method)

    @functools.wraps(validated)
    async def call_hiding_input(*args: Any, **kwargs: Any) -> object:
        try:
            return await validated(*args, **kwargs)
        except ValidationError as error:
            hidden = _without_input(error)
        # Outside the `except` block, and dropped from this frame, as in `_input_hidden()`.
        try:
            raise hidden
        finally:
            del hidden

    return cast("_Method", call_hiding_input)


# The validator of each type `parse_as` was given: building one for a `list[...]` of models
# takes ten times as long as parsing a short answer with it, or more, and the SDK parses the
# same few types again and again.
_ADAPTERS: dict[object, TypeAdapter[Any]] = {}


def _adapter(type_: object) -> TypeAdapter[Any]:
    adapter = _ADAPTERS.get(type_)
    if adapter is None:
        if isinstance(type_, type) and issubclass(type_, BaseModel):
            # The model's own config applies, and pydantic refuses a second one for a model.
            adapter = TypeAdapter(type_)
        else:
            adapter = TypeAdapter(type_, config=_CONFIG)
        _ADAPTERS[type_] = adapter
    return adapter


@_input_hidden()
def parse_as(type_: type[_T], value: object) -> _T:
    """Validate ``value``, such as a decoded JSON answer, as ``type_``.

    Args:
        type_: A model, or a type built from models, such as ``list[UserRead]``.
        value: What to validate.

    Returns:
        ``value`` as ``type_``.

    Raises:
        pydantic.ValidationError: If ``value`` is not a valid ``type_``. It holds
            ``HIDDEN_INPUT`` in place of each value it refused.
    """
    return cast("_T", _adapter(type_).validate_python(value))
