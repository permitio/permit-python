"""Models written against permit 3.2.0, whose SDK models were pydantic v1 models."""

from typing import Any, Dict, List, Set

from pydantic.v1 import parse_obj_as

from permit import BaseModel, EmailConfigurationRead, ResourceRead, UserRead
from permit.api.models import PaginatedResultAccessRequestRead


class Document(ResourceRead):
    class Config:
        frozen = True


class Settings(BaseModel):
    name: str


def parse_user(raw: Dict[str, Any]) -> UserRead:
    return UserRead.parse_obj(raw)


def parse_users(raw: List[Dict[str, Any]]) -> List[UserRead]:
    return parse_obj_as(List[UserRead], raw)


def user_json(user: UserRead) -> str:
    return user.json()


def provider(configuration: EmailConfigurationRead) -> str:
    return configuration.__root__.email_provider_type


def changed(user: UserRead) -> Set[str]:
    return user.__fields_set__


def no_requests() -> PaginatedResultAccessRequestRead:
    return PaginatedResultAccessRequestRead(data=[], total_count=0, page_count=0)
