"""Offline tests for the API models regenerated from the current OpenAPI spec (PER-20583).

``permit/api/models.py`` is generated from https://api.permit.io/v2/openapi.json. These tests
pin what the regeneration changed that callers can see: values the API sends that the old
models rejected, the error codes it added, and the classes it renamed, whose old names stay
importable until permit 4.0. They also pin the hand fixes a regeneration has to re-apply
(CONTRIBUTING.md, "Regenerating the API models"), so a regeneration that drops one fails here.

Each test parses a model directly: no SDK method returns these models, or the wire tests
already cover the method. No API key, PDP or network is involved.
"""

from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

import pytest

import permit
from permit.api import models

NOW = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc).isoformat()

# The old name of each class the spec renamed, and the name it has now. Each new name
# replaces two old ones.
RENAMED = {
    "DataGeneratorLibSchemasSchemaOpalDataConditionSetData": "ConditionSetData",
    "DataGeneratorLibSchemasSchemaOpalDataResourceInstanceAttributeData": (
        "ResourceInstanceAttributeData"
    ),
    "DataGeneratorLibSchemasSchemaOpalDataRoleData": "RoleData",
    "DataGeneratorLibSchemasSchemaOpalDataTenantData": "TenantData",
    "DataGeneratorLibSchemasSchemaOpalDataUserData": "UserData",
    "PermitBackendSchemasSchemaOpalDataConditionSetData": "ConditionSetData",
    "PermitBackendSchemasSchemaOpalDataResourceInstanceAttributeData": (
        "ResourceInstanceAttributeData"
    ),
    "PermitBackendSchemasSchemaOpalDataRoleData": "RoleData",
    "PermitBackendSchemasSchemaOpalDataTenantData": "TenantData",
    "PermitBackendSchemasSchemaOpalDataUserData": "UserData",
}

FULL_DATA_CLASSES = [
    "DataGeneratorLibSchemasSchemaOpalDataFullData",
    "PermitBackendSchemasSchemaOpalDataFullData",
]

# The codes the spec added to ErrorCode after 3.0's models were generated.
NEW_ERROR_CODES = [
    "CONDITION_SET_OVER_DEPTH",
    "KEY_SCOPE",
    "NOT_PROVISIONED",
    "POLICY_BUILD_NOT_RECORDED",
    "POLICY_GUARD_PROTECTED",
]


@pytest.mark.parametrize(("old", "new"), sorted(RENAMED.items()))
def test_a_renamed_class_keeps_its_old_name_in_both_modules(old: str, new: str) -> None:
    replacement = getattr(models, new)

    assert getattr(models, old) is replacement
    assert getattr(permit, old) is replacement
    assert old in permit.__all__
    assert new in permit.__all__


def full_data(**overrides: Any) -> dict[str, Any]:
    """An OPAL full-data document with every field the schema requires, plus ``overrides``."""
    document: dict[str, Any] = {
        "users": {},
        "tenants": {},
        "roles": {},
        "condition_set_rules": {},
        "relationships": {},
        "resource_types": {},
        "role_assignments": {},
        "role_permissions": {},
        "condition_sets": {},
    }
    document.update(overrides)
    return document


