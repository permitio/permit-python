"""Offline tests for SimpleHttpClient request-body serialization.

These drive the real aiohttp client against a local pytest_httpserver and assert on the
exact JSON body that reaches the wire. No API key, no PDP and no network are involved.

Three behaviours are pinned here:

1. Raw ``dict``/``list`` bodies go through the same encoder as pydantic models, so a
   nested ``datetime``/``UUID``/``Enum``/``Decimal`` no longer blows up inside aiohttp.
2. Only ``exclude_unset`` is applied. A field that was never set is omitted; a field
   explicitly set to ``None`` is transmitted as JSON ``null`` so the API can tell
   "leave this alone" apart from "clear this value".
3. Every value a caller sets reaches the wire with its JSON type, under either
   pydantic major.
"""

import datetime as dt
import json
import sys
import warnings
from collections.abc import Callable
from decimal import Decimal
from enum import Enum
from typing import Annotated, Any
from uuid import UUID

import pytest
from pydantic import (
    VERSION,
    BaseModel,
    ConfigDict,
    Field,
    PlainSerializer,
    PydanticDeprecatedSince20,
    RootModel,
    SecretBytes,
    SerializerFunctionWrapHandler,
    WrapSerializer,
    field_serializer,
    model_serializer,
)

# The deprecated class 3.2.0 encoded on pydantic 1, which a test passes on purpose.
from pydantic.color import Color  # type: ignore[deprecated]  # ty: ignore[deprecated]
from pytest_httpserver import HTTPServer
from werkzeug.wrappers import Request, Response

from permit.api.base import SimpleHttpClient
from permit.api.encoders import jsonable_encoder
from permit.api.models import (
    ActionBlockEditable,
    AttributeType,
    ConditionSetCreate,
    ConditionSetType,
    ElementsUserInviteCreate,
    RelationshipTupleCreate,
    ResourceAttributeCreate,
    ResourceCreate,
    ResourceInstanceCreate,
    ResourceInstanceUpdate,
    RoleAssignmentCreate,
    TenantCreate,
    UserCreate,
    UserCreateBulkOperation,
    UserInviteStatus,
    UserRoleCreate,
    UserUpdate,
)

# Pins how the encoder renders a datetime without an offset.
FIXED_DATETIME = dt.datetime(2024, 3, 1, 12, 30, 45)  # noqa: DTZ001 - naive on purpose
FIXED_UUID = UUID("11111111-2222-3333-4444-555555555555")


class Ack(BaseModel):
    """Minimal response model -- these tests only care about the request body."""

    ok: bool


class Tier(str, Enum):  # noqa: UP042 - the str-mixin enum an application passes, not StrEnum
    PRO = "pro"


@pytest.fixture
def client(httpserver: HTTPServer) -> SimpleHttpClient:
    return SimpleHttpClient(
        {"headers": {"Content-Type": "application/json"}},
        base_url=httpserver.url_for("/v2"),
    )


@pytest.fixture
def captured(httpserver: HTTPServer) -> list[Any]:
    """Register a catch-all handler that records every received JSON body."""
    bodies: list[Any] = []

    def handler(request: Request) -> Response:
        bodies.append(request.get_json())
        return Response('{"ok": true}', status=200, content_type="application/json")

    httpserver.expect_request("/v2/echo").respond_with_handler(handler)
    return bodies


async def test_explicitly_set_none_is_transmitted_as_null(
    client: SimpleHttpClient, captured: list[Any]
) -> None:
    """An explicit ``email=None`` must reach the API as ``null``, not be dropped.

    Before the fix ``exclude_none=True`` removed it, so ``users.update()`` silently
    no-opped instead of clearing the email.
    """
    await client.patch("/echo", model=Ack, json=UserUpdate(email=None, first_name="Jane"))

    assert captured == [{"email": None, "first_name": "Jane"}]


async def test_never_set_field_is_omitted(client: SimpleHttpClient, captured: list[Any]) -> None:
    """``exclude_unset`` still applies: untouched fields never appear in the body."""
    await client.patch("/echo", model=Ack, json=UserUpdate(first_name="Jane"))

    assert captured == [{"first_name": "Jane"}]
    assert "email" not in captured[0]
    assert "last_name" not in captured[0]


