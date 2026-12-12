"""The calls of the wire-compatibility check of permit 4.0 against permit 3.2.0 (PER-16236).

permit 4.0 moved the SDK's models from the ``pydantic.v1`` layer to native pydantic 2
models. For the same call with the same arguments it must send the request permit 3.2.0
sent, and read the same answer into the same values. ``CASES`` is a fixed set of calls,
with model and dict arguments, fields set to None and fields left unset, extra fields,
nested models, subclasses of the SDK's models, fields set after validation, enums, dates
and the decision queries. ``run`` makes each call on a client
whose API and PDP are a local server that records each request and answers with the
case's response, and returns what was sent and what the call returned, as JSON.

``tests/fixtures/wire_compat_3_2_0.json`` holds, for each case, the response served and what
permit 3.2.0 sent and returned, recorded with ``scripts/record_wire_compat.py`` in virtual
environments with permit==3.2.0 installed from PyPI; its docstring says how to record a new
case. ``tests/test_wire_compat_offline.py`` runs the cases on this checkout and compares. This
module imports only the standard library and the public API of ``permit``, so the same cases
run on either version, and ``pydantic.v1`` in the cases of ``PYDANTIC_V1_CASES``, which pass a
caller's own pydantic.v1 models.
"""

import asyncio
import datetime as dt
import json
import threading
import uuid
import warnings
from collections.abc import Awaitable, Callable, Generator
from contextlib import contextmanager
from decimal import Decimal
from enum import Enum
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, NamedTuple, cast
from urllib.parse import parse_qsl, urlsplit

from permit import (
    ActionBlockEditable,
    AttributeBlockEditable,
    ConditionSetCreate,
    ConditionSetRuleCreate,
    EnvironmentCopy,
    EnvironmentCreate,
    Permit,
    PermitConfig,
    ProjectCreate,
    RelationshipTupleCreate,
    ResourceCreate,
    ResourceInstanceCreate,
    ResourceInstanceUpdate,
    RoleAssignmentCreate,
    RoleAssignmentRemove,
    RoleCreate,
    TenantCreate,
    TenantUpdate,
    UserCreate,
    UserRoleCreate,
    UserUpdate,
)
from permit.api.context import ApiContext
from permit.sync import Permit as BlockingPermit

ORG = "wire-org"
PROJECT = "wire-project"
ENVIRONMENT = "wire-env"
TOKEN = "wire_compat_token_0000"
UUID_A = uuid.UUID("6a1b2c3d-0000-4000-8000-0000000000a1")
UUID_B = uuid.UUID("6a1b2c3d-0000-4000-8000-0000000000b2")
WHEN = dt.datetime(2026, 1, 2, 3, 4, 5, 123456, tzinfo=dt.UTC)
NAIVE = dt.datetime(2026, 1, 2, 3, 4, 5)  # noqa: DTZ001 - a naive datetime on purpose

Invoke = Callable[[Permit], Awaitable[object]]


class Case(NamedTuple):
    """A call, the API key level its client has, and what the server answers it with.

    ``response`` is the JSON body of the answer, sent with ``status``; None with status 200
    is a 204 with no body. Cases of the ``permit.api`` methods that answer a model leave it
    out here: the fixture holds the response served when the case was recorded.
    """

    invoke: Invoke
    key: str = "environment"
    status: int = 200
    response: object = None
    has_response: bool = False


def case(
    invoke: Invoke, *, key: str = "environment", status: int = 200, **response: object
) -> Case:
    """A ``Case``; ``response=`` gives the body the server answers with."""
    if "response" in response:
        return Case(invoke, key, status, response["response"], has_response=True)
    return Case(invoke, key, status)


def _error_details(error_code: str, support_link: str) -> dict[str, str]:
    """The body the API sends with an error status other than 422."""
    return {
        "id": "6a1b2c3d0000400080000000000000ee",
        "title": "Something went wrong",
        "error_code": error_code,
        "message": "It did. Try again.",
        "support_link": support_link,
    }


def _user_with_extra() -> UserCreate:
    return UserCreate(key="u-extra", email="extra@example.com", nickname="kept apart")


class _UserWithTeam(UserCreate):
    """A caller's subclass of an SDK model, with a field of its own."""

    team: str = "core"


class _ActionWithCost(ActionBlockEditable):
    """A caller's subclass of an SDK model that another model holds."""

    cost: int = 0


class _RoleWithNote(UserRoleCreate):
    """A caller's subclass of an SDK model that a subclass, in another model, holds."""

    note: str = ""


def _resource_set_after_validation() -> ResourceCreate:
    """A model whose field the caller set after building it, to dicts where it holds models."""
    resource = ResourceCreate(key="sheet", name="Sheet", actions={"read": ActionBlockEditable()})
    resource.actions = {"read": {}, "write": {"name": "Write"}}  # type: ignore[dict-item]  # ty: ignore[invalid-assignment]
    return resource