@pytest.mark.parametrize("full_data_class", FULL_DATA_CLASSES)
def test_full_data_parses_the_nulls_the_api_sends(full_data_class: str) -> None:
    model = getattr(models, full_data_class)

    parsed = model.parse_obj(
        full_data(
            users={"alice": {"roleAssignments": None, "attributes": None}},
            tenants={"default": {"attributes": None}},
            roles={"viewer": {"grants": None}},
            role_permissions={"document": {"viewer": {"grants": None}}},
            condition_sets={"us": {"type": "userset", "key": "us"}},
            resource_instances={"document:1": {"tenant": None, "attributes": {"a": 1}}},
            mapping_rules={"document": [{"url": "/doc", "action": None}]},
        )
    )

    assert parsed.users["alice"].roleAssignments is None
    assert parsed.users["alice"].attributes is None
    assert parsed.tenants["default"].attributes is None
    assert parsed.roles["viewer"].grants is None
    assert parsed.role_permissions["document"]["viewer"].grants is None
    assert parsed.mapping_rules["document"][0]["action"] is None
    # What the old names read: objects of the renamed classes.
    assert isinstance(parsed.users["alice"], models.DataGeneratorLibSchemasSchemaOpalDataUserData)
    assert isinstance(parsed.roles["viewer"], models.PermitBackendSchemasSchemaOpalDataRoleData)
    assert isinstance(
        parsed.condition_sets["us"], models.PermitBackendSchemasSchemaOpalDataConditionSetData
    )
    assert isinstance(
        parsed.resource_instances["document:1"],
        models.DataGeneratorLibSchemasSchemaOpalDataResourceInstanceAttributeData,
    )


@pytest.mark.parametrize("code", NEW_ERROR_CODES)
def test_error_code_declares_the_codes_the_api_added(code: str) -> None:
    assert code in models.ErrorCode.__members__
    assert models.ErrorCode[code].value == code


def test_pdp_values_parse_without_the_factdb_settings_the_api_dropped() -> None:
    values = {
        "BACKEND_SERVICE_URL": "https://api.example.com",
        "OPA_DECISION_LOG_ENABLED": True,
        "OPA_DECISION_LOG_INGRESS_ROUTE": "/v1/decision_logs/ingress",
        "OPA_DECISION_LOG_INGRESS_BACKEND_TIER_URL": "https://logs.example.com",
        "CONTROL_PLANE_RELAY_JWT_TIER": "https://relay.example.com/jwt",
        "CONTROL_PLANE_RELAY_API": "https://relay.example.com",
        "CONTROL_PLANE_PDP_DELTAS_API": "https://deltas.example.com",
    }

    parsed = models.PdpValues.parse_obj(values)

    assert parsed.dict() == values


def api_history_event(**fields: Any) -> dict[str, Any]:
    """An API history event with every field the schema requires, plus ``fields``."""
    return {
        "timestamp": NOW,
        "method": "POST",
        "path": "/v2/facts/p/e/users",
        "success": True,
        "status": 200,
        "client_ip": "203.0.113.7",
        "actor_type": "api_key",
        "actor_id": str(uuid4()),
        "id": str(uuid4()),
        **fields,
    }


def test_api_history_event_bodies_stay_the_text_the_api_sent() -> None:
    request_body = '{"key": "user-1", "first_name": "Zoë"}'

    parsed = models.APIHistoryEventFullRead.parse_obj(
        api_history_event(request_body=request_body, response_body="")
    )

    assert parsed.request_body == request_body
    assert parsed.response_body == ""


def test_http_methods_members_are_their_strings() -> None:
    assert isinstance(models.HttpMethods.post, str)
    assert models.HttpMethods.post == "post"
    assert models.OPALHttpFetcherConfig.parse_obj({"method": "put"}).method == "put"


def elements_config(**fields: Any) -> dict[str, Any]:
    """An elements config read with every field the schema requires, plus ``fields``."""
    return {
        "key": "user-management",
        "id": str(uuid4()),
        "organization_id": str(uuid4()),
        "project_id": str(uuid4()),
        "environment_id": str(uuid4()),
        "created_at": NOW,
        "updated_at": NOW,
        "is_active": True,
        "name": "User management",
        "elements_type": "user_management",
        "settings": {},
        "roles_to_levels": {},
        **fields,
    }


def test_elements_config_settings_keep_the_nulls_the_api_sends() -> None:
    settings = {"logo_url": None, "rows_per_page": 25, "dark_mode": True, "title": "Users"}

    parsed = models.ElementsConfigRead.parse_obj(elements_config(settings=settings))

    assert parsed.settings == settings


# --- hand fixes a regeneration has to re-apply ------------------------------------------