async def test_null_inside_attributes_dict_is_preserved(
    client: SimpleHttpClient, captured: list[Any]
) -> None:
    """A ``null`` the caller put inside an ``attributes`` dict must survive.

    ``exclude_none`` recursed into plain dicts, so an attribute explicitly set to null
    was stripped instead of being stored as null.
    """
    await client.patch(
        "/echo",
        model=Ack,
        json=UserUpdate(attributes={"department": None, "age": 30, "nested": {"expired": None}}),
    )

    assert captured == [
        {"attributes": {"department": None, "age": 30, "nested": {"expired": None}}}
    ]


async def test_attributes_set_to_null_wholesale(
    client: SimpleHttpClient, captured: list[Any]
) -> None:
    """Clearing the whole attributes bag is expressible as ``attributes=None``.

    ``attributes`` defaults to ``{}``, so ``exclude_none`` made an explicit ``None``
    indistinguishable from never touching the field at all.
    """
    await client.patch("/echo", model=Ack, json=ResourceInstanceUpdate(attributes=None))

    assert captured == [{"attributes": None}]


async def test_raw_dict_with_datetime_uuid_and_enum_is_encoded(
    client: SimpleHttpClient, captured: list[Any]
) -> None:
    """A raw dict body is now encoded.

    Before the fix ``_prepare_json`` returned dicts unchanged, and aiohttp raised
    ``TypeError: Object of type datetime is not JSON serializable``.
    """
    await client.put(
        "/echo",
        model=Ack,
        json={
            "key": "user-1",
            "attributes": {
                "created": FIXED_DATETIME,
                "id": FIXED_UUID,
                "tier": Tier.PRO,
                "balance": Decimal("10.5"),
                "cleared": None,
            },
        },
    )

    assert captured == [
        {
            "key": "user-1",
            "attributes": {
                "created": "2024-03-01T12:30:45",
                "id": "11111111-2222-3333-4444-555555555555",
                "tier": "pro",
                "balance": 10.5,
                "cleared": None,
            },
        }
    ]


async def test_raw_dict_keys_are_never_dropped(
    client: SimpleHttpClient, captured: list[Any]
) -> None:
    """Encoding a dict must not remove keys.

    The API schemas use ``Extra.forbid``, and a silently dropped key is how the
    original ``exclude_none`` bug manifested.
    """
    body = {"key": "user-1", "email": None, "first_name": None}

    await client.post("/echo", model=Ack, json=body)

    assert captured == [body]


async def test_list_body_encodes_each_item(client: SimpleHttpClient, captured: list[Any]) -> None:
    """A list body is handled, mixing models and raw dicts."""
    await client.post(
        "/echo",
        model=Ack,
        json=[
            UserCreate(key="a", email=None),
            {"key": "b", "created": FIXED_DATETIME},
        ],
    )

    assert captured == [
        [
            {"key": "a", "email": None},
            {"key": "b", "created": "2024-03-01T12:30:45"},
        ]
    ]


async def test_no_body_stays_absent(client: SimpleHttpClient, httpserver: HTTPServer) -> None:
    """``json=None`` must not turn into a ``null`` body."""
    seen: list[bytes] = []

    def handler(request: Request) -> Response:
        seen.append(request.get_data())
        return Response('{"ok": true}', status=200, content_type="application/json")

    httpserver.expect_request("/v2/nobody").respond_with_handler(handler)

    await client.delete("/nobody", model=Ack, json=None)

    assert seen == [b""]


async def test_role_assignment_body_unchanged(
    client: SimpleHttpClient, captured: list[Any]
) -> None:
    """users.assign_role routes a model through this path; its body must not grow keys.

    The backend's ``UserRoleCreate.tenant``/``resource_instance`` are nullable, but an
    unset ``resource_instance`` still has to stay out of the body -- the backend rejects
    an assignment that carries neither, and the root validator only sees what we send.
    """
    assignment = RoleAssignmentCreate(role="admin", tenant="stripe-inc", user="jane")
    await client.post(
        "/echo", model=Ack, json=assignment.model_dump(exclude={"user"}, exclude_unset=True)
    )

    assert captured == [{"role": "admin", "tenant": "stripe-inc"}]


