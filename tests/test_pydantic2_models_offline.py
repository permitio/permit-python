"""Offline tests of what permit 4.0's native pydantic 2 models keep from permit 3.x (PER-16236).

permit 3.x validated with pydantic's v1 API. The SDK's models and validated methods now run on
pydantic 2 with the settings in permit/api/model_base.py, which keep three things 3.x did: a
validation error does not repeat the value it refused, a number passed for a string field is
taken as its string, and each configuration has its own context.
"""

from typing import Any

import pytest
from pydantic import BaseModel, ValidationError
from pytest_httpserver import HTTPServer

from permit import Permit, PermitConfig
from permit.api.models import UserCreate, UserRead
from tests.utils import FACTS

SECRET = "not-an-address-but-personal-data"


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


def test_a_model_validation_error_leaves_out_the_value() -> None:
    with pytest.raises(ValidationError) as caught:
        UserCreate(key="user-1", email=SECRET)

    assert SECRET not in str(caught.value)
    assert "input_value" not in str(caught.value)
    assert [error["loc"] for error in caught.value.errors()] == [("email",)]


async def test_a_method_validation_error_leaves_out_the_value(
    httpserver: HTTPServer, config: PermitConfig
) -> None:
    with pytest.raises(ValidationError) as caught:
        await Permit(config).api.users.get([SECRET])  # type: ignore[arg-type]  # ty: ignore[invalid-argument-type]

    assert SECRET not in str(caught.value)
    assert httpserver.log == []


@pytest.mark.parametrize(("value", "expected"), [(123, "123"), (1.5, "1.5")])
def test_a_number_for_a_string_field_is_taken_as_its_string(value: object, expected: str) -> None:
    assert UserCreate(key=value).key == expected


def test_a_bool_for_a_string_field_is_refused() -> None:
    with pytest.raises(ValidationError, match="Input should be a valid string"):
        UserCreate(key=True)


async def test_a_number_key_reaches_the_url_as_its_string(
    httpserver: HTTPServer, config: PermitConfig
) -> None:
    body: dict[str, Any] = {
        "key": "123",
        "id": "a" * 32,
        "organization_id": "b" * 32,
        "project_id": "c" * 32,
        "environment_id": "d" * 32,
        "created_at": "2026-01-01T00:00:00Z",
        "updated_at": "2026-01-01T00:00:00Z",
    }
    httpserver.expect_request(f"{FACTS}/users/123", method="GET").respond_with_json(body)

    user = await Permit(config).api.users.get(123)  # type: ignore[arg-type]  # ty: ignore[invalid-argument-type]

    assert user.key == "123"


def test_each_configuration_has_its_own_context_and_settings() -> None:
    first = PermitConfig(token="permit_key_first_not_a_real_key")
    second = PermitConfig(token="permit_key_second_not_a_real_key")

    assert first.api_context is not second.api_context
    assert first.log is not second.log
    assert first.multi_tenancy is not second.multi_tenancy
