from typing import TYPE_CHECKING, Any, Dict, List  # noqa: UP035 - public alias below

from pydantic import ConfigDict, Field

from permit.api.model_base import PermitBaseModel


class UserKey(PermitBaseModel):
    """A user identified by key only."""

    key: str


class AssignedRole(PermitBaseModel):
    """A role a user holds in a tenant."""

    role: str  # role key
    tenant: str  # tenant key


class UserInput(UserKey):
    """A user as sent to the PDP on an authorization query.

    Both the python field name (``first_name``) and the wire alias (``firstName``)
    populate the field. Serialization always uses the field name, which is the
    spelling the PDP reads.
    """

    model_config = ConfigDict(populate_by_name=True)

    first_name: str | None = Field(default=None, alias="firstName")
    last_name: str | None = Field(default=None, alias="lastName")
    email: str | None = None
    roles: list[AssignedRole] | None = None
    # Validated into a copy, so the query never holds the caller's object.
    attributes: dict[Any, Any] | None = None

    if TYPE_CHECKING:
        # Type checkers derive the constructor from the fields and know only the
        # alias spelling; populate_by_name is invisible to them.
        def __init__(
            self,
            *,
            key: str,
            first_name: str | None = None,
            firstName: str | None = None,  # noqa: N803 - the field's wire alias
            last_name: str | None = None,
            lastName: str | None = None,  # noqa: N803 - the field's wire alias
            email: str | None = None,
            roles: list[AssignedRole] | None = None,
            attributes: dict[Any, Any] | None = None,
        ) -> None: ...


class ResourceInput(PermitBaseModel):
    """A resource as sent to the PDP on an authorization query."""

    type: str  # namespace/type of resources/objects
    id: str | None = None  # id of individual object
    key: str | None = None  # key of individual object
    tenant: str | None = None  # tenant the resource belongs to
    # Parameterized dicts: see UserInput.attributes.
    attributes: dict[Any, Any] | None = None  # extra resources attributes
    context: dict[Any, Any] | None = None  # extra context


class AuthorizedUserAssignment(PermitBaseModel):
    """A role assignment that grants a user the queried permission."""

    user: str = Field(..., description="The user that is authorized")
    tenant: str = Field(..., description="The tenant that the user is authorized for")
    resource: str = Field(..., description="The resource that the user is authorized for")
    role: str = Field(..., description="The role that the user is assigned to")


# Public alias; runtime object kept identical (a `typing` generic, not a builtin one).
AuthorizedUsersDict = Dict[str, List[AuthorizedUserAssignment]]  # noqa: UP006


class TenantDetails(PermitBaseModel):
    """A tenant as the PDP lists it in a `get_user_tenants()` or `check_all_tenants()` answer."""

    key: str = Field(..., description="The tenant key")
    attributes: dict[str, Any] = Field(
        default_factory=dict, description="The tenant's attributes, empty when it has none"
    )


class AuthorizedUsersResult(PermitBaseModel):
    """The result of an `authorized_users()` query."""

    resource: str = Field(
        ...,
        description="The resource that the result is about."
        "Can be either 'resource:*' or 'resource:resource_instance'",
    )
    tenant: str = Field(..., description="The tenant that the result is about")
    users: AuthorizedUsersDict = Field(
        ...,
        description="A key value mapping of the users that are "
        "authorized for the resource."
        "The key is the user key and the value is a list of assignments "
        "allowing the user to perform"
        "the requested action",
    )
