# copied from fastapi.encoders
import dataclasses
import datetime as dt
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
    TYPE_CHECKING,
    Any,
    Dict,
    Literal,
    Set,
    Union,
)
from uuid import UUID

from permit.utils.pydantic_version import PYDANTIC_VERSION

if TYPE_CHECKING:
    # The v1 API is what runs under either pydantic major, so type-check against it.
    from pydantic.types import SecretBytes as Pydantic2SecretBytes
    from pydantic.types import SecretStr as Pydantic2SecretStr
    from pydantic.v1 import BaseModel
    from pydantic.v1.color import Color
    from pydantic.v1.networks import AnyUrl, NameEmail
    from pydantic.v1.types import SecretBytes, SecretStr
elif PYDANTIC_VERSION < (2, 0):
    from pydantic import BaseModel
    from pydantic.color import Color
    from pydantic.networks import AnyUrl, NameEmail
    from pydantic.types import SecretBytes, SecretStr
else:
    # A caller's own secrets are pydantic 2's classes, not the v1 ones the SDK's models use.
    from pydantic.types import SecretBytes as Pydantic2SecretBytes
    from pydantic.types import SecretStr as Pydantic2SecretStr
    from pydantic.v1 import BaseModel
    from pydantic.v1.color import Color
    from pydantic.v1.networks import AnyUrl, NameEmail
    from pydantic.v1.types import SecretBytes, SecretStr


def _model_dump(model: BaseModel, mode: Literal["json", "python"] = "json", **kwargs: Any) -> Any:  # noqa: ARG001 - `mode` is absorbed on purpose
    """Serialize a model to a dict.

    Both pydantic majors take the same path: the SDK's models are always v1
    models (under pydantic 2.x they come from the pydantic.v1 shim), so
    ``.dict()`` is correct either way. This used to be defined identically in
    both arms of the version split.

    ``mode`` is accepted and deliberately ignored. It exists to ABSORB the
    argument callers pass in pydantic-v2 style: v1's ``.dict()`` has no such
    keyword, so letting ``mode`` fall through into ``**kwargs`` raises
    ``TypeError: BaseModel.dict() got an unexpected keyword argument 'mode'``.
    """
    return model.dict(**kwargs)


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


def _masked_secret(secret: "Pydantic2SecretBytes | Pydantic2SecretStr") -> str:
    """A pydantic 2 secret as str() gives a pydantic.v1 one: ten asterisks, or "" when empty.

    pydantic 2's own str() gives "b'**********'" for a SecretBytes.
    """
    return "**********" if secret.get_secret_value() else ""


# Public alias; runtime object kept identical (a `typing` generic, not a builtin one).
IncEx = Union[Set[int], Set[str], Dict[int, Any], Dict[str, Any]]  # noqa: UP006, UP007
ENCODERS_BY_TYPE: dict[type[Any], Callable[[Any], Any]] = {
    bytes: lambda o: o.decode(),
    Color: str,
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
    SecretBytes: str,
    SecretStr: str,
    set: list,
    UUID: str,
    AnyUrl: str,
}
# Without these, the encoder would send a pydantic 2 secret's fields, its value among them.
if PYDANTIC_VERSION >= (2, 0):
    ENCODERS_BY_TYPE[Pydantic2SecretBytes] = _masked_secret
    ENCODERS_BY_TYPE[Pydantic2SecretStr] = _masked_secret


def generate_encoders_by_class_tuples(
    type_encoder_map: dict[Any, Callable[[Any], Any]],
) -> dict[Callable[[Any], Any], tuple[Any, ...]]:
    """Invert a type -> encoder map into encoder -> tuple of types, for `isinstance` checks."""
    encoders_by_class_tuples: dict[Callable[[Any], Any], tuple[Any, ...]] = defaultdict(tuple)
    for type_, encoder in type_encoder_map.items():
        encoders_by_class_tuples[encoder] += (type_,)
    return encoders_by_class_tuples