def _user_set_after_validation() -> UserCreate:
    """A model whose string field the caller set after building it, to a UUID."""
    user = UserCreate(key="u-later")
    user.first_name = UUID_B  # type: ignore[assignment]  # ty: ignore[invalid-assignment]
    return user


def _assignment_set_after_validation() -> RoleAssignmentCreate:
    """A model whose string field the caller set after building it, to a UUID."""
    assignment = RoleAssignmentCreate(user="u1", role="admin", tenant="t1")
    assignment.tenant = UUID_A  # type: ignore[assignment]  # ty: ignore[invalid-assignment]
    return assignment


with warnings.catch_warnings():
    # pydantic 2 deprecates a class-based config and json_encoders, and applies both.
    warnings.simplefilter("ignore", DeprecationWarning)

    class _UserWithEncoders(UserCreate):
        """A caller's subclass of an SDK model whose config has json_encoders, as 3.x's had."""

        joined: dt.datetime | None = None

        class Config:
            json_encoders = {dt.datetime: lambda d: d.strftime("%Y/%m/%d"), Decimal: str}  # noqa: RUF012 - pydantic's


def _user_with_encoders() -> _UserWithEncoders:
    return _UserWithEncoders(
        key="u-enc", joined=WHEN, attributes={"since": NAIVE, "cost": Decimal("1.5")}
    )


def _pydantic_v1_attributes() -> dict[str, object]:
    """A caller's own pydantic.v1 models and values, which code written for 3.x keeps.

    Its models and its values each take a branch of their own in the SDK's encoder: a model
    with an alias, a default left unset, secrets, a root model, another model and json_encoders,
    which 3.2.0 did not apply to a model inside another; and bare values beside them.
    """
    with warnings.catch_warnings():
        # On Python 3.14, importing pydantic.v1 warns that it isn't compatible.
        warnings.simplefilter("ignore", UserWarning)
        from pydantic import v1  # noqa: PLC0415 - only the cases of pydantic.v1 values load it
        from pydantic.v1.color import Color  # noqa: PLC0415

    class Names(v1.BaseModel):
        __root__: list[str]

    class Stamped(v1.BaseModel):
        when: dt.datetime

        class Config:
            json_encoders = {dt.datetime: lambda _: "encoded"}  # noqa: RUF012 - pydantic.v1's

    class Profile(v1.BaseModel):
        full_name: str = v1.Field(alias="fullName")
        age: int = 0
        token: v1.SecretStr
        key: v1.SecretBytes
        contact: v1.NameEmail
        site: v1.AnyUrl
        color: Color
        names: Names
        stamped: Stamped

    profile = Profile(
        fullName="Ada",
        token=v1.SecretStr("hunter2"),
        key=v1.SecretBytes(b"hunter2"),
        contact=v1.NameEmail("Ada", "ada@example.com"),
        site=v1.parse_obj_as(v1.AnyUrl, "https://example.com/docs"),
        color=Color("#ff0000"),
        names=Names(__root__=["Ada", "Augusta"]),
        stamped=Stamped(when=WHEN),
    )
    return {
        "profile": profile,
        "stamped": Stamped(when=WHEN),
        "names": Names(__root__=["Ada"]),
        "token": v1.SecretStr("hunter2"),
        "empty_token": v1.SecretStr(""),
        "key": v1.SecretBytes(b"hunter2"),
        "contact": v1.NameEmail("Ada", "ada@example.com"),
        "color": Color("red"),
    }


def _resource() -> ResourceCreate:
    return ResourceCreate(
        key="document",
        name="Document",
        actions={"read": ActionBlockEditable(), "write": ActionBlockEditable(name="Write")},
        attributes={"private": AttributeBlockEditable(type="bool")},
    )


