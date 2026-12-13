# copied from fastapi.encoders
import dataclasses
import datetime as dt
import functools
import sys
from collections import defaultdict, deque
from collections.abc import Callable
from decimal import Decimal
from enum import Enum
from ipaddress import (
    IPv4Address,
    IPv4Interface,
    IPv4Network,
    IPv6Address,
    IPv6Interface,
    IPv6Network,
)
from pathlib import Path, PurePath
from re import Pattern
from types import GeneratorType
from typing import (  # noqa: UP035 - public alias below
    Any,
    Dict,
    Set,
    Union,
    get_args,
)
from uuid import UUID

from pydantic import (
    AnyUrl,
    BaseModel,
    NameEmail,
    PlainSerializer,
    RootModel,
    SecretBytes,
    SecretStr,
    WrapSerializer,
)


def isoformat(o: dt.date | dt.time) -> str:
    """Encode a date or time in ISO 8601 format."""
    return o.isoformat()


def decimal_encoder(dec_value: Decimal) -> int | float:
    """Encodes a Decimal as int if there's no exponent, otherwise float.

    This is useful when we use ConstrainedDecimal to represent Numeric(x,0)
    where an integer (but not int typed) is used. Encoding this as a float
    results in failed round-tripping between encode and parse.
    Our Id type is a prime example of this.

    Raises:
        TypeError: If ``dec_value`` is NaN or infinite. JSON has no such values, so
            encoding one would send the API an invalid request body.

    Examples:
        ```pycon
        >>> decimal_encoder(Decimal("1.0"))
        1.0

        >>> decimal_encoder(Decimal("1"))
        1

        ```
    """
    exponent = dec_value.as_tuple().exponent
    if not isinstance(exponent, int):
        msg = f"{dec_value!r} is not JSON serializable: JSON has no NaN or Infinity"
        raise TypeError(msg)
    if exponent >= 0:
        return int(dec_value)
    return float(dec_value)


def _masked_bytes(secret: SecretBytes) -> str:
    """The mask 3.x sent for a SecretBytes, where pydantic 2's str() writes it as b'...'."""
    return "**********" if secret.get_secret_value() else ""


# Public alias; runtime object kept identical (a `typing` generic, not a builtin one).
IncEx = Union[Set[int], Set[str], Dict[int, Any], Dict[str, Any]]  # noqa: UP006, UP007
ENCODERS_BY_TYPE: dict[type[Any], Callable[[Any], Any]] = {
    bytes: lambda o: o.decode(),
    dt.date: isoformat,
    dt.datetime: isoformat,
    dt.time: isoformat,
    dt.timedelta: lambda td: td.total_seconds(),
    Decimal: decimal_encoder,
    Enum: lambda o: o.value,
    frozenset: list,
    deque: list,
    GeneratorType: list,
    IPv4Address: str,
    IPv4Interface: str,
    IPv4Network: str,
    IPv6Address: str,
    IPv6Interface: str,
    IPv6Network: str,
    NameEmail: str,
    Path: str,
    Pattern: lambda o: o.pattern,
    SecretBytes: _masked_bytes,
    SecretStr: str,
    set: list,
    UUID: str,
    AnyUrl: str,
}


def generate_encoders_by_class_tuples(
    type_encoder_map: dict[Any, Callable[[Any], Any]],
) -> dict[Callable[[Any], Any], tuple[Any, ...]]:
    """Invert a type -> encoder map into encoder -> tuple of types, for `isinstance` checks."""
    encoders_by_class_tuples: dict[Callable[[Any], Any], tuple[Any, ...]] = defaultdict(tuple)
    for type_, encoder in type_encoder_map.items():
        encoders_by_class_tuples[encoder] += (type_,)
    return encoders_by_class_tuples


encoders_by_class_tuples = generate_encoders_by_class_tuples(ENCODERS_BY_TYPE)

# Value types 3.x encoded as str: pydantic.v1's, which a caller's own pydantic 1 models still
# use, and pydantic 2's deprecated Color, whose module once held pydantic 1's. The SDK never
# imports their modules: a value of one exists only once the caller's code has imported it.
_STR_TYPES_THE_SDK_DOES_NOT_IMPORT = (
    ("pydantic.v1.types", "SecretStr"),
    ("pydantic.v1.types", "SecretBytes"),
    ("pydantic.v1.networks", "NameEmail"),
    ("pydantic.v1.color", "Color"),
    ("pydantic.color", "Color"),
)


def _loaded(module: str, name: str) -> Any:
    """``module.name`` if ``module`` is imported already, else None. Imports nothing."""
    return getattr(sys.modules.get(module), name, None)


