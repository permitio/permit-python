import builtins
from typing import TYPE_CHECKING, Annotated, Any, Union, cast

# The errors of a TypeAdapter hold the values it refused, which _converted_by_pydantic_1
# reads. The error _refuse_a_dict_pydantic_1_converted raises reaches the caller through
# validated_call, which leaves them out.
from pydantic import (
    AfterValidator,
    Field,
    TypeAdapter,  # noqa: TID251
    ValidationError,
)
from pydantic_core import ErrorDetails

from permit.api.base import BasePermitApi, SimpleHttpClient, pagination_params
from permit.api.context import ApiContextLevel, ApiKeyAccessLevel
from permit.api.encoders import jsonable_encoder
from permit.api.model_base import validated_call
from permit.api.models import (
    PaginatedResultUserRead,
    RoleAssignmentCreate,
    RoleAssignmentRead,
    RoleAssignmentRemove,
    UserCreate,
    UserCreateBulkOperation,
    UserCreateBulkOperationResult,
    UserDeleteBulkOperation,
    UserDeleteBulkOperationResult,
    UserRead,
    UserReplaceBulkOperation,
    UserReplaceBulkOperationResult,
    UserUpdate,
)
from permit.utils.model_input import ModelInput, ModelListInput
from permit.utils.path_segments import path_segment

_USER_CREATE = TypeAdapter(UserCreate)


def _converted_by_pydantic_1(error: ErrorDetails) -> bool:
    """Whether pydantic 1 converted the value ``error`` refuses.

    It turned a bool into a string, and pairs, such as a list of them or a model of another
    class, into a dict or a model.
    """
    if error["type"] == "string_type":
        return isinstance(error["input"], bool)
    if error["type"] in {"dict_type", "model_type"}:
        try:
            dict(error["input"])
        except (TypeError, ValueError):
            return False
        return True
    return False


def _refuse_a_dict_pydantic_1_converted(
    user: UserCreate | dict[str, Any],
) -> UserCreate | dict[str, Any]:
    """Raise for a dict that is not a valid UserCreate only for values pydantic 1 converted.

    permit 3 sent such a dict as the UserCreate pydantic 1 made of it, so sending it as it
    is would send another body.

    Raises:
        pydantic.ValidationError: UserCreate's errors for the dict.
    """
    if not isinstance(user, dict):
        return user
    try:
        _USER_CREATE.validate_python(user)
    except ValidationError as error:
        if all(_converted_by_pydantic_1(line) for line in error.errors()):
            raise
    return user


# sync() sends a dict as the UserCreate it validates into, numbers in string fields
# included, as permit 3 did. `union_mode="left_to_right"` tries UserCreate first, as
# pydantic 1 did: pydantic 2's default union mode keeps a dict that would need such a
# conversion as the dict it was, so `{"key": 123}` would be refused for its int key.
# A dict that is not a valid UserCreate is sent as it is, as permit 3 did, but for one whose
# only invalid values are of the kinds pydantic 1 converted and pydantic 2 refuses: permit 3
# sent that one converted, so sync() raises (`_refuse_a_dict_pydantic_1_converted`).
# The annotation keeps the bare `dict` it always had: `Dict[str, Any]` would copy that dict
# and coerce its keys. Type checkers get `Dict[str, Any]`, since pyright's strict mode
# reports a bare `dict` parameter as partially unknown.
if TYPE_CHECKING:
    _UserSyncInput = UserCreate | dict[str, Any]
else:
    _UserSyncInput = Annotated[
        Union[UserCreate, dict],  # noqa: UP007 - the runtime annotation stays a typing.Union
        Field(union_mode="left_to_right"),
        AfterValidator(_refuse_a_dict_pydantic_1_converted),
    ]