CASES: dict[str, Case] = {
    # --- users: models, dicts, None and unset fields --------------------------------------
    "users.list": case(lambda p: p.api.users.list(page=2, per_page=5)),
    "users.get": case(lambda p: p.api.users.get("user-1")),
    "users.get.int_key": case(
        lambda p: p.api.users.get(123)  # type: ignore[arg-type]  # ty: ignore[invalid-argument-type]
    ),
    "users.get.not_found": case(
        lambda p: p.api.users.get("missing"),
        status=404,
        response=_error_details("NOT_FOUND", "https://docs.permit.io"),
    ),
    "users.get.unknown_error_code": case(
        lambda p: p.api.users.get("user-1"),
        status=400,
        response=_error_details("A_CODE_NEWER_THAN_THE_SDK", "https://docs.permit.io/errors/x"),
    ),
    "users.create.unprocessable": case(
        lambda p: p.api.users.create({"key": "u-422"}),
        status=422,
        response={
            "detail": [
                {"loc": ["body", "role_assignments", 0, "role"], "msg": "required", "type": "x"}
            ]
        },
    ),
    "users.create.email_case": case(
        lambda p: p.api.users.create(UserCreate(key="u7", email="Ada.Lovelace@Example.COM"))
    ),
    "users.create.model": case(
        lambda p: p.api.users.create(
            UserCreate(key="u1", email="u1@example.com", attributes={"age": 30, "when": WHEN})
        )
    ),
    "users.create.dict": case(
        lambda p: p.api.users.create({"key": "u2", "first_name": "Ada", "attributes": {}})
    ),
    "users.create.model_with_extra": case(lambda p: p.api.users.create(_user_with_extra())),
    "users.create.dict_with_extra": case(
        lambda p: p.api.users.create({"key": "u3", "nickname": "kept apart"})
    ),
    "users.create.role_assignments": case(
        lambda p: p.api.users.create(
            {"key": "u4", "role_assignments": [{"role": "admin", "tenant": "t1"}]}
        )
    ),
    "users.update.explicit_none": case(
        lambda p: p.api.users.update("u1", UserUpdate(first_name=None, last_name="Lovelace"))
    ),
    "users.update.dict_none": case(
        lambda p: p.api.users.update("u1", {"email": None, "attributes": None})
    ),
    "users.update.empty": case(lambda p: p.api.users.update("u1", UserUpdate())),
    "users.sync.model": case(lambda p: p.api.users.sync(UserCreate(key="u5", last_name=None))),
    "users.sync.dict": case(
        lambda p: p.api.users.sync({"key": "u6", "email": "u6@example.com", "nickname": "x"})
    ),
    "users.delete": case(lambda p: p.api.users.delete("u1")),
    "users.bulk_create": case(
        lambda p: p.api.users.bulk_create(
            [UserCreate(key="b1"), {"key": "b2", "email": None}, _user_with_extra()]
        )
    ),
    "users.bulk_replace": case(
        lambda p: p.api.users.bulk_replace(({"key": "r1", "first_name": "R"},))
    ),
    "users.bulk_delete": case(lambda p: p.api.users.bulk_delete(["b1", "b2"])),
    "users.assign_role.model": case(
        lambda p: p.api.users.assign_role(
            RoleAssignmentCreate(user="u1", role="admin", tenant="t1")
        )
    ),
    "users.assign_role.dict": case(
        lambda p: p.api.users.assign_role(
            {"user": "u1", "role": "viewer", "tenant": "t1", "resource_instance": None}
        )
    ),
    "users.unassign_role": case(
        lambda p: p.api.users.unassign_role(
            RoleAssignmentRemove(user="u1", role="admin", tenant="t1")
        )
    ),
    "users.get_assigned_roles": case(
        lambda p: p.api.users.get_assigned_roles("u1", tenant="t1", page=1, per_page=10)
    ),
    # --- tenants --------------------------------------------------------------------------
    "tenants.list": case(lambda p: p.api.tenants.list()),
    "tenants.create.model": case(
        lambda p: p.api.tenants.create(
            TenantCreate(key="t1", name="Tenant 1", attributes={"tier": "gold"})
        )
    ),
    "tenants.create.dict_none": case(
        lambda p: p.api.tenants.create({"key": "t2", "name": "Tenant 2", "description": None})
    ),
    "tenants.update.model_none": case(
        lambda p: p.api.tenants.update("t1", TenantUpdate(description=None))
    ),
    "tenants.create.int_key": case(
        lambda p: p.api.tenants.create({"key": 123, "name": "Numbered"})
    ),
    "tenants.update.dict": case(lambda p: p.api.tenants.update("t1", {"name": "Renamed"})),
    "tenants.create_user": case(
        lambda p: p.api.tenants.create_user("t1", {"key": "tu1", "email": "tu1@example.com"})
    ),
    "tenants.list_tenant_users": case(lambda p: p.api.tenants.list_tenant_users("t1")),
    "tenants.bulk_create": case(
        lambda p: p.api.tenants.bulk_create(
            [TenantCreate(key="t3", name="T3"), {"key": "t4", "name": "T4", "attributes": {}}]
        )
    ),
    "tenants.bulk_delete": case(lambda p: p.api.tenants.bulk_delete(["t3", "t4"])),
    "tenants.delete": case(lambda p: p.api.tenants.delete("t1")),
    # --- resources and their parts ----------------------------------------------------------
    "resources.list": case(lambda p: p.api.resources.list()),
    "resources.create.model": case(lambda p: p.api.resources.create(_resource())),
    "resources.create.dict": case(
        lambda p: p.api.resources.create(
            {
                "key": "folder",
                "name": "Folder",
                "actions": {"read": {}, "share": {"description": None}},
                "attributes": {"size": {"type": "number"}},
                "roles": {"owner": {"name": "Owner", "permissions": ["read"]}},
            }
        )
    ),
    "resources.update": case(
        lambda p: p.api.resources.update("document", {"description": None, "urn": "urn:doc"})
    ),
    "resources.replace": case(
        lambda p: p.api.resources.replace(
            "document", {"name": "Document", "actions": {"read": {"name": "Read"}}}
        )
    ),
    "resource_actions.create": case(
        lambda p: p.api.resource_actions.create(
            "document", {"key": "print", "name": "Print", "attributes": {"cost": Decimal(2)}}
        )
    ),
    "resource_actions.update": case(
        lambda p: p.api.resource_actions.update("document", "print", {"description": None})
    ),
    "action_groups.create": case(
        lambda p: p.api.action_groups.create(
            "document", {"key": "editors", "name": "Editors", "actions": ["read", "write"]}
        )
    ),
    "resource_attributes.create": case(
        lambda p: p.api.resource_attributes.create(
            "document", {"key": "owner", "type": "string", "description": "Owner"}
        )
    ),
    "resource_attributes.update": case(
        lambda p: p.api.resource_attributes.update("document", "owner", {"type": "array"})
    ),
    "resource_relations.create": case(
        lambda p: p.api.resource_relations.create(
            "document", {"key": "parent", "name": "Parent", "subject_resource": "folder"}
        )
    ),
    "resource_relations.list": case(lambda p: p.api.resource_relations.list("document")),
    "resource_roles.create": case(
        lambda p: p.api.resource_roles.create(
            "document",
            {"key": "editor", "name": "Editor", "permissions": ["write"], "extends": None},
        )
    ),
    "resource_roles.update": case(
        lambda p: p.api.resource_roles.update(
            "document", "editor", {"granted_to": {"users_with_role": []}}
        )
    ),
    "resource_roles.assign_permissions": case(
        lambda p: p.api.resource_roles.assign_permissions("document", "editor", ["read"])
    ),
    "resource_roles.create_role_derivation": case(
        lambda p: p.api.resource_roles.create_role_derivation(
            "document",
            "editor",
            {"role": "editor", "on_resource": "folder", "linked_by_relation": "parent"},
        )
    ),
    "resource_roles.update_role_derivation_conditions": case(
        lambda p: p.api.resource_roles.update_role_derivation_conditions(
            "document", "editor", {"no_direct_roles_on_object": True}
        )
    ),
    "resource_roles.delete_role_derivation": case(
        lambda p: p.api.resource_roles.delete_role_derivation(
            "document",
            "editor",
            {"role": "editor", "on_resource": "folder", "linked_by_relation": "parent"},
        )
    ),
    # --- roles -----------------------------------------------------------------------------
    "roles.create.model": case(
        lambda p: p.api.roles.create(RoleCreate(key="admin", name="Admin", permissions=[]))
    ),
    "roles.update.dict": case(
        lambda p: p.api.roles.update("admin", {"description": "All", "extends": ["viewer"]})
    ),
    "roles.assign_permissions": case(
        lambda p: p.api.roles.assign_permissions("admin", ["document:read"])
    ),
    "roles.remove_permissions": case(
        lambda p: p.api.roles.remove_permissions("admin", ["document:read"])
    ),
    "roles.bulk_replace": case(
        lambda p: p.api.roles.bulk_replace([{"key": "r1", "name": "R1", "resource": "document"}])
    ),
    # --- resource instances, role assignments and relationship tuples ----------------------
    "resource_instances.list": case(
        lambda p: p.api.resource_instances.list(tenant_key="t1", resource_key="document")
    ),
    "resource_instances.create.model": case(
        lambda p: p.api.resource_instances.create(
            ResourceInstanceCreate(
                key="doc-1", tenant="t1", resource="document", attributes={"at": NAIVE}
            )
        )
    ),
    "resource_instances.update.none": case(
        lambda p: p.api.resource_instances.update(
            "document:doc-1", ResourceInstanceUpdate(attributes=None)
        )
    ),
    "resource_instances.bulk_replace": case(
        lambda p: p.api.resource_instances.bulk_replace(
            [{"key": "doc-2", "tenant": "t1", "resource": "document"}]
        )
    ),
    "resource_instances.bulk_delete": case(
        lambda p: p.api.resource_instances.bulk_delete(["document:doc-2"])
    ),
    "role_assignments.list": case(
        lambda p: p.api.role_assignments.list(user_key="u1", role_key=["admin", "viewer"])
    ),
    "role_assignments.list_detailed": case(
        lambda p: p.api.role_assignments.list_detailed(tenant_key="t1")
    ),
    "role_assignments.assign": case(
        lambda p: p.api.role_assignments.assign(
            {"user": "u1", "role": "editor", "resource_instance": "document:doc-1"}
        )
    ),
    "role_assignments.unassign": case(
        lambda p: p.api.role_assignments.unassign(
            {"user": "u1", "role": "editor", "tenant": "t1", "resource_instance": None}
        )
    ),
    "role_assignments.bulk_assign": case(
        lambda p: p.api.role_assignments.bulk_assign(
            [RoleAssignmentCreate(user="u1", role="a", tenant="t1"), {"user": "u2", "role": "b"}]
        )
    ),
    "role_assignments.bulk_unassign": case(
        lambda p: p.api.role_assignments.bulk_unassign(
            [{"user": "u1", "role": "a", "tenant": "t1"}]
        )
    ),
    "relationship_tuples.create": case(
        lambda p: p.api.relationship_tuples.create(
            RelationshipTupleCreate(
                subject="folder:f1", relation="parent", object="document:doc-1", tenant=None
            )
        )
    ),
    "relationship_tuples.delete": case(
        lambda p: p.api.relationship_tuples.delete(
            {"subject": "folder:f1", "relation": "parent", "object": "document:doc-1"}
        )
    ),
    "relationship_tuples.bulk_create": case(
        lambda p: p.api.relationship_tuples.bulk_create(
            [{"subject": "a:1", "relation": "r", "object": "b:2", "tenant": "t1"}]
        )
    ),
    "relationship_tuples.list_detailed": case(
        lambda p: p.api.relationship_tuples.list_detailed(subject_key="a:1")
    ),
    # --- condition sets, their rules, user attributes ---------------------------------------
    "condition_sets.create": case(
        lambda p: p.api.condition_sets.create(
            ConditionSetCreate(
                key="adults",
                name="Adults",
                type="userset",
                conditions={"allOf": [{"user.age": {"greater-than": 17}}]},
                resource_id=UUID_A,
            )
        )
    ),
    "condition_sets.update": case(
        lambda p: p.api.condition_sets.update("adults", {"parent_id": None, "name": "Grown-ups"})
    ),
    "condition_set_rules.create": case(
        lambda p: p.api.condition_set_rules.create(
            ConditionSetRuleCreate(
                user_set="adults", permission="document:read", resource_set="docs"
            )
        )
    ),
    "condition_set_rules.delete": case(
        lambda p: p.api.condition_set_rules.delete(
            {"user_set": "adults", "permission": "document:read", "resource_set": "docs"}
        )
    ),
    "user_attributes.create": case(
        lambda p: p.api.user_attributes.create({"key": "age", "type": "number"})
    ),
    # --- user invites, groups, projects, environments, PDPs ---------------------------------
    "user_invites.create": case(
        lambda p: p.api.user_invites.create(
            {
                "key": "inv-1",
                "status": "pending",
                "email": "invitee@example.com",
                "first_name": "In",
                "last_name": "Vitee",
                "role_id": str(UUID_A),
                "tenant_id": UUID_B,
                "resource_instance_id": str(UUID_A),
            }
        )
    ),
    "user_invites.approve": case(
        lambda p: p.api.user_invites.approve(
            str(UUID_A), {"email": "invitee@example.com", "key": "inv-1", "attributes": {}}
        )
    ),
    "user_invites.list": case(lambda p: p.api.user_invites.list()),
    "groups.create": case(
        lambda p: p.api.groups.create({"group_instance_key": "g1", "group_tenant": "t1"})
    ),
    "groups.assign_role": case(
        lambda p: p.api.groups.assign_role(
            "g1",
            {"role": "editor", "resource": "document", "resource_instance": "d1", "tenant": "t1"},
        )
    ),
    "groups.assign_user": case(lambda p: p.api.groups.assign_user("g1", "u1", "t1")),
    "groups.list": case(lambda p: p.api.groups.list()),
    "projects.create": case(
        lambda p: p.api.projects.create(
            ProjectCreate(
                key="proj",
                name="Project",
                initial_environments=[EnvironmentCreate(key="dev", name="Dev")],
            )
        ),
        key="organization",
    ),
    "projects.update": case(
        lambda p: p.api.projects.update("proj", {"description": None}), key="organization"
    ),
    "projects.list": case(lambda p: p.api.projects.list(), key="organization"),
    "environments.create": case(
        lambda p: p.api.environments.create("proj", {"key": "stage", "name": "Stage"}),
        key="project",
    ),
    "environments.update": case(
        lambda p: p.api.environments.update(
            "proj", "stage", {"jwks": {"ttl": 60, "url": None}, "settings": {"a": [1, 2]}}
        ),
        key="project",
    ),
    "environments.copy": case(
        lambda p: p.api.environments.copy(
            "proj",
            "stage",
            EnvironmentCopy(
                target_env={"new": {"key": "copy", "name": "Copy"}},
                conflict_strategy="overwrite",
            ),
        ),
        key="project",
    ),
    "environments.get_api_key": case(
        lambda p: p.api.environments.get_api_key("proj", "stage"), key="project"
    ),
    "environments.get_stats": case(
        lambda p: p.api.environments.get_stats("proj", "stage"), key="project"
    ),
    "pdps.refresh": case(lambda p: p.api.pdps.refresh(reason="wire check")),
    # --- the PDP: decision queries and its API ----------------------------------------------
    "check.string_resource": case(
        lambda p: p.check("u1", "read", "document:doc-1"), response={"allow": True}
    ),
    "check.dict_user_and_resource": case(
        lambda p: p.check(
            {"key": "u1", "firstName": "Ada", "attributes": {"age": 30}, "roles": None},
            "read",
            {"type": "document", "tenant": "t1", "attributes": {"private": False}},
            {"ip": "10.0.0.1"},
        ),
        response={"allow": False, "debug": {"reason": "no role"}},
    ),
    "check.user_field_names": case(
        lambda p: p.check(
            {"key": "u1", "first_name": "Ada", "email": None, "extra_key": "ignored"},
            "read",
            {"type": "document", "key": "doc-1", "context": {"tenant": "t9"}},
        ),
        response={"allow": True},
    ),
    "bulk_check": case(
        lambda p: p.bulk_check(
            [
                {"user": "u1", "action": "read", "resource": "document:doc-1"},
                {
                    "user": {"key": "u2", "lastName": "B"},
                    "action": "write",
                    "resource": {"type": "folder", "tenant": "t2"},
                    "context": {"k": "v"},
                },
            ]
        ),
        response={"allow": [{"allow": True}, {"allow": False}]},
    ),
    "get_user_permissions": case(
        lambda p: p.get_user_permissions(
            {"key": "u1", "email": "u1@example.com"}, tenants=["t1"], resource_types=["document"]
        ),
        response={
            "__tenant__:t1": {
                "tenant": {"key": "t1", "attributes": {}},
                "permissions": ["document:read"],
                "roles": ["viewer"],
            }
        },
    ),
    "get_user_tenants": case(
        lambda p: p.get_user_tenants("u1"),
        response=[{"key": "t1", "attributes": {"tier": "gold"}}, {"key": "t2"}],
    ),
    "check_all_tenants": case(
        lambda p: p.check_all_tenants("u1", "read", "document"),
        response={"allowed_tenants": [{"allow": True, "tenant": {"key": "t1"}}]},
    ),
    "authorized_users": case(
        lambda p: p.authorized_users("read", {"type": "document", "key": "doc-1"}),
        response={
            "resource": "document:doc-1",
            "tenant": "default",
            "users": {
                "u1": [
                    {"user": "u1", "tenant": "default", "resource": "document:doc-1", "role": "r"}
                ]
            },
        },
    ),
    "filter_objects": case(
        lambda p: p.filter_objects(
            "u1", "read", {}, [{"type": "document", "key": "a"}, {"type": "document", "key": "b"}]
        ),
        response={"allow": [{"allow": True}, {"allow": False}]},
    ),
    "check_url": case(
        lambda p: p.check_url("u1", "GET", "https://app.example.com/docs/1", "t1"),
        response={"allow": True},
    ),
    "pdp_api.role_assignments.list": case(
        lambda p: p.pdp_api.role_assignments.list(user_key="u1", tenant_key="t1"),
        response=[
            {"user": "u1", "role": "admin", "tenant": "t1"},
            {"user": "u1", "role": "editor", "tenant": "t1", "resource_instance": "document:a"},
        ],
    ),
    # --- elements --------------------------------------------------------------------------
    "elements.login_as": case(
        lambda p: p.elements.login_as("u1", UUID_B),
        response={
            "redirect_url": "https://app.example.com/login?t=x",
            "token": "elements_login_token_000",
            "element_bearer_token": "elements_bearer_token_000",
            "extra": None,
            "unknown_field": [1, 2],
        },
    ),
    # --- reads and deletes of roles, tenants, resources and resource instances -------------
    "roles.get": case(lambda p: p.api.roles.get("admin")),
    "roles.list": case(lambda p: p.api.roles.list(page=2, per_page=5)),
    "roles.delete": case(lambda p: p.api.roles.delete("admin")),
    "tenants.get": case(lambda p: p.api.tenants.get("t1")),
    "resources.get": case(lambda p: p.api.resources.get("document")),
    "resources.delete": case(lambda p: p.api.resources.delete("document")),
    "resource_instances.list_detailed": case(
        lambda p: p.api.resource_instances.list_detailed(
            page=2, per_page=5, tenant_key="t1", resource_key="document", search_key="doc"
        )
    ),
    # --- input pydantic 1 converted, which pydantic 2 converts only when told to -----------
    # users.sync() takes a UserCreate or a dict: a dict that is a UserCreate once its numbers
    # are strings is sent as that UserCreate, and one that is not a UserCreate as it is.
    "users.sync.int_key": case(lambda p: p.api.users.sync({"key": 123})),
    "users.sync.int_field": case(lambda p: p.api.users.sync({"key": "s1", "first_name": 7})),
    "users.sync.invalid_dict": case(
        lambda p: p.api.users.sync({"key": "s2", "email": "not-an-email", "first_name": 7})
    ),
    # A subclass instance in a model's field is sent with the subclass's fields.
    "users.bulk_create.subclass": case(
        lambda p: p.api.users.bulk_create(
            [_UserWithTeam(key="s3", team="ops"), _UserWithTeam(key="s4")]
        )
    ),
    "resources.create.nested_subclass": case(
        lambda p: p.api.resources.create(
            ResourceCreate(key="report", name="Report", actions={"read": _ActionWithCost(cost=2)})
        )
    ),
    # A field set after validation, which neither version checks, is sent as it is.
    "resources.create.set_after_validation": case(
        lambda p: p.api.resources.create(_resource_set_after_validation())
    ),
    "users.create.set_after_validation": case(
        lambda p: p.api.users.create(_user_set_after_validation())
    ),
    "users.assign_role.set_after_validation": case(
        lambda p: p.api.users.assign_role(_assignment_set_after_validation())
    ),
    # A caller's json_encoders, and a caller's own pydantic.v1 models and values.
    "users.create.json_encoders": case(lambda p: p.api.users.create(_user_with_encoders())),
    "users.create.pydantic_v1_values": case(
        lambda p: p.api.users.create(UserCreate(key="u-v1", attributes=_pydantic_v1_attributes()))
    ),
    # A dict for users.sync() with a value pydantic 1 did not convert, beside one it converted
    # or alone: 3.2.0 sent it as it was.
    "users.sync.bool_beside_invalid_email": case(
        lambda p: p.api.users.sync({"key": "s8", "email": "not-an-email", "first_name": True})
    ),
    "users.sync.list_field": case(lambda p: p.api.users.sync({"key": "s9", "first_name": ["Ann"]})),
    # Subclass instances deeper in a model, beside instances of the SDK's own class, with
    # fields left unset or set to None, and in an `Any` field: each is sent with its own fields.
    "users.bulk_create.subclass_two_deep": case(
        lambda p: p.api.users.bulk_create(
            [
                _UserWithTeam(
                    key="s10",
                    team="ops",
                    role_assignments=[
                        _RoleWithNote(role="r", tenant="t", note="n"),
                        UserRoleCreate(role="s", tenant="t"),
                        _RoleWithNote(role="q", tenant="t"),
                    ],
                )
            ]
        )
    ),
    "resources.create.subclass_unset_and_none": case(
        lambda p: p.api.resources.create(
            ResourceCreate(
                key="ledger",
                name="Ledger",
                actions={"read": _ActionWithCost(name=None), "write": _ActionWithCost(cost=2)},
            )
        )
    ),
    "users.create.subclass_in_attributes": case(
        lambda p: p.api.users.create(
            UserCreate(key="u-held", attributes={"action": _ActionWithCost(name="Go", cost=3)})
        )
    ),
    # A dict for users.sync() whose only invalid values are ones pydantic 1 converted, a bool
    # into a string or pairs into a dict or a model: 3.2.0 sent it converted.
    "users.sync.bool_field": case(lambda p: p.api.users.sync({"key": "s5", "first_name": True})),
    "users.sync.bool_key": case(lambda p: p.api.users.sync({"key": True})),
    "users.sync.pairs_field": case(
        lambda p: p.api.users.sync({"key": "s6", "attributes": [("team", "ops")]})
    ),
    "users.sync.pairs_role_assignment": case(
        lambda p: p.api.users.sync({"key": "s7", "role_assignments": [[("role", "admin")]]})
    ),
}