UNICODE_NAME = "Ünïcødé ✓ 名前 🔐 مرحبا"
MIXED_TEXT = "emoji ✅🚀 · combining e\u0301 vs \u00e9 · rtl \u202eabc\u202c · tab\tend"


def hostile_attributes() -> dict[str, Any]:
    """Legal attribute values a lossy encoder would change.

    A bool beside ints, a whole float, unicode with bidi controls, keys with separators, empty
    containers, nesting and nulls.
    """
    return {
        "unicode": UNICODE_NAME,
        "mixed": MIXED_TEXT,
        "empty_string": "",
        "true": True,
        "false": False,
        "zero": 0,
        "one": 1,
        "negative": -42,
        "max_safe_int": 9007199254740991,
        "pi": 3.141592653589793,
        "whole_float": 2.0,
        "iso_datetime": "2024-01-31T23:59:59.123456+05:30",
        "empty_object": {},
        "empty_list": [],
        "mixed_list": [1, "two", 3.0, True, None],
        "key.with.dots": "dots",
        "key-with-dashes": "dashes",
        "cleared": None,
        "nested": {
            "level2": {
                "level3": [{"flag": False, "cleared": None}, {"name": UNICODE_NAME, "count": 1}]
            },
            "matrix": [[1, 2], [3, 4]],
        },
    }


def user_body() -> dict[str, Any]:
    return {
        "key": "user-1",
        "email": "user-1@example.com",
        "first_name": UNICODE_NAME,
        "last_name": "O'Brien-Núñez 🙂",
        "attributes": hostile_attributes(),
    }


def tenant_body() -> dict[str, Any]:
    return {
        "key": "tenant-1",
        "name": UNICODE_NAME,
        "description": MIXED_TEXT,
        "attributes": hostile_attributes(),
    }


def resource_instance_body() -> dict[str, Any]:
    return {
        "key": "doc-1",
        "resource": "document",
        "tenant": "tenant-1",
        "attributes": hostile_attributes(),
    }


def resource_body() -> dict[str, Any]:
    return {
        "key": "document",
        "name": UNICODE_NAME,
        "description": MIXED_TEXT,
        "actions": {
            "read": {},
            "update": {
                "name": "Update ✓",
                "description": MIXED_TEXT,
                "attributes": hostile_attributes(),
            },
        },
        "attributes": {
            "private": {"type": "bool"},
            "level": {"type": "number", "description": MIXED_TEXT},
        },
    }


def relationship_tuple_body() -> dict[str, Any]:
    return {
        "subject": "folder:f-1",
        "relation": "parent",
        "object": "document:doc-1",
        "tenant": "tenant-1",
    }