class UsersApi(BasePermitApi):
    """Manage users and their role assignments."""

    @property
    def __users(self) -> SimpleHttpClient:
        if self.config.proxy_facts_via_pdp:
            return self._build_http_client("/facts/users", use_pdp=True)
        return self._build_http_client(
            f"/v2/facts/{self.config.api_context.project}/{self.config.api_context.environment}/users"
        )

    @property
    def __role_assignments(self) -> SimpleHttpClient:
        if self.config.proxy_facts_via_pdp:
            return self._build_http_client("/facts/role_assignments", use_pdp=True)
        return self._build_http_client(
            f"/v2/facts/{self.config.api_context.project}/{self.config.api_context.environment}/role_assignments"
        )

    @property
    def __bulk_operations(self) -> SimpleHttpClient:
        if self.config.proxy_facts_via_pdp:
            return self._build_http_client("/facts/bulk/users", use_pdp=True)
        return self._build_http_client(
            f"/v2/facts/{self.config.api_context.project}/{self.config.api_context.environment}/bulk/users"
        )

    @validated_call
    async def list(self, page: int = 1, per_page: int = 100) -> PaginatedResultUserRead:
        """Retrieves a list of users.

        Container PDP only with ``proxy_facts_via_pdp`` on: the request then goes to the
        PDP's ``/facts`` routes, which the cloud PDP does not serve. It answers 404, which
        this method raises as a ``PermitApiError`` that says so.

        Args:
            page: The page number to fetch (default: 1).
            per_page: How many items to fetch per page (default: 100).

        Returns:
            a paginated list of users.

        Raises:
            PermitApiError: If the API returns an error HTTP status code.
            PermitContextError: If the configured ApiContext does not match the required endpoint
                context.
        """
        await self._ensure_access_level(ApiKeyAccessLevel.ENVIRONMENT_LEVEL_API_KEY)
        await self._ensure_context(ApiContextLevel.ENVIRONMENT)
        return await self.__users.get(
            "",
            model=PaginatedResultUserRead,
            params=pagination_params(page, per_page),
        )

    async def _get(self, user: str) -> UserRead:
        return await self.__users.get(f"/{user}", model=UserRead)

    @validated_call
    async def get(self, user_key: str) -> UserRead:
        """Retrieves a user by its key.

        Container PDP only with ``proxy_facts_via_pdp`` on: the request then goes to the
        PDP's ``/facts`` routes, which the cloud PDP does not serve. It answers 404, which
        this method raises as a ``PermitApiError`` that says so.

        Args:
            user_key: The key of the user.

        Returns:
            the user object.

        Raises:
            PermitApiError: If the API returns an error HTTP status code.
            PermitContextError: If the configured ApiContext does not match the required endpoint
                context.
            ValueError: If ``user_key`` is empty, ``"."`` or ``".."``, or has a ``/``, ``?``, ``#``,
                ``%``, backslash or control character. Nothing is sent then.
        """
        user = path_segment(user_key, name="user_key")
        await self._ensure_access_level(ApiKeyAccessLevel.ENVIRONMENT_LEVEL_API_KEY)
        await self._ensure_context(ApiContextLevel.ENVIRONMENT)
        return await self._get(user)

    @validated_call
    async def get_by_key(self, user_key: str) -> UserRead:
        """Retrieves a user by its key.

        Alias for the get method.

        Container PDP only with ``proxy_facts_via_pdp`` on: the request then goes to the
        PDP's ``/facts`` routes, which the cloud PDP does not serve. It answers 404, which
        this method raises as a ``PermitApiError`` that says so.

        Args:
            user_key: The key of the user.

        Returns:
            the user object.

        Raises:
            PermitApiError: If the API returns an error HTTP status code.
            PermitContextError: If the configured ApiContext does not match the required endpoint
                context.
            ValueError: If ``user_key`` is empty, ``"."`` or ``".."``, or has a ``/``, ``?``, ``#``,
                ``%``, backslash or control character. Nothing is sent then.
        """
        user = path_segment(user_key, name="user_key")
        await self._ensure_access_level(ApiKeyAccessLevel.ENVIRONMENT_LEVEL_API_KEY)
        await self._ensure_context(ApiContextLevel.ENVIRONMENT)
        return await self._get(user)

    @validated_call
    async def get_by_id(self, user_id: str) -> UserRead:
        """Retrieves a user by its ID.

        Alias for the get method.

        Container PDP only with ``proxy_facts_via_pdp`` on: the request then goes to the
        PDP's ``/facts`` routes, which the cloud PDP does not serve. It answers 404, which
        this method raises as a ``PermitApiError`` that says so.

        Args:
            user_id: The ID of the user.

        Returns:
            the user object.

        Raises:
            PermitApiError: If the API returns an error HTTP status code.
            PermitContextError: If the configured ApiContext does not match the required endpoint
                context.
            ValueError: If ``user_id`` is empty, ``"."`` or ``".."``, or has a ``/``, ``?``, ``#``,
                ``%``, backslash or control character. Nothing is sent then.
        """
        user = path_segment(user_id, name="user_id")
        await self._ensure_access_level(ApiKeyAccessLevel.ENVIRONMENT_LEVEL_API_KEY)
        await self._ensure_context(ApiContextLevel.ENVIRONMENT)
        return await self._get(user)

    @validated_call
    async def create(self, user_data: ModelInput[UserCreate]) -> UserRead:
        """Creates a new user.

        Container PDP only with ``proxy_facts_via_pdp`` on: the request then goes to the
        PDP's ``/facts`` routes, which the cloud PDP does not serve. It answers 404, which
        this method raises as a ``PermitApiError`` that says so.

        Args:
            user_data: The data for the new user.

        Returns:
            the created user.

        Raises:
            PermitApiError: If the API returns an error HTTP status code.
            PermitContextError: If the configured ApiContext does not match the required endpoint
                context.
        """
        await self._ensure_access_level(ApiKeyAccessLevel.ENVIRONMENT_LEVEL_API_KEY)
        await self._ensure_context(ApiContextLevel.ENVIRONMENT)
        return await self.__users.post("", model=UserRead, json=user_data)

    @validated_call
    async def update(self, user_key: str, user_data: ModelInput[UserUpdate]) -> UserRead:
        """Updates a user.

        Container PDP only with ``proxy_facts_via_pdp`` on: the request then goes to the
        PDP's ``/facts`` routes, which the cloud PDP does not serve. It answers 404, which
        this method raises as a ``PermitApiError`` that says so.

        Args:
            user_key: The key of the user.
            user_data: The updated data for the user.

        Returns:
            the updated user.

        Raises:
            PermitApiError: If the API returns an error HTTP status code.
            PermitContextError: If the configured ApiContext does not match the required endpoint
                context.
            ValueError: If ``user_key`` is empty, ``"."`` or ``".."``, or has a ``/``, ``?``, ``#``,
                ``%``, backslash or control character. Nothing is sent then.
        """
        user = path_segment(user_key, name="user_key")
        await self._ensure_access_level(ApiKeyAccessLevel.ENVIRONMENT_LEVEL_API_KEY)
        await self._ensure_context(ApiContextLevel.ENVIRONMENT)
        return await self.__users.patch(f"/{user}", model=UserRead, json=user_data)

    @validated_call
    async def sync(self, user: _UserSyncInput) -> UserRead:
        """Synchronizes user data by creating or updating a user.

        Container PDP only with ``proxy_facts_via_pdp`` on: the request then goes to the
        PDP's ``/facts`` routes, which the cloud PDP does not serve. It answers 404, which
        this method raises as a ``PermitApiError`` that says so.

        Args:
            user: The data of the user to be synchronized: a UserCreate, or a dict. A dict that
                is a valid UserCreate is sent as that UserCreate. Another dict is sent as it
                is, but for the ones ``pydantic.ValidationError`` names below.

        Returns:
            the result of the user creation or update operation.

        Raises:
            pydantic.ValidationError: If ``user`` is neither a UserCreate nor a dict, or is a
                dict whose only invalid values are bools where strings go, or pairs where a
                dict or a model goes, which permit 3 converted. Nothing is sent then.
            KeyError: If ``user`` is a dict without a ``key``, or with a ``key`` of None.
                Nothing is sent then.
            PermitApiError: If the API returns an error HTTP status code.
            PermitContextError: If the configured ApiContext does not match the required endpoint
                context.
            ValueError: If the user's ``key`` is empty, ``"."`` or ``".."``, has a ``/``, ``?``,
                ``#``, ``%``, backslash or control character, or, in a dict, is not a string.
                Nothing is sent then.
        """
        if isinstance(user, dict):
            user_key = user.get("key")
            if user_key is None:
                msg = "required 'key' in input dictionary"
                raise KeyError(msg)
            key = path_segment(user_key, name="user['key']")
        else:
            key = path_segment(user.key, name="user.key")
        await self._ensure_access_level(ApiKeyAccessLevel.ENVIRONMENT_LEVEL_API_KEY)
        await self._ensure_context(ApiContextLevel.ENVIRONMENT)
        return await self.__users.put(f"/{key}", model=UserRead, json=user)

    @validated_call
    async def delete(self, user_key: str) -> None:
        """Deletes a user.

        Container PDP only with ``proxy_facts_via_pdp`` on: the request then goes to the
        PDP's ``/facts`` routes, which the cloud PDP does not serve. It answers 404, which
        this method raises as a ``PermitApiError`` that says so.

        Args:
            user_key: The key of the user to delete.

        Raises:
            PermitApiError: If the API returns an error HTTP status code.
            PermitContextError: If the configured ApiContext does not match the required endpoint
                context.
            ValueError: If ``user_key`` is empty, ``"."`` or ``".."``, or has a ``/``, ``?``, ``#``,
                ``%``, backslash or control character. Nothing is sent then.
        """
        user = path_segment(user_key, name="user_key")
        await self._ensure_access_level(ApiKeyAccessLevel.ENVIRONMENT_LEVEL_API_KEY)
        await self._ensure_context(ApiContextLevel.ENVIRONMENT)
        return await self.__users.delete(f"/{user}")

    @validated_call
    async def bulk_create(self, users: ModelListInput[UserCreate]) -> UserCreateBulkOperationResult:
        """Creates users in bulk.

        Container PDP only with ``proxy_facts_via_pdp`` on: the request then goes to the
        PDP's ``/facts`` routes, which the cloud PDP does not serve. It answers 404, which
        this method raises as a ``PermitApiError`` that says so.

        Args:
            users: The users to create

        Returns:
            the bulk creation report.

        Raises:
            PermitApiError: If the API returns an error HTTP status code.
            PermitContextError: If the configured ApiContext does not match the required endpoint
                context.
        """
        await self._ensure_access_level(ApiKeyAccessLevel.ENVIRONMENT_LEVEL_API_KEY)
        await self._ensure_context(ApiContextLevel.ENVIRONMENT)
        # validate_call has already turned the argument into a list of models.
        users = cast("list[UserCreate]", users)
        return await self.__bulk_operations.post(
            "",
            model=UserCreateBulkOperationResult,
            json=UserCreateBulkOperation(operations=users),
        )

    @validated_call
    async def bulk_replace(
        self, users: ModelListInput[UserCreate]
    ) -> UserReplaceBulkOperationResult:
        """Replaces users in bulk.

        If the user exists - replaces it.
        Otherwise, creates previously non-existing users.

        Container PDP only with ``proxy_facts_via_pdp`` on: the request then goes to the
        PDP's ``/facts`` routes, which the cloud PDP does not serve. It answers 404, which
        this method raises as a ``PermitApiError`` that says so.

        Args:
            users: The users to replace.

        Returns:
            the bulk replace report.

        Raises:
            PermitApiError: If the API returns an error HTTP status code.
            PermitContextError: If the configured ApiContext does not match the required endpoint
                context.
        """
        await self._ensure_access_level(ApiKeyAccessLevel.ENVIRONMENT_LEVEL_API_KEY)
        await self._ensure_context(ApiContextLevel.ENVIRONMENT)
        # validate_call has already turned the argument into a list of models.
        users = cast("list[UserCreate]", users)
        return await self.__bulk_operations.put(
            "",
            model=UserReplaceBulkOperationResult,
            json=UserReplaceBulkOperation(operations=users),
        )

    @validated_call
    async def bulk_delete(self, users: builtins.list[str]) -> UserDeleteBulkOperationResult:
        """Deletes users in bulk.

        Container PDP only with ``proxy_facts_via_pdp`` on: the request then goes to the
        PDP's ``/facts`` routes, which the cloud PDP does not serve. It answers 404, which
        this method raises as a ``PermitApiError`` that says so.

        Args:
            users: The users identities to delete. Each identity can be either the user key or the
                user id.

        Returns:
            the bulk delete report.

        Raises:
            PermitApiError: If the API returns an error HTTP status code.
            PermitContextError: If the configured ApiContext does not match the required endpoint
                context.
        """
        await self._ensure_access_level(ApiKeyAccessLevel.ENVIRONMENT_LEVEL_API_KEY)
        await self._ensure_context(ApiContextLevel.ENVIRONMENT)
        return await self.__bulk_operations.delete(
            "",
            model=UserDeleteBulkOperationResult,
            json=UserDeleteBulkOperation(idents=users),
        )

    @validated_call
    async def assign_role(self, assignment: ModelInput[RoleAssignmentCreate]) -> RoleAssignmentRead:
        """Assigns a role to a user in the scope of a given tenant.

        Container PDP only with ``proxy_facts_via_pdp`` on: the request then goes to the
        PDP's ``/facts`` routes, which the cloud PDP does not serve. It answers 404, which
        this method raises as a ``PermitApiError`` that says so.

        Args:
            assignment: The role assignment details.

        Returns:
            the assigned role.

        Raises:
            PermitApiError: If the API returns an error HTTP status code.
            PermitContextError: If the configured ApiContext does not match the required endpoint
                context.
            ValueError: If ``assignment.user`` is empty, ``"."`` or ``".."``, or has a ``/``, ``?``,
                ``#``, ``%``, backslash or control character. Nothing is sent then.
        """
        # validate_call has already turned a dict argument into the model.
        assignment = cast("RoleAssignmentCreate", assignment)
        user = path_segment(assignment.user, name="assignment.user")
        await self._ensure_access_level(ApiKeyAccessLevel.ENVIRONMENT_LEVEL_API_KEY)
        await self._ensure_context(ApiContextLevel.ENVIRONMENT)
        return await self.__users.post(
            f"/{user}/roles",
            model=RoleAssignmentRead,
            json=jsonable_encoder(assignment, exclude={"user"}, exclude_unset=True),
        )

    @validated_call
    async def unassign_role(self, unassignment: ModelInput[RoleAssignmentRemove]) -> None:
        """Unassigns a role from a user in the scope of a given tenant.

        Container PDP only with ``proxy_facts_via_pdp`` on: the request then goes to the
        PDP's ``/facts`` routes, which the cloud PDP does not serve. It answers 404, which
        this method raises as a ``PermitApiError`` that says so.

        Args:
            unassignment: The role unassignment details.

        Raises:
            PermitApiError: If the API returns an error HTTP status code.
            PermitContextError: If the configured ApiContext does not match the required endpoint
                context.
            ValueError: If ``unassignment.user`` is empty, ``"."`` or ``".."``, or has a ``/``,
                ``?``, ``#``, ``%``, backslash or control character. Nothing is sent then.
        """
        # validate_call has already turned a dict argument into the model.
        unassignment = cast("RoleAssignmentRemove", unassignment)
        user = path_segment(unassignment.user, name="unassignment.user")
        await self._ensure_access_level(ApiKeyAccessLevel.ENVIRONMENT_LEVEL_API_KEY)
        await self._ensure_context(ApiContextLevel.ENVIRONMENT)
        return await self.__users.delete(
            f"/{user}/roles",
            json=jsonable_encoder(unassignment, exclude={"user"}, exclude_unset=True),
        )

    @validated_call
    async def get_assigned_roles(
        self,
        user: str,
        tenant: str | None = None,
        page: int = 1,
        per_page: int = 100,
    ) -> builtins.list[RoleAssignmentRead]:
        """Retrieves the roles assigned to a user, in one tenant or across all of them.

        The roles come from the given tenant if the tenant filter is provided, or from
        all tenants if it is not.

        Container PDP only with ``proxy_facts_via_pdp`` on: the request then goes to the
        PDP's ``/facts`` routes, which the cloud PDP does not serve. It answers 404, which
        this method raises as a ``PermitApiError`` that says so.

        Args:
            user: The key of the user.
            tenant: The key of the tenant.
            page: The page number to fetch.
            per_page: How many items to fetch per page.

        Returns:
            an array of role assignments for the user.

        Raises:
            PermitApiError: If the API returns an error HTTP status code.
            PermitContextError: If the configured ApiContext does not match the required endpoint
                context.
        """
        await self._ensure_access_level(ApiKeyAccessLevel.ENVIRONMENT_LEVEL_API_KEY)
        await self._ensure_context(ApiContextLevel.ENVIRONMENT)
        params = pagination_params(page, per_page)
        params.update({"user": user})
        if tenant is not None:
            params.update({"tenant": tenant})
        return await self.__role_assignments.get(
            "",
            model=list[RoleAssignmentRead],
            params=params,
        )
