"""Offline tests for the API models regenerated from the current OpenAPI spec (PER-20583).

``permit/api/models.py`` is generated from https://api.permit.io/v2/openapi.json. These tests
pin what the regeneration changed that callers can see: values the API sends that the old
models rejected, the error codes it added, and the classes it renamed, whose old names
permit 4.0 removed. They also pin the hand fixes a regeneration has to re-apply
(CONTRIBUTING.md, "Regenerating the API models"), so a regeneration that drops one fails here.

Each test parses a model directly: no SDK method returns these models, or the wire tests
already cover the method. No API key, PDP or network is involved.
"""

from datetime import UTC, datetime
from types import ModuleType
from typing import Any
from uuid import uuid4

import pytest

import permit
from permit.api import models

NOW = datetime(2026, 1, 1, 12, 0, tzinfo=UTC).isoformat()

# The old name of each class the spec renamed, and the name it has now: permit 3 kept the old
# names, and 4.0 removed them. Each new OPAL data name replaces two old ones.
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
    # Not an alias: permit 3 kept the class by hand after the spec replaced it, with another
    # item model.
    "PaginatedResultAccessRequestRead": "PaginatedResultAccessRequestList",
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


@pytest.mark.parametrize("module", [models, permit], ids=["models", "permit"])
@pytest.mark.parametrize("name", [*sorted(RENAMED), "NoSuchModel"])
def test_an_old_class_name_raises_attribute_error_as_a_name_never_defined(
    module: ModuleType, name: str
) -> None:
    with pytest.raises(
        AttributeError, match=rf"^module '{module.__name__}' has no attribute '{name}'$"
    ):
        getattr(module, name)
    assert name not in permit.__all__


@pytest.mark.parametrize("new", sorted(set(RENAMED.values())))
def test_the_name_that_replaced_an_old_one_is_exported(new: str) -> None:
    assert getattr(permit, new) is getattr(models, new)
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

    parsed = model.model_validate(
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
    # Objects of the classes the spec renamed.
    assert isinstance(parsed.users["alice"], models.UserData)
    assert isinstance(parsed.roles["viewer"], models.RoleData)
    assert isinstance(parsed.condition_sets["us"], models.ConditionSetData)
    assert isinstance(parsed.resource_instances["document:1"], models.ResourceInstanceAttributeData)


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

    parsed = models.PdpValues.model_validate(values)

    assert parsed.model_dump() == values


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

    parsed = models.APIHistoryEventFullRead.model_validate(
        api_history_event(request_body=request_body, response_body="")
    )

    assert parsed.request_body == request_body
    assert parsed.response_body == ""


def test_http_methods_members_are_their_strings() -> None:
    assert isinstance(models.HttpMethods.post, str)
    assert models.HttpMethods.post == "post"
    assert models.OPALHttpFetcherConfig.model_validate({"method": "put"}).method == "put"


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

    parsed = models.ElementsConfigRead.model_validate(elements_config(settings=settings))

    assert parsed.settings == settings


# --- hand fixes a regeneration has to re-apply ------------------------------------------


def test_opal_update_callback_parses_each_fetcher_config() -> None:
    """Hand fix: the generator types the spec's ``[url, config]`` pair as a bare ``list``."""
    parsed = models.OPALUpdateCallback.model_validate(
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


@pytest.mark.parametrize(
    ("field", "model"),
    [
        ("organization_object", models.OrganizationObj),
        ("project_object", models.ProjectObj),
        ("environment_object", models.EnvironmentObj),
        ("pdp_config_object", models.PdpConfigObj),
    ],
)
def test_audit_log_objects_parse_into_their_model(field: str, model: type) -> None:
    """Hand fix: a union of a model and a dict tries the model first, as pydantic 1 did.

    pydantic 2's default union mode keeps the dict the JSON gave, since the model's fields
    read only after a conversion, such as of a string to a UUID or a datetime.
    """
    sent = {"id": str(uuid4()), "key": "k", "name": "n", "created_at": NOW, "updated_at": NOW}

    parsed = models.AuditLogObjectsModel.model_validate({field: sent})

    assert isinstance(getattr(parsed, field), model)


def test_an_audit_log_object_that_is_not_its_model_stays_a_dict() -> None:
    parsed = models.AuditLogObjectsModel.model_validate({"project_object": {"key": "only"}})

    assert parsed.project_object == {"key": "only"}


def test_data_source_entry_data_parses_into_json_patch_actions() -> None:
    """Hand fix: a union of a list of models and a bare list tries the models first."""
    parsed = models.DataSourceEntryWithPollingInterval.model_validate(
        {
            "url": "https://data.example.com",
            "data": [{"op": "add", "path": "/a", "value": 1}, {"op": 7, "path": "/b"}],
        }
    )

    assert isinstance(parsed.data, list)
    first, second = parsed.data
    assert isinstance(first, models.JSONPatchAction)
    assert (first.op, first.path, first.value) == ("add", "/a", 1)
    assert isinstance(second, models.JSONPatchAction)
    assert second.op == "7"


@pytest.mark.parametrize("data", [[1, "two"], [{"not": "a patch"}], {"a": 1}])
def test_data_source_entry_data_that_is_not_a_patch_stays_as_it_is(data: object) -> None:
    parsed = models.DataSourceEntryWithPollingInterval.model_validate({"url": "u", "data": data})

    assert parsed.data == data


def test_elements_user_invite_read_parses_without_the_fields_the_api_omits() -> None:
    """Hand fix: the spec requires four fields that the API leaves out of user invites."""
    parsed = models.ElementsUserInviteRead.model_validate(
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
    details = models.ErrorDetails.model_validate(
        {"id": "request-1", "title": "Something new", "error_code": "SOME_CODE_ADDED_LATER"}
    )

    assert details.error_code.value == "SOME_CODE_ADDED_LATER"
    assert models.ErrorDetails.model_fields["error_code"].annotation is models.ErrorCode
    assert models.ErrorDetails.model_fields["error_code"].is_required()
