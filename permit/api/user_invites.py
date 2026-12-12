from permit.api.base import BasePermitApi, SimpleHttpClient, pagination_params
from permit.api.context import ApiContextLevel, ApiKeyAccessLevel
from permit.api.model_base import validated_call
from permit.api.models import (
    ElementsUserInviteApprove,
    ElementsUserInviteCreate,
    ElementsUserInviteRead,
    ElementsUserInviteUpdate,
    PaginatedResultElementsUserInviteRead,
    UserRead,
)
from permit.utils.model_input import ModelInput
from permit.utils.path_segments import path_segment


class UserInvitesApi(BasePermitApi):
    """Manage user invites."""

    @property
    def __user_invites(self) -> SimpleHttpClient:
        return self._build_http_client(
            f"/v2/facts/{self.config.api_context.project}/{self.config.api_context.environment}/user_invites"
        )

    @validated_call
    async def list(
        self, page: int = 1, per_page: int = 100
    ) -> PaginatedResultElementsUserInviteRead:
        """Retrieves a list of user invites.

        Args:
            page: The page number to retrieve (default: 1).
            per_page: The number of invites per page (default: 100).

        Returns:
            A paginated list of user invites.

        Raises:
            PermitApiError: If the API returns an error HTTP status code.
            PermitContextError: If the configured ApiContext does not match the required endpoint
                context.
        """
        await self._ensure_access_level(ApiKeyAccessLevel.ENVIRONMENT_LEVEL_API_KEY)
        await self._ensure_context(ApiContextLevel.ENVIRONMENT)
        return await self.__user_invites.get(
            "",
            model=PaginatedResultElementsUserInviteRead,
            params=pagination_params(page, per_page),
        )

    @validated_call
    async def get(self, user_invite_id: str) -> ElementsUserInviteRead:
        """Retrieves a single user invite by ID.

        Args:
            user_invite_id: The ID of the user invite to retrieve.

        Returns:
            The user invite details.

        Raises:
            PermitApiError: If the API returns an error HTTP status code.
            PermitContextError: If the configured ApiContext does not match the required endpoint
                context.
            ValueError: If ``user_invite_id`` is empty, ``"."`` or ``".."``, or has a ``/``, ``?``,
                ``#``, ``%``, backslash or control character. Nothing is sent then.
        """
        user_invite = path_segment(user_invite_id, name="user_invite_id")
        await self._ensure_access_level(ApiKeyAccessLevel.ENVIRONMENT_LEVEL_API_KEY)
        await self._ensure_context(ApiContextLevel.ENVIRONMENT)
        return await self.__user_invites.get(f"/{user_invite}", model=ElementsUserInviteRead)

    @validated_call
    async def create(
        self, user_invite_data: ModelInput[ElementsUserInviteCreate]
    ) -> ElementsUserInviteRead:
        """Creates a new user invite.

        Args:
            user_invite_data: The user invite data to create.

        Returns:
            The created user invite.

        Raises:
            PermitApiError: If the API returns an error HTTP status code.
            PermitContextError: If the configured ApiContext does not match the required endpoint
                context.
        """
        await self._ensure_access_level(ApiKeyAccessLevel.ENVIRONMENT_LEVEL_API_KEY)
        await self._ensure_context(ApiContextLevel.ENVIRONMENT)
        return await self.__user_invites.post(
            "", model=ElementsUserInviteRead, json=user_invite_data
        )

    @validated_call
    async def update(
        self, user_invite_id: str, user_invite_data: ModelInput[ElementsUserInviteUpdate]
    ) -> ElementsUserInviteRead:
        """Updates a user invite.

        The API requires every field of the invite, so the update sets them all: pass the
        fields you keep as well as those you change. ``key``, ``first_name``, ``last_name``
        and ``resource_instance_id`` may be None, which clears them.

        Needs an environment-level API key, or a broader key with the SDK's API context
        set to the environment. The request goes to the Permit REST API, also with
        ``proxy_facts_via_pdp`` on.

        Args:
            user_invite_id: The ID of the user invite to update.
            user_invite_data: The invite's fields, every one of them.

        Returns:
            The updated user invite.

        Raises:
            PermitApiError: If the API returns an error HTTP status code, such as 404 when no
                such invite exists.
            PermitContextError: If the configured ApiContext does not match the required endpoint
                context.
            ValueError: If ``user_invite_id`` is empty, ``"."`` or ``".."``, or has a ``/``, ``?``,
                ``#``, ``%``, backslash or control character. Nothing is sent then.
        """
        user_invite = path_segment(user_invite_id, name="user_invite_id")
        await self._ensure_access_level(ApiKeyAccessLevel.ENVIRONMENT_LEVEL_API_KEY)
        await self._ensure_context(ApiContextLevel.ENVIRONMENT)
        return await self.__user_invites.patch(
            f"/{user_invite}", model=ElementsUserInviteRead, json=user_invite_data
        )

    @validated_call
    async def delete(self, user_invite_id: str) -> None:
        """Deletes a user invite.

        Args:
            user_invite_id: The ID of the user invite to delete.

        Returns:
            None

        Raises:
            PermitApiError: If the API returns an error HTTP status code.
            PermitContextError: If the configured ApiContext does not match the required endpoint
                context.
            ValueError: If ``user_invite_id`` is empty, ``"."`` or ``".."``, or has a ``/``, ``?``,
                ``#``, ``%``, backslash or control character. Nothing is sent then.
        """
        user_invite = path_segment(user_invite_id, name="user_invite_id")
        await self._ensure_access_level(ApiKeyAccessLevel.ENVIRONMENT_LEVEL_API_KEY)
        await self._ensure_context(ApiContextLevel.ENVIRONMENT)
        await self.__user_invites.delete(f"/{user_invite}")

    @validated_call
    async def approve(
        self, user_invite_id: str, approve_data: ModelInput[ElementsUserInviteApprove]
    ) -> UserRead:
        """Approves a user invite.

        Args:
            user_invite_id: The ID of the user invite to approve.
            approve_data: The approval data for the user invite.

        Returns:
            the approved user invite.

        Raises:
            PermitApiError: If the API returns an error HTTP status code.
            PermitContextError: If the configured ApiContext does not match the required endpoint
                context.
            ValueError: If ``user_invite_id`` is empty, ``"."`` or ``".."``, or has a ``/``, ``?``,
                ``#``, ``%``, backslash or control character. Nothing is sent then.
        """
        user_invite = path_segment(user_invite_id, name="user_invite_id")
        await self._ensure_access_level(ApiKeyAccessLevel.ENVIRONMENT_LEVEL_API_KEY)
        await self._ensure_context(ApiContextLevel.ENVIRONMENT)
        return await self.__user_invites.post(
            f"/{user_invite}/approve",
            model=UserRead,
            json=approve_data,
        )
