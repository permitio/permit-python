"""Offline tests of the refusal of SDK model subclasses that use pydantic.v1 (PER-16236).

The SDK's models are pydantic 2 models. pydantic 2 does not run pydantic.v1's `@validator` and
`@root_validator`, sets all of pydantic 1's defaults from a `Config` derived from pydantic.v1's
`BaseConfig`, takes a pydantic.v1 `Field(...)` default as the default value itself and ignores
one in an annotation, so `PermitBaseModel` refuses a subclass that has them when it is
created. pydantic 2's own validators, its deprecated v1-style ones, `pydantic.Field` and a plain
`class Config:` are left to pydantic.
"""

import re
import warnings
from pathlib import Path
from typing import Annotated, Any, Generic, TypeVar

import pydantic
import pytest
from pydantic import (
    Field,
    PydanticDeprecatedSince20,
    ValidationError,
    field_validator,
    model_validator,
)

from permit import PermitConfig
from permit.api.models import EmailConfigurationCreate, UserCreate

with warnings.catch_warnings():
    # On Python 3.14, pydantic 2.12.2 to 2.12.5, which the SDK supports there, warn on
    # importing pydantic.v1. These tests only define classes with it, which the SDK refuses.
    warnings.filterwarnings("ignore", "Core Pydantic V1 functionality", UserWarning)
    from pydantic.v1 import BaseConfig as V1BaseConfig
    from pydantic.v1 import Extra as V1Extra
    from pydantic.v1 import Field as V1Field
    from pydantic.v1 import root_validator as v1_root_validator
    from pydantic.v1 import validator as v1_validator

GUIDE = (
    "See M2 in permit's migration guide:"
    " https://github.com/permitio/permit-python/blob/main/MIGRATION.md"
    "#m2-subclasses-are-pydantic-2-models"
)
MIGRATION = Path(__file__).resolve().parents[1] / "MIGRATION.md"
_T = TypeVar("_T")
# pydantic's warning for a class-based config: a PydanticDeprecatedSince20, which is a
# DeprecationWarning, on recent pydantic, and a plain DeprecationWarning on pydantic 2.10.
CLASS_BASED_CONFIG = "Support for class-based `config` is deprecated"


def test_a_subclass_with_a_pydantic_v1_validator_is_refused() -> None:
    with pytest.raises(TypeError) as caught:

        class Checked(UserCreate):
            @v1_validator("key")
            def check_key(cls, value: str) -> str:
                return value

    assert str(caught.value) == (
        "Checked cannot subclass a permit model, a pydantic 2 model, with pydantic.v1's"
        " validators, config or fields:\n"
        "- Checked.check_key is a pydantic.v1 @validator, which pydantic 2 does not run."
        " Use @pydantic.field_validator.\n" + GUIDE
    )


def test_a_subclass_with_a_pydantic_v1_root_validator_is_refused() -> None:
    with pytest.raises(TypeError) as caught:

        class Checked(UserCreate):
            @v1_root_validator(pre=True)
            def check_all(cls, values: dict[str, Any]) -> dict[str, Any]:
                return values

    assert (
        "- Checked.check_all is a pydantic.v1 @root_validator, which pydantic 2 does not run."
        " Use @pydantic.model_validator.\n"
    ) in str(caught.value)


def test_a_subclass_of_permit_config_with_a_pydantic_v1_validator_is_refused() -> None:
    with pytest.raises(TypeError, match=r"Checked\.check_all is a pydantic\.v1 @root_validator"):

        class Checked(PermitConfig):
            @v1_root_validator(skip_on_failure=True)
            def check_all(cls, values: dict[str, Any]) -> dict[str, Any]:
                return values