# The cases that need pydantic.v1, which works on Python 3.14 from pydantic 2.13 on.
PYDANTIC_V1_CASES = frozenset({"users.create.pydantic_v1_values"})


def _context(key: str) -> ApiContext:
    """The SDK's API context once it has looked up an API key of ``key``'s level."""
    context = ApiContext()
    if key == "organization":
        context._save_api_key_accessible_scope(org=ORG)
        context.set_organization_level_context(ORG)
    elif key == "project":
        context._save_api_key_accessible_scope(org=ORG, project=PROJECT)
        context.set_project_level_context(ORG, PROJECT)
    else:
        context._save_api_key_accessible_scope(org=ORG, project=PROJECT, environment=ENVIRONMENT)
        context.set_environment_level_context(ORG, PROJECT, ENVIRONMENT)
    return context


class _Recorder(BaseHTTPRequestHandler):
    """Records each request and answers it with the server's current response."""

    def _answer(self) -> None:
        server = cast("_Server", self.server)
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        target = urlsplit(self.path)
        server.requests.append(
            {
                "method": self.command,
                "path": target.path,
                "query": sorted(parse_qsl(target.query, keep_blank_values=True)),
                "content_type": self.headers.get("Content-Type"),
                "body": json.loads(body) if body else None,
            }
        )
        response = server.response
        if response is None:
            self.send_response(204)
            self.end_headers()
            return
        payload = json.dumps(response).encode()
        self.send_response(server.status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = _answer  # noqa: N815 - http.server's names

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002 - http.server's name
        """Log nothing."""


class _Server(ThreadingHTTPServer):
    requests: list[dict[str, Any]]
    status: int
    response: object


@contextmanager
def _serving() -> Generator[_Server]:
    server = _Server(("127.0.0.1", 0), _Recorder)
    server.requests = []
    server.response = None
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def normalized(value: object, model_fields: Callable[[object], dict[str, Any] | None]) -> object:
    """``value`` as JSON that two SDK versions' results can be compared by.

    ``model_fields`` returns, for a model, its class name, declared field values, the names
    of the declared fields that were set and its extra fields; None for anything else. Each
    SDK version brings its own, since pydantic 1 and pydantic 2 models expose them
    differently.
    """
    model = model_fields(value)
    if model is not None:
        return {
            "model": model["model"],
            "fields": {k: normalized(v, model_fields) for k, v in model["fields"].items()},
            "set": sorted(model["set"]),
            "extra": {k: normalized(v, model_fields) for k, v in model["extra"].items()},
        }
    if isinstance(value, dict):
        return {str(k): normalized(v, model_fields) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [normalized(v, model_fields) for v in value]
    return _normalized_leaf(value)


def _normalized_leaf(value: object) -> object:
    """A value that holds no other, as JSON: tagged with its type where JSON has none."""
    if isinstance(value, Enum):
        return {"enum": type(value).__name__, "value": value.value}
    if isinstance(value, dt.datetime | dt.date | dt.time):
        return {type(value).__name__: value.isoformat()}
    if isinstance(value, uuid.UUID):
        return {"uuid": str(value)}
    if value is None or type(value) in {bool, int, float, str}:
        return value
    return {"type": type(value).__name__, "str": str(value)}


def _config(target: Case, base_url: str) -> PermitConfig:
    return PermitConfig(
        token=TOKEN, api_url=base_url, pdp=base_url, api_context=_context(target.key)
    )


async def _run_case(target: Case, base_url: str) -> object:
    async with Permit(_config(target, base_url)) as permit:
        return await target.invoke(permit)


def _run_case_blocking(target: Case, base_url: str) -> object:
    with BlockingPermit(_config(target, base_url)) as permit:
        # The blocking client's methods return the result the async client's await gives.
        return target.invoke(permit)


def run(
    responses: dict[str, object],
    model_fields: Callable[[object], dict[str, Any] | None],
    *,
    blocking: bool = False,
) -> dict[str, dict[str, Any]]:
    """Make every call of ``CASES``, each answered with its response.

    Args:
        responses: The response of each case that does not give its own: a JSON body, or
            None for a 204 with no body.
        model_fields: See ``normalized``.
        blocking: Make the calls with the blocking client, ``permit.sync.Permit``, rather
            than the async one.

    Returns:
        For each case: the status and response served, the requests sent and the call's
            result, or the type, message and parsed ``content`` of the error it raised.
    """
    results: dict[str, dict[str, Any]] = {}
    with _serving() as server:
        base_url = f"http://127.0.0.1:{server.server_address[1]}"
        for name, target in CASES.items():
            server.requests = []
            server.status = target.status
            server.response = target.response if target.has_response else responses[name]
            outcome: dict[str, Any] = {"status": server.status, "response": server.response}
            try:
                if blocking:
                    result = _run_case_blocking(target, base_url)
                else:
                    result = asyncio.run(_run_case(target, base_url))
            except Exception as error:
                outcome["error"] = {
                    "type": type(error).__name__,
                    "message": str(error).replace(base_url, "<server>"),
                    "content": normalized(getattr(error, "content", None), model_fields),
                }
            else:
                outcome["result"] = normalized(result, model_fields)
            outcome["requests"] = server.requests
            results[name] = outcome
    return results