def _loaded_str_types() -> tuple[type, ...]:
    loaded = (_loaded(module, name) for module, name in _STR_TYPES_THE_SDK_DOES_NOT_IMPORT)
    return tuple(type_ for type_ in loaded if type_ is not None)


def _is_pydantic_v1_model(obj: Any) -> bool:
    v1_model = _loaded("pydantic.v1.main", "BaseModel")
    return v1_model is not None and isinstance(obj, v1_model)


def _is_model(obj: Any) -> bool:
    return isinstance(obj, BaseModel) or _is_pydantic_v1_model(obj)


def _model_types() -> tuple[type, ...]:
    """The BaseModel of pydantic 2, and of pydantic.v1 if the caller's code imported it."""
    v1_model = _loaded("pydantic.v1.main", "BaseModel")
    return (BaseModel,) if v1_model is None else (BaseModel, v1_model)


_SCALARS = frozenset({str, int, float, bool, type(None)})


def jsonable_encoder(
    obj: Any,
    *,
    include: IncEx | None = None,
    exclude: IncEx | None = None,
    by_alias: bool = True,
    exclude_unset: bool = False,
    exclude_defaults: bool = False,
    exclude_none: bool = False,
    custom_encoder: dict[Any, Callable[[Any], Any]] | None = None,
    sqlalchemy_safe: bool = True,
) -> Any:
    """Convert any object to something that can be encoded in JSON.

    This is used internally by FastAPI to make sure anything you return can be
    encoded as JSON before it is sent to the client.

    You can also use it yourself, for example to convert objects before saving them
    in a database that supports only JSON.

    A model, pydantic 2's or pydantic.v1's, is encoded with the `json_encoders` of its config,
    and `custom_encoder` wins over them. A model that another model holds is encoded as part of
    that model, with that model's `json_encoders` and not its own, as permit 3.x did. Each
    pydantic 2 model is dumped by its own class, with that class's serializers, also where a
    field declares one of its base classes.

    Read more about it in the
    [FastAPI docs for JSON Compatible Encoder](https://fastapi.tiangolo.com/tutorial/encoder/).
    """
    return _encode(
        obj,
        include=include,
        exclude=exclude,
        by_alias=by_alias,
        exclude_unset=exclude_unset,
        exclude_defaults=exclude_defaults,
        exclude_none=exclude_none,
        custom_encoder=custom_encoder or {},
        sqlalchemy_safe=sqlalchemy_safe,
        in_model=False,
    )


