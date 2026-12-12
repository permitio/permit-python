"""Record what permit 3.2.0 sends and returns for each case of tests/wire_compat.py.

tests/test_wire_compat_offline.py compares this checkout with the record in
tests/fixtures/wire_compat_3_2_0.json, and fails while a case of ``CASES`` has none. Add a
case at the end of ``CASES``, then record with permit 3.2.0 from PyPI, once on pydantic 1 and
once on pydantic 2, whose ``pydantic.v1`` layer 3.2.0's models ran on:

```sh
uv venv --python 3.12 /tmp/p320
uv pip install --python /tmp/p320 --exclude-newer-package permit=false permit==3.2.0
uv venv --python 3.12 /tmp/p320-1
uv pip install --python /tmp/p320-1 --exclude-newer-package permit=false permit==3.2.0 'pydantic<2'
/tmp/p320/bin/python -I scripts/record_wire_compat.py /tmp/record.json
/tmp/p320-1/bin/python -I scripts/record_wire_compat.py /tmp/record-1.json
cmp /tmp/record.json /tmp/record-1.json && cp /tmp/record.json tests/fixtures/wire_compat_3_2_0.json
```

``--exclude-newer-package permit=false`` exempts permit 3.2.0 from the 7-day cooldown in
pyproject.toml, which ``uv pip`` applies too. ``-I`` keeps this checkout's ``permit`` off
``sys.path``, so the installed 3.2.0 runs. The two records must be the same file; a case whose
body depends on the pydantic major has no single 3.2.0 answer, and belongs in a test of its
own. The diff of the fixture then holds only the new cases: a change to a recorded one means
the case changed.

A case that gives no response of its own is answered with one made from its method's return
annotation, with permit 3.2.0's models: every field filled, an extra field on every object,
datetimes in three spellings and a URL with no path.
"""

import datetime as dt
import enum
import importlib.util
import inspect
import itertools
import json
import sys
import types
import typing
import uuid
from pathlib import Path
from typing import Any

from pydantic.v1 import AnyUrl, BaseModel, ConstrainedStr
from pydantic.v1.networks import EmailStr

import permit
import permit.api.api_client

WIRE_COMPAT = Path(__file__).resolve().parents[1] / "tests" / "wire_compat.py"
DEPTH = 4
DATETIMES = ["2026-01-02T03:04:05Z", "2026-01-02T03:04:05.123456+02:00", "2026-01-02T03:04:05"]
# A value for each regular expression a constrained string of 3.2.0's models has.
PATTERNS = {
    r"^[A-Za-z0-9\-_]+$": "key_1-a",
    r"^[A-Za-z0-9|@+\-\._]+$": "user@ex.co",
    r"^.+:.+$": "type:key",
    r"^[A-Za-z0-9\.\-\_\ ]+$": "Name 1.0",
    r"^[a-z0-9-]{2,}": "ab-1",
    r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:-((?:0|[1-9]\d*|\d*[a-zA-Z-][0-9a-zA-Z-]*)(?:\.(?:0|[1-9]\d*|\d*[a-zA-Z-][0-9a-zA-Z-]*))*))?(?:\+([0-9a-zA-Z-]+(?:\.[0-9a-zA-Z-]+)*))?$": "1.2.3",  # noqa: E501 - one pattern
    r"^https://[a-zA-Z0-9\-\.]+\.[a-zA-Z]{2,3}(/\S*)?$": "https://jwks.example.com/keys",
}
_datetimes = itertools.count()


def model_fields(value: object) -> dict[str, Any] | None:
    """A pydantic.v1 model's class name, declared field values, set fields and extra fields."""
    if not isinstance(value, BaseModel):
        return None
    fields = type(value).__fields__
    return {
        "model": type(value).__name__,
        "fields": {name: getattr(value, name) for name in fields},
        "set": [name for name in value.__fields_set__ if name in fields],
        "extra": {k: v for k, v in value.__dict__.items() if k not in fields},
    }