# Each model is built inside the test, so a model that fails to build fails its own case
# and not the whole module. Each is built from its own copy of the payload, so a
# serializer that edited the caller's dicts in place could not also edit the expected body.
WIRE_BODIES: list[Any] = [
    pytest.param(lambda: UserCreate(**user_body()), user_body(), id="UserCreate"),
    pytest.param(lambda: TenantCreate(**tenant_body()), tenant_body(), id="TenantCreate"),
    pytest.param(
        lambda: ResourceInstanceCreate(**resource_instance_body()),
        resource_instance_body(),
        id="ResourceInstanceCreate",
    ),
    pytest.param(lambda: ResourceCreate(**resource_body()), resource_body(), id="ResourceCreate"),
    pytest.param(
        lambda: RelationshipTupleCreate(**relationship_tuple_body()),
        relationship_tuple_body(),
        id="RelationshipTupleCreate",
    ),
    pytest.param(
        lambda: ResourceAttributeCreate(
            key="level", type=AttributeType.number, description=MIXED_TEXT
        ),
        {"key": "level", "type": "number", "description": MIXED_TEXT},
        id="ResourceAttributeCreate",
    ),
    pytest.param(
        lambda: ConditionSetCreate(
            key="gold-users",
            name=UNICODE_NAME,
            type=ConditionSetType.userset,
            conditions={
                "allOf": [
                    {"user.attributes.tier": {"equals": "gold"}},
                    {"user.attributes.true": {"equals": True}},
                ]
            },
        ),
        {
            "key": "gold-users",
            "name": UNICODE_NAME,
            "type": "userset",
            "conditions": {
                "allOf": [
                    {"user.attributes.tier": {"equals": "gold"}},
                    {"user.attributes.true": {"equals": True}},
                ]
            },
        },
        id="ConditionSetCreate",
    ),
    pytest.param(
        lambda: ElementsUserInviteCreate(
            key="invite@example.com",
            status=UserInviteStatus.pending,
            email="invite@example.com",
            first_name="Ada",
            last_name=UNICODE_NAME,
            role_id=FIXED_UUID,
            tenant_id=FIXED_UUID,
            resource_instance_id=FIXED_UUID,
        ),
        {
            "key": "invite@example.com",
            "status": "pending",
            "email": "invite@example.com",
            "first_name": "Ada",
            "last_name": UNICODE_NAME,
            "role_id": "11111111-2222-3333-4444-555555555555",
            "tenant_id": "11111111-2222-3333-4444-555555555555",
            "resource_instance_id": "11111111-2222-3333-4444-555555555555",
        },
        id="ElementsUserInviteCreate",
    ),
]


@pytest.mark.parametrize(("build", "expected"), WIRE_BODIES)
async def test_request_body_reaches_the_wire_exactly_as_given(
    client: SimpleHttpClient,
    captured: list[Any],
    build: Callable[[], Any],
    expected: dict[str, Any],
) -> None:
    """Every value arrives with its JSON type and every key survives, nulls included.

    Each expected body is a literal, the body permit 3.x sent, so a pydantic release that
    serialized any of these bodies differently would fail here.
    """
    await client.post("/echo", model=Ack, json=build())

    assert captured == [expected]
    # == takes True for 1 and 2.0 for 2. Their JSON text tells them apart.
    assert json.dumps(captured, sort_keys=True) == json.dumps([expected], sort_keys=True)


# The bodies below are the ones permit 3.2.0 sent for the same values, on pydantic 1.10.27 and
# through pydantic 2.14.4's pydantic.v1, unless a test says otherwise.
STAMP = dt.datetime(2024, 5, 1, 10, 20, 30, tzinfo=dt.UTC)
# pydantic.v1 works on Python 3.14 from pydantic 2.13 on (MIGRATION.md, V2).
PYDANTIC_V1_WORKS = sys.version_info < (3, 14) or tuple(map(int, VERSION.split(".")[:2])) >= (2, 13)
needs_pydantic_v1 = pytest.mark.skipif(
    not PYDANTIC_V1_WORKS, reason="pydantic.v1 needs pydantic 2.13 or later on Python 3.14"
)


def user_with_json_encoders() -> type[UserCreate]:
    """A caller's subclass of an SDK model whose config has json_encoders."""
    with pytest.warns(PydanticDeprecatedSince20, match="json_encoders"):

        class WithEncoders(UserCreate):
            model_config = ConfigDict(
                json_encoders={dt.datetime: lambda d: d.strftime("%Y/%m/%d"), Decimal: str}
            )

            joined: dt.datetime | None = None

    return WithEncoders


class Profile(BaseModel):
    """A caller's own pydantic 2 model, not an SDK one."""

    full_name: str = Field(alias="fullName")
    age: int = 0


async def test_a_models_json_encoders_apply_to_the_body_it_sends(
    client: SimpleHttpClient, captured: list[Any]
) -> None:
    """The SDK dumps a model in python mode, and pydantic 2 applies json_encoders in JSON mode."""
    user = user_with_json_encoders()(
        key="u1", joined=STAMP, attributes={"since": STAMP, "cost": Decimal("1.5")}
    )

    await client.post("/echo", model=Ack, json=user)

    assert captured == [
        {"key": "u1", "joined": "2024/05/01", "attributes": {"since": "2024/05/01", "cost": "1.5"}}
    ]


