"""The models in v32_app/app/models.py, migrated to permit 4.0.0."""

from typing import Any, Dict, List, Set

from pydantic import ConfigDict, TypeAdapter
from pydantic.v1 import BaseModel

from permit import EmailConfigurationRead, ResourceRead, UserRead
from permit.api.models import PaginatedResultAccessRequestList


class Document(ResourceRead):
    model_config = ConfigDict(frozen=True)


class Settings(BaseModel):
    name: str


def parse_user(raw: Dict[str, Any]) -> UserRead:
    return UserRead.model_validate(raw)


def parse_users(raw: List[Dict[str, Any]]) -> List[UserRead]:
    return TypeAdapter(List[UserRead]).validate_python(raw)


def user_json(user: UserRead) -> str:
    return user.model_dump_json()


def provider(configuration: EmailConfigurationRead) -> str:
    return configuration.root.email_provider_type


def changed(user: UserRead) -> Set[str]:
    return user.model_fields_set


def no_requests() -> PaginatedResultAccessRequestList:
    return PaginatedResultAccessRequestList(data=[], total_count=0, page_count=0)