# pydantic warns about a class-based config before the SDK refuses it: PydanticDeprecatedSince20
# (a DeprecationWarning on pydantic 2.10) for the class, and a UserWarning for each pydantic 1
# setting that pydantic 2 renamed or dropped.
@pytest.mark.filterwarnings(
    "ignore::DeprecationWarning", "ignore:Valid config keys have changed in V2:UserWarning"
)
def test_a_subclass_with_each_pydantic_v1_use_is_refused_with_all_of_them() -> None:
    with pytest.raises(TypeError) as caught:

        class Checked(UserCreate):
            class Config(V1BaseConfig):
                pass

            @v1_validator("key")
            def check_key(cls, value: str) -> str:
                return value

            @v1_root_validator(pre=True)
            def check_all(cls, values: dict[str, Any]) -> dict[str, Any]:
                return values

    assert str(caught.value) == (
        "Checked cannot subclass a permit model, a pydantic 2 model, with pydantic.v1's"
        " validators, config or fields:\n"
        "- Checked.Config derives from pydantic.v1's BaseConfig, whose pydantic 1 defaults,"
        " such as extra='ignore', pydantic 2 would set over the SDK model's settings."
        " Set model_config = pydantic.ConfigDict(...).\n"
        "- Checked.check_key is a pydantic.v1 @validator, which pydantic 2 does not run."
        " Use @pydantic.field_validator.\n"
        "- Checked.check_all is a pydantic.v1 @root_validator, which pydantic 2 does not run."
        " Use @pydantic.model_validator.\n" + GUIDE
    )


def test_the_guide_link_reaches_a_heading_of_the_migration_guide() -> None:
    headings = re.findall(r"^#{1,6} (.+)$", MIGRATION.read_text(), re.MULTILINE)
    # GitHub's anchor: lower case, punctuation other than - and _ dropped, spaces as -.
    anchors = {re.sub(r"[^\w\- ]", "", heading.lower()).replace(" ", "-") for heading in headings}

    assert GUIDE.rsplit("#", 1)[1] in anchors


def test_a_subclass_with_pydantic_2_validators_is_accepted() -> None:
    class Checked(UserCreate):
        @field_validator("key")
        @classmethod
        def upper_key(cls, value: str) -> str:
            return value.upper()

        @model_validator(mode="after")
        def refuse_admin(self) -> "Checked":
            if self.key == "ADMIN":
                message = "no admin"
                raise ValueError(message)
            return self

    assert Checked(key="user-1").key == "USER-1"
    with pytest.raises(ValidationError, match="no admin"):
        Checked(key="admin")


def test_a_subclass_with_pydantic_2s_deprecated_validators_is_accepted() -> None:
    with pytest.warns(PydanticDeprecatedSince20):

        class Checked(UserCreate):
            # Deprecated in pydantic 2, and still run by it: this is the form the SDK accepts.
            @pydantic.validator("key")  # type: ignore[deprecated]  # ty: ignore[deprecated]
            def upper_key(cls, value: str) -> str:
                return value.upper()

            @pydantic.root_validator(skip_on_failure=True)  # type: ignore[deprecated]  # ty: ignore[deprecated]
            def refuse_admin(cls, values: dict[str, Any]) -> dict[str, Any]:
                if values["key"] == "ADMIN":
                    message = "no admin"
                    raise ValueError(message)
                return values

    assert Checked(key="user-1").key == "USER-1"
    with pytest.raises(ValidationError, match="no admin"):
        Checked(key="admin")


def test_methods_named_like_the_pydantic_v1_decorators_are_accepted() -> None:
    class Checked(UserCreate):
        def validator(self) -> str:
            return "a method"

        @classmethod
        def root_validator(cls) -> str:
            return cls.__name__

    assert Checked(key="user-1").validator() == "a method"
    assert Checked.root_validator() == "Checked"


def test_an_attribute_named_config_that_is_not_a_class_is_accepted() -> None:
    # pydantic reads any `Config` attribute as a class-based config, and warns that it is
    # deprecated.
    with pytest.warns(DeprecationWarning, match=CLASS_BASED_CONFIG):

        class Checked(UserCreate):
            def Config(self) -> str:  # noqa: N802 - the name is what the test is about
                return "a method"

    assert Checked(key="user-1").Config() == "a method"