def test_the_callers_custom_encoder_wins_over_the_models_json_encoders() -> None:
    user = user_with_json_encoders()(key="u1", joined=STAMP, attributes={"cost": Decimal("1.5")})

    body = jsonable_encoder(
        user, exclude_unset=True, custom_encoder={dt.datetime: lambda _: "custom"}
    )

    assert body == {"key": "u1", "joined": "custom", "attributes": {"cost": "1.5"}}
    assert jsonable_encoder(user, exclude_unset=True)["joined"] == "2024/05/01"


async def test_a_callers_model_in_attributes_is_sent_by_alias_without_its_unset_fields(
    client: SimpleHttpClient, captured: list[Any]
) -> None:
    """The same body on every pydantic the SDK supports.

    pydantic 2.10 and 2.11 leave a model held in an `Any` field to the encoder, where 2.12 and
    later dump it. 3.2.0 on pydantic 1 sent this body for the same model.
    """
    await client.post(
        "/echo",
        model=Ack,
        json=UserCreate(key="u1", attributes={"profile": Profile(fullName="Ada")}),
    )

    assert captured == [{"key": "u1", "attributes": {"profile": {"fullName": "Ada"}}}]


def test_only_the_json_encoders_of_the_model_given_apply_not_those_of_a_model_it_holds() -> None:
    """3.x dumped a model a model holds to a dict, without that model's json_encoders."""
    held = user_with_json_encoders()(key="held", joined=STAMP)

    body = jsonable_encoder(UserCreate(key="u1", attributes={"held": held}), exclude_unset=True)

    assert body == {
        "key": "u1",
        "attributes": {"held": {"key": "held", "joined": STAMP.isoformat()}},
    }


@pytest.mark.parametrize(("secret", "sent"), [(b"hunter2", "**********"), (b"", "")])
def test_a_secret_bytes_is_sent_masked(secret: bytes, sent: str) -> None:
    """3.2.0 on pydantic 1 sent `pydantic.SecretBytes` so; str() of pydantic 2's adds b'...'."""
    assert jsonable_encoder({"key": SecretBytes(secret)}) == {"key": sent}


def test_a_pydantic_color_is_sent_as_its_name_or_hex() -> None:
    """3.2.0 on pydantic 1 sent `pydantic.color.Color` so; pydantic 2 deprecates the class."""
    with pytest.warns(PydanticDeprecatedSince20, match="Color"):
        colors = {"named": Color("red"), "hex": Color("#123456")}  # ty: ignore[deprecated]

    assert jsonable_encoder(colors) == {"named": "red", "hex": "#123456"}


@needs_pydantic_v1
def test_a_pydantic_v1_model_given_to_the_encoder_is_encoded_as_3_2_0_encoded_it() -> None:
    """By alias, without its unset fields, its json_encoders applied and its secret masked."""
    with warnings.catch_warnings():
        # On Python 3.14, importing pydantic.v1 warns that it isn't compatible.
        warnings.simplefilter("ignore", UserWarning)
        from pydantic import v1  # noqa: PLC0415 - only the tests of pydantic.v1 values load it

    class Stamped(v1.BaseModel):
        when_at: dt.datetime = v1.Field(alias="whenAt")
        note: str = "default"
        token: v1.SecretStr

        class Config:
            json_encoders = {dt.datetime: lambda _: "encoded"}  # noqa: RUF012 - pydantic.v1's

    class Names(v1.BaseModel):
        __root__: list[str]

    stamped = Stamped(whenAt=STAMP, token=v1.SecretStr("hunter2"))
    custom: dict[Any, Callable[[Any], Any]] = {dt.datetime: lambda _: "custom"}

    assert jsonable_encoder(stamped, exclude_unset=True) == {
        "whenAt": "encoded",
        "token": "**********",
    }
    assert jsonable_encoder(stamped, exclude_unset=True, custom_encoder=custom) == {
        "whenAt": "custom",
        "token": "**********",
    }
    assert jsonable_encoder({"stamped": stamped}, exclude_unset=True) == {
        "stamped": {"whenAt": "encoded", "token": "**********"}
    }
    assert jsonable_encoder(Names(__root__=["a", "b"])) == ["a", "b"]