encoders_by_class_tuples = generate_encoders_by_class_tuples(ENCODERS_BY_TYPE)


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

    Read more about it in the
    [FastAPI docs for JSON Compatible Encoder](https://fastapi.tiangolo.com/tutorial/encoder/).
    """
    custom_encoder = custom_encoder or {}
    if custom_encoder:
        if type(obj) in custom_encoder:
            return custom_encoder[type(obj)](obj)
        for encoder_type, encoder_instance in custom_encoder.items():
            if isinstance(obj, encoder_type):
                return encoder_instance(obj)
    if include is not None and not isinstance(include, (set, dict)):
        include = set(include)  # type: ignore[unreachable] # defensive, as upstream
    if exclude is not None and not isinstance(exclude, (set, dict)):
        exclude = set(exclude)  # type: ignore[unreachable] # defensive, as upstream
    if isinstance(obj, BaseModel):
        encoders = getattr(obj.__config__, "json_encoders", {})
        if custom_encoder:
            encoders.update(custom_encoder)

        obj_dict = _model_dump(
            obj,
            mode="json",
            include=include,
            exclude=exclude,
            by_alias=by_alias,
            exclude_unset=exclude_unset,
            exclude_none=exclude_none,
            exclude_defaults=exclude_defaults,
        )
        if "__root__" in obj_dict:
            obj_dict = obj_dict["__root__"]
        return jsonable_encoder(
            obj_dict,
            exclude_none=exclude_none,
            exclude_defaults=exclude_defaults,
            # Only needed while pydantic v1 is supported.
            custom_encoder=encoders,
            sqlalchemy_safe=sqlalchemy_safe,
        )
    if dataclasses.is_dataclass(obj):
        # A dataclass class (not an instance) also gets here, and asdict() raises
        # TypeError for it, as it always has; skipping the class instead would change
        # the error the caller sees.
        obj_dict = dataclasses.asdict(obj)  # type: ignore[arg-type]
        return jsonable_encoder(
            obj_dict,
            include=include,
            exclude=exclude,
            by_alias=by_alias,
            exclude_unset=exclude_unset,
            exclude_defaults=exclude_defaults,
            exclude_none=exclude_none,
            custom_encoder=custom_encoder,
            sqlalchemy_safe=sqlalchemy_safe,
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
                encoded_key = jsonable_encoder(
                    key,
                    by_alias=by_alias,
                    exclude_unset=exclude_unset,
                    exclude_none=exclude_none,
                    custom_encoder=custom_encoder,
                    sqlalchemy_safe=sqlalchemy_safe,
                )
                encoded_value = jsonable_encoder(
                    value,
                    by_alias=by_alias,
                    exclude_unset=exclude_unset,
                    exclude_none=exclude_none,
                    custom_encoder=custom_encoder,
                    sqlalchemy_safe=sqlalchemy_safe,
                )
                encoded_dict[encoded_key] = encoded_value
        return encoded_dict
    if isinstance(obj, (list, set, frozenset, GeneratorType, tuple, deque)):
        return [
            jsonable_encoder(
                item,
                include=include,
                exclude=exclude,
                by_alias=by_alias,
                exclude_unset=exclude_unset,
                exclude_defaults=exclude_defaults,
                exclude_none=exclude_none,
                custom_encoder=custom_encoder,
                sqlalchemy_safe=sqlalchemy_safe,
            )
            for item in obj
        ]

    if type(obj) in ENCODERS_BY_TYPE:
        return ENCODERS_BY_TYPE[type(obj)](obj)
    for encoder, classes_tuple in encoders_by_class_tuples.items():
        if isinstance(obj, classes_tuple):
            return encoder(obj)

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
    return jsonable_encoder(
        data,
        include=include,
        exclude=exclude,
        by_alias=by_alias,
        exclude_unset=exclude_unset,
        exclude_defaults=exclude_defaults,
        exclude_none=exclude_none,
        custom_encoder=custom_encoder,
        sqlalchemy_safe=sqlalchemy_safe,
    )