def example(tp: object, name: str, depth: int = 0) -> object:  # noqa: C901, PLR0911, PLR0912 - one branch per kind of type
    """A JSON value the API could answer for type ``tp`` of a field or return named ``name``."""
    origin = typing.get_origin(tp)
    args = typing.get_args(tp)
    if tp is type(None):
        return None
    if origin in (typing.Union, types.UnionType):
        members = [a for a in args if a is not type(None)]
        return example(members[0], name, depth)
    if origin is typing.Literal:
        return args[0]
    if origin in (list, set, tuple):
        return [example(args[0], name, depth)] if args else ["item"]
    if origin is dict:
        return {"k1": example(args[1], name, depth)} if args else {"k1": "v1"}
    if tp is Any:
        return {"any": [1, "two", None, 3.5, True]}
    if not isinstance(tp, type):
        msg = f"no example for {tp!r} ({name})"
        raise TypeError(msg)
    if issubclass(tp, BaseModel):
        return model_example(tp, name, depth)
    if issubclass(tp, enum.Enum):
        return next(iter(tp)).value
    if issubclass(tp, bool):
        return True
    if issubclass(tp, int):
        return 3
    if issubclass(tp, float):
        return 1.5
    if issubclass(tp, dt.datetime):
        return DATETIMES[next(_datetimes) % len(DATETIMES)]
    if issubclass(tp, dt.date):
        return "2026-01-02"
    if issubclass(tp, uuid.UUID):
        return str(uuid.uuid5(uuid.NAMESPACE_URL, name))
    if issubclass(tp, AnyUrl):
        return "https://example.com"
    if issubclass(tp, EmailStr):
        return f"{name}@example.com"
    if issubclass(tp, ConstrainedStr) and tp.regex is not None:
        pattern = tp.regex if isinstance(tp.regex, str) else tp.regex.pattern
        return PATTERNS[pattern]
    if issubclass(tp, str):
        return f"{name}-value"
    msg = f"no example for {tp!r} ({name})"
    raise TypeError(msg)


def model_example(model: type[BaseModel], name: str, depth: int) -> object:
    """A JSON object for ``model``: every field, by alias, and a field the model does not have."""
    fields = model.__fields__
    if "__root__" in fields:
        return example(fields["__root__"].outer_type_, name, depth)
    if depth > DEPTH:
        return None
    body: dict[str, object] = {
        field.alias: example(field.outer_type_, field.name, depth + 1) for field in fields.values()
    }
    body["x_extra_field"] = {"nested": [1, {"deep": "yes"}]}
    return body


def response_for(case_name: str, client: permit.api.api_client.PermitApiClient) -> object:
    """The answer to the case of a ``permit.api`` method, from the method's return annotation."""
    api_name, method_name = case_name.split(".")[:2]
    api_class = type(getattr(type(client), api_name).fget(client))
    method = inspect.unwrap(getattr(api_class, method_name))
    hints = typing.get_type_hints(method, vars(sys.modules[method.__module__]))
    returns = hints["return"]
    if returns is type(None):
        return None
    return example(returns, method_name)


def main() -> None:
    """Record every case to the file named by the first argument."""
    (out,) = sys.argv[1:]
    spec = importlib.util.spec_from_file_location("wire_compat", WIRE_COMPAT)
    if spec is None or spec.loader is None:
        msg = f"cannot load {WIRE_COMPAT}"
        raise ImportError(msg)
    wire_compat = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(wire_compat)
    client = permit.api.api_client.PermitApiClient(
        permit.PermitConfig(
            token=wire_compat.TOKEN,
            # The context of the cases' clients, which the API methods' paths are built from.
            api_context=wire_compat._context("environment"),  # noqa: SLF001
        )
    )
    responses = {
        name: response_for(name, client)
        for name, target in wire_compat.CASES.items()
        if not target.has_response
    }
    results = wire_compat.run(responses, model_fields)
    with Path(out).open("w", encoding="utf-8") as file:
        json.dump(results, file, indent=1, sort_keys=True)
        file.write("\n")
    errors = {
        name: result["error"]["type"] for name, result in results.items() if "error" in result
    }
    print(f"{len(results)} cases; {len(errors)} raised: {errors}")


if __name__ == "__main__":
    main()