def test_a_plain_config_class_is_left_to_pydantic() -> None:
    with pytest.warns(DeprecationWarning, match=CLASS_BASED_CONFIG):

        class Frozen(UserCreate):
            class Config:
                frozen = True

    with pytest.raises(ValidationError, match="frozen"):
        Frozen(key="user-1").key = "user-2"  # type: ignore[misc]  # the assignment pydantic refuses


def test_a_pydantic_v1_config_on_a_mixin_is_left_to_pydantic() -> None:
    """A `Config` that is not in the class body is not read by pydantic 2, a mixin's included."""

    class Settings:
        class Config(V1BaseConfig):
            extra = V1Extra.ignore

    class Checked(Settings, UserCreate):
        pass

    assert Checked.model_config["extra"] == "allow"
    assert Checked(key="user-1", added=1).model_extra == {"added": 1}


def test_a_subclass_with_a_field_of_a_type_defined_later_is_accepted() -> None:
    class Checked(UserCreate):
        later: "Later | None" = None

    class Later(pydantic.BaseModel):
        size: int

    Checked.model_rebuild()

    assert Checked(key="user-1", later={"size": 3}).later == Later(size=3)


def test_a_generic_subclass_is_accepted() -> None:
    class Tagged(UserCreate, Generic[_T]):
        tag: _T

    assert Tagged[int](key="user-1", tag="3").tag == 3


def test_a_subclass_with_a_pydantic_v1_field_default_is_refused() -> None:
    with pytest.raises(TypeError) as caught:

        class Checked(UserCreate):
            nick: str = V1Field("n", alias="nickname")

    assert str(caught.value) == (
        "Checked cannot subclass a permit model, a pydantic 2 model, with pydantic.v1's"
        " validators, config or fields:\n"
        "- Checked.nick has a pydantic.v1 Field as its default, which pydantic 2 would take as"
        " the default value itself, without its constraints or alias. Use pydantic.Field.\n" + GUIDE
    )


def test_a_subclass_with_a_pydantic_field_default_is_accepted() -> None:
    class Checked(UserCreate):
        nick: str = Field("n", alias="nickname")

    assert Checked(key="user-1").nick == "n"
    assert Checked(key="user-1", nickname="m").nick == "m"


def test_a_subclass_with_a_pydantic_v1_field_in_its_annotation_is_refused() -> None:
    with pytest.raises(TypeError) as caught:

        class Checked(UserCreate):
            nick: Annotated[str, V1Field(alias="nickname")] = "n"

    assert str(caught.value) == (
        "Checked cannot subclass a permit model, a pydantic 2 model, with pydantic.v1's"
        " validators, config or fields:\n"
        "- Checked.nick has a pydantic.v1 Field in its annotation, which pydantic 2 ignores,"
        " constraints and alias included. Use pydantic.Field.\n" + GUIDE
    )


def test_a_pydantic_v1_field_in_a_member_of_an_annotation_is_refused() -> None:
    with pytest.raises(TypeError, match=r"InOptional\.nick has a pydantic\.v1 Field in its"):

        class InOptional(UserCreate):
            nick: Annotated[str, V1Field(max_length=3)] | None = None

    with pytest.raises(TypeError, match=r"InList\.nick has a pydantic\.v1 Field in its"):

        class InList(UserCreate):
            nick: int | list[Annotated[str, V1Field(max_length=3)]] = 0


def test_a_pydantic_field_in_an_annotation_is_accepted() -> None:
    class Checked(UserCreate):
        nick: Annotated[str, Field(alias="nickname")] = "n"
        tags: list[Annotated[str, Field(max_length=3)]] | None = None

    assert Checked(key="user-1", nickname="m").nick == "m"
    with pytest.raises(ValidationError, match="at most 3 characters"):
        Checked(key="user-1", tags=["long"])


def test_a_subclass_of_an_email_configuration_with_a_pydantic_v1_validator_is_refused() -> None:
    with pytest.raises(TypeError, match=r"Checked\.check_root is a pydantic\.v1 @validator"):

        class Checked(EmailConfigurationCreate):
            @v1_validator("root")
            def check_root(cls, value: object) -> object:
                return value