def _encode(
    obj: Any,
    *,
    include: IncEx | None = None,
    exclude: IncEx | None = None,
    by_alias: bool = True,
    exclude_unset: bool = False,
    exclude_defaults: bool = False,
    exclude_none: bool = False,
    custom_encoder: dict[Any, Callable[[Any], Any]],
    sqlalchemy_safe: bool = True,
    in_model: bool,
) -> Any:
    """`jsonable_encoder`'s work. ``in_model``: ``obj`` is part of a model being encoded."""
    # A model another model holds is dumped as part of it, as pydantic 1 dumped it in 3.x,
    # before any encoder could see the model itself.
    if custom_encoder and not (in_model and _is_model(obj)):
        if type(obj) in custom_encoder:
            return custom_encoder[type(obj)](obj)
        for encoder_type, encoder_instance in custom_encoder.items():
            if isinstance(obj, encoder_type):
                return encoder_instance(obj)
    if include is not None and not isinstance(include, (set, dict)):
        include = set(include)  # type: ignore[unreachable] # defensive, as upstream
    if exclude is not None and not isinstance(exclude, (set, dict)):
        exclude = set(exclude)  # type: ignore[unreachable] # defensive, as upstream
    if isinstance(obj, BaseModel) or _is_pydantic_v1_model(obj):
        # 3.x applied the json_encoders of the model it was given, which pydantic 2 applies in
        # JSON mode only, under the caller's custom_encoder. Those of a model the model holds
        # did not apply: pydantic 1 had dumped it to a dict already.
        own_encoders = {} if in_model else _json_encoders(obj)
        obj_dict = _model_dump(
            obj,
            include=include,
            exclude=exclude,
            by_alias=by_alias,
            exclude_unset=exclude_unset,
            exclude_none=exclude_none,
            exclude_defaults=exclude_defaults,
        )
        return _encode(
            obj_dict,
            # A model left in the dump, see `_dump`, is dumped as the model holding it was.
            by_alias=by_alias,
            exclude_unset=exclude_unset,
            exclude_none=exclude_none,
            exclude_defaults=exclude_defaults,
            custom_encoder={**own_encoders, **custom_encoder},
            sqlalchemy_safe=sqlalchemy_safe,
            in_model=True,
        )
    if dataclasses.is_dataclass(obj):
        # A dataclass class (not an instance) also gets here, and asdict() raises
        # TypeError for it, as it always has; skipping the class instead would change
        # the error the caller sees.
        obj_dict = dataclasses.asdict(obj)  # type: ignore[arg-type]
        return _encode(
            obj_dict,
            include=include,
            exclude=exclude,
            by_alias=by_alias,
            exclude_unset=exclude_unset,
            exclude_defaults=exclude_defaults,
            exclude_none=exclude_none,
            custom_encoder=custom_encoder,
            sqlalchemy_safe=sqlalchemy_safe,
            in_model=in_model,
        )
    if isinstance(obj, Enum):
        return obj.value
    if isinstance(obj, PurePath):
        return str(obj)
    if isinstance(obj, (str, int, float, type(None))):
        return obj
    if isinstance(obj, dict):
        encoded_dict = {}
        allowed_keys = set(obj.keys())
        if include is not None:
            allowed_keys &= set(include)
        if exclude is not None:
            allowed_keys -= set(exclude)
        for key, value in obj.items():
            if (
                (not sqlalchemy_safe or (not isinstance(key, str)) or (not key.startswith("_sa")))
                and (value is not None or not exclude_none)
                and key in allowed_keys
            ):
                encoded_key = _encode(
                    key,
                    by_alias=by_alias,
                    exclude_unset=exclude_unset,
                    exclude_none=exclude_none,
                    custom_encoder=custom_encoder,
                    sqlalchemy_safe=sqlalchemy_safe,
                    in_model=in_model,
                )
                encoded_value = _encode(
                    value,
                    by_alias=by_alias,
                    exclude_unset=exclude_unset,
                    exclude_none=exclude_none,
                    custom_encoder=custom_encoder,
                    sqlalchemy_safe=sqlalchemy_safe,
                    in_model=in_model,
                )
                encoded_dict[encoded_key] = encoded_value
        return encoded_dict
    if isinstance(obj, (list, set, frozenset, GeneratorType, tuple, deque)):
        return [
            _encode(
                item,
                include=include,
                exclude=exclude,
                by_alias=by_alias,
                exclude_unset=exclude_unset,
                exclude_defaults=exclude_defaults,
                exclude_none=exclude_none,
                custom_encoder=custom_encoder,
                sqlalchemy_safe=sqlalchemy_safe,
                in_model=in_model,
            )
            for item in obj
        ]

    if type(obj) in ENCODERS_BY_TYPE:
        return ENCODERS_BY_TYPE[type(obj)](obj)
    for encoder, classes_tuple in encoders_by_class_tuples.items():
        if isinstance(obj, classes_tuple):
            return encoder(obj)
    if isinstance(obj, _loaded_str_types()):
        return str(obj)

    try:
        data = dict(obj)
    except Exception as e:  # noqa: BLE001 - any failure falls back to vars(), as upstream
        errors: list[Exception] = []
        errors.append(e)
        try:
            data = vars(obj)
        except Exception as e:
            errors.append(e)
            raise ValueError(errors) from e
    return _encode(
        data,
        include=include,
        exclude=exclude,
        by_alias=by_alias,
        exclude_unset=exclude_unset,
        exclude_defaults=exclude_defaults,
        exclude_none=exclude_none,
        custom_encoder=custom_encoder,
        sqlalchemy_safe=sqlalchemy_safe,
        in_model=in_model,
    )


def _json_encoders(model: Any) -> dict[Any, Callable[[Any], Any]]:
    """The `json_encoders` of a pydantic 2 or a pydantic.v1 model's config."""
    if isinstance(model, BaseModel):
        return dict(model.model_config.get("json_encoders") or {})
    return dict(model.__config__.json_encoders)


def _model_dump(model: Any, **options: Any) -> Any:
    """A pydantic 2 or a pydantic.v1 model as a dict, or as its root value for a root model."""
    if isinstance(model, BaseModel):
        return _dump(model, **options)
    # A caller's pydantic.v1 model, dumped as 3.x dumped it: its own `.dict()`, which dumps the
    # pydantic.v1 models it holds too, and a root model's `__root__` value.
    dumped = model.dict(**options)
    return dumped.get("__root__", dumped)


