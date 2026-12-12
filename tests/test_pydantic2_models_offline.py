"""Offline tests of what permit 4.0's native pydantic 2 models keep from permit 3.x (PER-16236).

permit 3.x validated with pydantic's v1 API. The SDK's models and validated methods now run on
pydantic 2 with the settings in permit/api/model_base.py, which keep two things 3.x did: a
number passed for a string field is taken as its string, and each configuration has its own
context. tests/test_validation_errors_hide_input_offline.py tests that a validation error does
not repeat the value it refused.
"""

import inspect

import pytest
from pydantic import BaseModel, ConfigDict, ValidationError

from permit import PermitConfig
from permit.api.model_base import PermitBaseModel
from permit.api.models import UserCreate, UserRead
from permit.enforcement.interfaces import ResourceInput


def test_the_sdk_models_are_pydantic_2_models() -> None:
    user = UserRead.model_validate(
        {
            "key": "user-1",
            "id": "a" * 32,
            "organization_id": "b" * 32,
            "project_id": "c" * 32,
            "environment_id": "d" * 32,
            "created_at": "2026-01-01T00:00:00Z",
            "updated_at": "2026-01-01T00:00:00Z",
            "a_field_the_api_added": 1,
        }
    )

    assert isinstance(user, BaseModel)
    assert user.model_extra == {"a_field_the_api_added": 1}
    assert user.model_dump()["a_field_the_api_added"] == 1


def test_a_model_has_the_signature_pydantic_gives_a_plain_model() -> None:
    """FastAPI's Depends(), help() and IDEs read a model's fields from this signature."""

    class Plain(BaseModel):
        model_config = ConfigDict(extra="allow")
        key: str
        email: str | None = None

    class Sdk(PermitBaseModel):
        model_config = ConfigDict(extra="allow")
        key: str
        email: str | None = None

    assert inspect.signature(Sdk) == inspect.signature(Plain)


@pytest.mark.parametrize("model", [UserCreate, ResourceInput, PermitConfig])
def test_the_sdk_models_signatures_take_only_their_fields(model: type[BaseModel]) -> None:
    parameters = inspect.signature(model).parameters.values()

    assert [p.name for p in parameters if p.kind is not p.VAR_KEYWORD] == [
        field.alias or name for name, field in model.model_fields.items()
    ]
    assert all(p.kind in {p.KEYWORD_ONLY, p.VAR_KEYWORD} for p in parameters)


@pytest.mark.parametrize(("value", "expected"), [(123, "123"), (1.5, "1.5")])
def test_a_number_for_a_string_field_is_taken_as_its_string(value: object, expected: str) -> None:
    assert UserCreate(key=value).key == expected


def test_a_bool_for_a_string_field_is_refused() -> None:
    with pytest.raises(ValidationError, match="Input should be a valid string"):
        UserCreate(key=True)


def test_each_configuration_has_its_own_context_and_settings() -> None:
    first = PermitConfig(token="permit_key_first_not_a_real_key")
    second = PermitConfig(token="permit_key_second_not_a_real_key")

    assert first.api_context is not second.api_context
    assert first.log is not second.log
    assert first.multi_tenancy is not second.multi_tenancy