def _upper(value: str | None) -> str | None:
    return value.upper() if value else value


class _FieldSerializer(UserCreate):
    @field_serializer("first_name")
    def _upper_first_name(self, value: str | None) -> str | None:
        return _upper(value)


class _PlainSerializer(UserCreate):
    first_name: Annotated[str | None, PlainSerializer(_upper)] = None


class _WrapSerializer(UserCreate):
    first_name: Annotated[
        str | None, WrapSerializer(lambda value, handler: _upper(handler(value)))
    ] = None


class _ModelSerializer(UserCreate):
    @model_serializer(mode="wrap")
    def _upper_first_name(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        dumped: dict[str, Any] = handler(self)
        dumped["first_name"] = _upper(dumped["first_name"])
        return dumped


# Where a caller's model goes: given itself, in a field of an SDK model, and in an `Any` field.
PLACES: dict[str, Callable[[UserCreate], BaseModel]] = {
    "given": lambda user: user,
    "in a model's field": lambda user: UserCreateBulkOperation(operations=[user]),
    "in attributes": lambda user: UserCreate(key="holder", attributes={"user": user}),
}
SENT_IN: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {
    "given": lambda user: user,
    "in a model's field": lambda user: {"operations": [user]},
    "in attributes": lambda user: {"key": "holder", "attributes": {"user": user}},
}


@pytest.mark.parametrize("place", sorted(PLACES))
@pytest.mark.parametrize(
    "serialized",
    [_FieldSerializer, _PlainSerializer, _WrapSerializer, _ModelSerializer],
    ids=lambda serialized: serialized.__name__.strip("_"),
)
async def test_the_serializer_of_a_callers_model_applies_to_the_body_on_every_pydantic(
    client: SimpleHttpClient, captured: list[Any], serialized: type[UserCreate], place: str
) -> None:
    """Each kind of pydantic 2 serializer, wherever the caller's model is.

    The SDK dumps each model by its own class, so the body does not depend on the release of
    pydantic: under `serialize_as_any`, pydantic 2.12.0 skips a `@field_serializer`, and 2.12.0
    and later skip a `PlainSerializer` or `WrapSerializer` in `Annotated`.
    """
    user = serialized(key="u1", first_name="Ann")

    await client.post("/echo", model=Ack, json=PLACES[place](user))

    assert captured == [SENT_IN[place]({"key": "u1", "first_name": "ANN"})]


class _ActionWithCost(ActionBlockEditable):
    """A caller's subclass of an SDK model that another model holds, with a field of its own."""

    cost: int = 0


class _RoleWithNote(UserRoleCreate):
    note: str = Field(default="", alias="noteText")


@pytest.mark.parametrize(
    ("build", "expected"),
    [
        pytest.param(
            lambda: UserCreateBulkOperation(
                operations=[
                    UserCreate(
                        key="u1",
                        role_assignments=[
                            _RoleWithNote(role="r", noteText="n"),
                            UserRoleCreate(role="s"),
                        ],
                    )
                ]
            ),
            {
                "operations": [
                    {
                        "key": "u1",
                        "role_assignments": [{"role": "r", "noteText": "n"}, {"role": "s"}],
                    }
                ]
            },
            id="a subclass two models deep, by alias",
        ),
        pytest.param(
            lambda: ResourceCreate(
                key="r",
                name="R",
                actions={"read": _ActionWithCost(name=None), "go": _ActionWithCost(cost=2)},
            ),
            {"key": "r", "name": "R", "actions": {"read": {"name": None}, "go": {"cost": 2}}},
            id="subclasses in a dict, without their unset fields",
        ),
    ],
)
def test_a_subclass_a_model_holds_is_dumped_by_its_own_class(
    build: Callable[[], BaseModel], expected: dict[str, Any]
) -> None:
    assert jsonable_encoder(build(), exclude_unset=True) == expected


class _UserWithTeam(UserCreate):
    team: str = "core"


class _CountedBulk(UserCreateBulkOperation):
    @field_serializer("operations")
    def _count(self, operations: list[UserCreate]) -> int:
        return len(operations)


class _SortedResource(ResourceCreate):
    actions: Annotated[dict[str, ActionBlockEditable], PlainSerializer(sorted)]


class _CountedRoles(UserCreate):
    role_assignments: Annotated[list[UserRoleCreate], PlainSerializer(len)] | None = None


class _CountedByModel(UserCreateBulkOperation):
    @model_serializer(mode="wrap")
    def _count(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        dumped: dict[str, Any] = handler(self)
        dumped["operations"] = len(dumped["operations"])
        return dumped


class _Actions(RootModel[list[ActionBlockEditable]]):
    pass


class _Holder(BaseModel):
    held_actions: dict[str, ActionBlockEditable] = Field(alias="heldActions")


@pytest.mark.parametrize(
    ("build", "expected"),
    [
        pytest.param(
            lambda: _CountedBulk(operations=[_UserWithTeam(key="u1")]),
            {"operations": 1},
            id="a field serializer of the holder",
        ),
        pytest.param(
            lambda: _SortedResource(key="r", name="R", actions={"go": _ActionWithCost(cost=2)}),
            {"key": "r", "name": "R", "actions": ["go"]},
            id="an Annotated serializer of the holder",
        ),
        pytest.param(
            lambda: _CountedRoles(key="u1", role_assignments=[_RoleWithNote(role="r")]),
            {"key": "u1", "role_assignments": 1},
            id="an Annotated serializer in an Optional",
        ),
        pytest.param(
            lambda: _CountedByModel(operations=[_UserWithTeam(key="u1")]),
            {"operations": 1},
            id="a model serializer of the holder",
        ),
    ],
)
def test_the_holders_serializer_writes_the_field_that_holds_a_model(
    build: Callable[[], BaseModel], expected: dict[str, Any]
) -> None:
    assert jsonable_encoder(build(), exclude_unset=True) == expected


@pytest.mark.parametrize(
    ("build", "expected"),
    [
        pytest.param(
            lambda: _Actions([_ActionWithCost(cost=2), ActionBlockEditable(name="Go")]),
            [{"cost": 2}, {"name": "Go"}],
            id="a root model",
        ),
        pytest.param(
            lambda: _Holder(heldActions={"go": _ActionWithCost(cost=2)}),
            {"heldActions": {"go": {"cost": 2}}},
            id="a field with an alias",
        ),
        pytest.param(
            lambda: UserCreate(key="u1", held=_ActionWithCost(cost=2)),
            {"key": "u1", "held": {"cost": 2}},
            id="an extra field",
        ),
    ],
)
def test_a_subclass_is_dumped_by_its_own_class_in_any_kind_of_holder(
    build: Callable[[], BaseModel], expected: object
) -> None:
    assert jsonable_encoder(build(), exclude_unset=True) == expected


def test_include_or_exclude_reach_into_a_subclass_a_model_holds() -> None:
    """The part of `exclude` for the field applies, and the subclass keeps its own fields."""
    resource = ResourceCreate(key="r", name="R", actions={"go": _ActionWithCost(name="Go", cost=2)})

    body = jsonable_encoder(resource, exclude={"actions": {"go": {"name"}}}, exclude_unset=True)

    assert body == {"key": "r", "name": "R", "actions": {"go": {"cost": 2}}}


def test_an_encoder_for_a_model_class_applies_to_a_model_given_not_to_one_a_model_holds() -> None:
    """3.x dumped a model a model holds before any encoder saw it."""
    custom: dict[Any, Callable[[Any], Any]] = {ActionBlockEditable: lambda _: "custom"}
    resource = ResourceCreate(key="r", name="R", actions={"go": _ActionWithCost(name="Go")})

    assert jsonable_encoder(resource, exclude_unset=True, custom_encoder=custom) == {
        "key": "r",
        "name": "R",
        "actions": {"go": {"name": "Go"}},
    }
    assert jsonable_encoder({"go": ActionBlockEditable(name="Go")}, custom_encoder=custom) == {
        "go": "custom"
    }