def _dump(model: BaseModel, **options: Any) -> Any:
    """A pydantic 2 model dumped by its own class, and each model it holds by that model's own.

    Python mode, not JSON mode: the values keep their Python types, and the encoders above
    write them as the SDK always has, such as a datetime with isoformat() and a timedelta as
    seconds, where pydantic's JSON mode would write "Z" and "PT1S". A RootModel dumps to its
    root value. `warnings=False`: a field the caller set after validation to a value of another
    type is dumped as it is and encoded above, as pydantic 1 did, without pydantic 2's warning,
    which repeats the value.

    pydantic dumps a model that a field holds by the field's declared class, so an instance of
    a caller's subclass would lose the fields and the serializers the subclass adds. A field
    that holds such a model, at any depth, is left in the dump as it is, for `_encode` to dump
    each model in it by its own class, as pydantic 1 did. pydantic's `serialize_as_any` would
    do that too, but under it pydantic 2.12.0 skips a `@field_serializer`, and 2.12.0 and later
    skip a `PlainSerializer` or `WrapSerializer` in `Annotated`. pydantic still dumps the field
    when the model's class has a serializer for it or for the whole model, and, with
    `serialize_as_any`, when `include` or `exclude` reach into it, since only pydantic applies
    their nested part.
    """
    dumped = model.model_dump(**options, warnings=False)
    fields = _fields_without_serializer(type(model))
    if fields is None:
        return dumped
    model_types = _model_types()
    reached = _reached_into(options["include"], options["exclude"])
    if isinstance(model, RootModel):
        if (
            reached
            or not fields
            or not _dumped_by_another_class(model.root, fields[0][2], model_types)
        ):
            return dumped
        return model.root
    as_any: dict[str, Any] | None = None
    for name, alias, declared in fields:
        key = alias if options["by_alias"] else name
        if key not in dumped:
            continue
        value = getattr(model, name)
        if not _dumped_by_another_class(value, declared, model_types):
            continue
        if name in reached:
            as_any = as_any or model.model_dump(**options, serialize_as_any=True, warnings=False)
            dumped[key] = as_any[key]
        else:
            dumped[key] = value
    return dumped


def _dumped_by_another_class(
    value: Any, declared: frozenset[type], model_types: tuple[type, ...]
) -> bool:
    """Whether pydantic would dump a model in ``value`` by a class other than its own.

    ``declared``: the model classes the annotation of the field holding ``value`` names. pydantic
    dumps an instance of one of them by its class, and an instance of any other class, such as
    a subclass, by a declared one, or, in an `Any` field, as it does a value of a type it does
    not know.
    """
    if type(value) in _SCALARS:
        return False
    if isinstance(value, model_types):
        if not isinstance(value, BaseModel) or type(value) not in declared:
            return True
        fields = _fields_without_serializer(type(value))
        if fields is None:
            return False
        for name, _, inner in fields:
            if _dumped_by_another_class(getattr(value, name), inner, model_types):
                return True
        return False
    if isinstance(value, dict):
        value = value.values()
    elif not isinstance(value, (list, tuple, set, frozenset, deque)):
        return False
    # A loop, not any() over a generator, which is slower: this runs for each value of a body.
    for item in value:  # noqa: SIM110
        if _dumped_by_another_class(item, declared, model_types):
            return True
    return False


@functools.lru_cache(maxsize=1024)
def _fields_without_serializer(
    cls: type[BaseModel],
) -> tuple[tuple[str, str, frozenset[type]], ...] | None:
    """Each field of ``cls`` that it has no serializer for.

    As its name, its key in a dump by alias, and the model classes its annotation names. None
    if ``cls`` has a serializer for the whole model.
    """
    if cls.__pydantic_decorators__.model_serializers:
        return None
    return tuple(
        (
            name,
            field.serialization_alias or field.alias or name,
            _models_named(field.annotation),
        )
        for name, field in cls.model_fields.items()
        if not _serializes(cls, name, field)
    )


def _models_named(annotation: Any) -> frozenset[type]:
    """The pydantic 2 model classes ``annotation`` names, itself or in an annotation it holds."""
    found: set[type] = set()
    pending = [annotation]
    while pending:
        item = pending.pop()
        if isinstance(item, type) and issubclass(item, BaseModel):
            found.add(item)
        pending.extend(get_args(item))
    return frozenset(found)


def _serializes(cls: type[BaseModel], name: str, field: Any) -> bool:
    """Whether ``cls`` serializes its field ``name`` with a serializer of its own."""
    for decorator in cls.__pydantic_decorators__.field_serializers.values():
        if name in decorator.info.fields or "*" in decorator.info.fields:
            return True
    return any(_names_a_serializer(item) for item in (*field.metadata, field.annotation))


def _names_a_serializer(annotation: Any) -> bool:
    """Whether ``annotation``, or one it holds, is a `PlainSerializer` or a `WrapSerializer`."""
    if isinstance(annotation, (PlainSerializer, WrapSerializer)):
        return True
    return any(_names_a_serializer(arg) for arg in get_args(annotation))


def _reached_into(*specs: IncEx | None) -> set[Any]:
    """The fields that an `include` or `exclude` reaches into, rather than names whole."""
    return {
        name
        for spec in specs
        if isinstance(spec, dict)
        for name, nested in spec.items()
        if nested is not True and nested is not ...
    }