def test_opal_update_callback_parses_each_fetcher_config() -> None:
    """Hand fix: the generator types the spec's ``[url, config]`` pair as a bare ``list``."""
    parsed = models.OPALUpdateCallback.parse_obj(
        {
            "callbacks": [
                "https://hooks.example.com/plain",
                ["https://hooks.example.com/post", {"method": "post", "headers": {"X-A": "1"}}],
            ]
        }
    )

    plain, pair = parsed.callbacks
    assert isinstance(pair, list)
    url, config = pair
    assert plain == "https://hooks.example.com/plain"
    assert url == "https://hooks.example.com/post"
    assert isinstance(config, models.OPALHttpFetcherConfig)
    assert config.method is models.HttpMethods.post
    assert config.headers == {"X-A": "1"}


def test_elements_user_invite_read_parses_without_the_fields_the_api_omits() -> None:
    """Hand fix: the spec requires four fields that the API leaves out of user invites."""
    parsed = models.ElementsUserInviteRead.parse_obj(
        {
            "id": str(uuid4()),
            "organization_id": str(uuid4()),
            "project_id": str(uuid4()),
            "environment_id": str(uuid4()),
            "email": "bob@example.com",
            "role_id": str(uuid4()),
            "tenant_id": str(uuid4()),
            "status": "pending",
            "created_at": NOW,
            "updated_at": NOW,
        }
    )

    assert parsed.key is None
    assert parsed.first_name is None
    assert parsed.last_name is None
    assert parsed.resource_instance_id is None


def test_the_access_request_page_the_spec_renamed_stays_importable() -> None:
    """Hand fix: the spec replaced it with PaginatedResultAccessRequestList, of another item."""
    page = permit.PaginatedResultAccessRequestRead.parse_obj(
        {"data": [], "total_count": 0, "page_count": 0}
    )

    assert page.data == []
    assert "PaginatedResultAccessRequestRead" in permit.__all__
    assert models.PaginatedResultAccessRequestRead is permit.PaginatedResultAccessRequestRead


def test_error_code_takes_a_code_the_models_do_not_declare() -> None:
    """Hand fix (PER-18041): ``ErrorCode`` is open, so a code the API adds later still parses."""
    declared = list(models.ErrorCode)

    code = models.ErrorCode("__not_a_code__")

    assert isinstance(code, models.ErrorCode)
    assert code.value == "__not_a_code__"
    assert code.name == "__not_a_code__"
    assert code == "__not_a_code__"
    # Not kept: each parse builds its own member, and the declared members stay as they were,
    # so codes the API sends cannot grow the class.
    assert models.ErrorCode("__not_a_code__") is not code
    assert list(models.ErrorCode) == declared
    assert "__not_a_code__" not in models.ErrorCode.__members__


def test_error_code_keeps_returning_the_declared_member_for_a_declared_code() -> None:
    assert models.ErrorCode("NOT_FOUND") is models.ErrorCode.NOT_FOUND


# tests/test_unknown_error_code_offline.py sends null, numbers, booleans, lists and objects
# over the wire. A number would read as a code if `_missing_` turned values into strings,
# and bytes if it decoded them.
@pytest.mark.parametrize("value", [404, b"NOT_FOUND"])
def test_error_code_still_rejects_a_value_that_is_not_a_string(value: object) -> None:
    with pytest.raises(ValueError, match="is not a valid ErrorCode"):
        models.ErrorCode(value)


def test_error_details_parses_an_unknown_code_into_its_error_code_field() -> None:
    details = models.ErrorDetails.parse_obj(
        {"id": "request-1", "title": "Something new", "error_code": "SOME_CODE_ADDED_LATER"}
    )

    assert details.error_code.value == "SOME_CODE_ADDED_LATER"
    assert models.ErrorDetails.__fields__["error_code"].type_ is models.ErrorCode
    assert models.ErrorDetails.__fields__["error_code"].required
