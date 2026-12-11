from typing import TYPE_CHECKING
from uuid import UUID

from permit.utils.pydantic_version import PYDANTIC_VERSION

if TYPE_CHECKING:
    # The v1 API is what runs under either pydantic major, so type-check against it.
    from pydantic.v1 import validate_arguments
elif PYDANTIC_VERSION < (2, 0):
    from pydantic import validate_arguments
else:
    from pydantic.v1 import validate_arguments

from permit.api.base import BasePermitApi, SimpleHttpClient
from permit.api.context import ApiContextLevel, ApiKeyAccessLevel
from permit.api.models import PDPDataRefreshRequest, PDPDataRefreshResponse
from permit.utils.path_segments import path_segment


class PdpsApi(BasePermitApi):
    """Act on the Policy Decision Points (PDPs) connected to an environment."""

    @property
    def __pdp_configs(self) -> SimpleHttpClient:
        return self._build_http_client(
            f"/v2/pdps/{self.config.api_context.project}/{self.config.api_context.environment}/configs"
        )

    @validate_arguments
    async def refresh(self, reason: str | None = None) -> PDPDataRefreshResponse:
        """Triggers a data refresh on every PDP in the environment.

        Each PDP connected to the environment fetches all of its authorization data from
        Permit again now, instead of at its next periodic update. Use it when the data a PDP
        decides on changed outside Permit, such as in an external data source, and the PDPs
        should not wait for their next update to see it.

        The call returns once Permit has triggered the refresh, not once the PDPs have
        finished it: they fetch the data in the background, so a check sent right after
        this returns may still be answered from the old data.

        Needs an environment-level API key, or a project- or organization-level key with the
        SDK's API context set to the environment. The key needs write or admin access: the
        API rejects a read-only key with 403.

        Args:
            reason: Why the refresh was triggered, at most 512 characters. The PDPs show it
                in their logs.

        Returns:
            The id of the data update that carries the refresh, and the ids of the PDP
                configurations it was sent to.

        Raises:
            pydantic.v1.ValidationError: If ``reason`` is longer than 512 characters. Nothing
                is sent.
            PermitNotFoundError: If the environment has no PDP configuration.
            PermitApiError: If the API returns any other error HTTP status code, such as 403
                for a read-only API key, or 422 when the environment has more PDP
                configurations than one refresh can reach.
            PermitContextError: If the configured ApiContext does not match the required endpoint
                context.
        """
        await self._ensure_access_level(ApiKeyAccessLevel.ENVIRONMENT_LEVEL_API_KEY)
        await self._ensure_context(ApiContextLevel.ENVIRONMENT)
        request = (
            PDPDataRefreshRequest() if reason is None else PDPDataRefreshRequest(reason=reason)
        )
        return await self.__pdp_configs.post("/refresh", model=PDPDataRefreshResponse, json=request)

    @validate_arguments
    async def refresh_pdp(
        self,
        pdp_id: str | UUID,
        reason: str | None = None,
        *,
        shard_id: int | None = None,
    ) -> PDPDataRefreshResponse:
        """Triggers a data refresh on the PDPs of one of the environment's PDP configurations.

        The PDPs of the PDP configuration ``pdp_id`` fetch all of their authorization data
        from Permit again now, instead of at their next periodic update. ``refresh()``
        does the same for every PDP configuration of the environment.

        The call returns once Permit has triggered the refresh, not once the PDPs have
        finished it: they fetch the data in the background, so a check sent right after
        this returns may still be answered from the old data.

        Needs an environment-level API key, or a project- or organization-level key with the
        SDK's API context set to the environment. The key needs write or admin access: the
        API rejects a read-only key with 403.

        Args:
            pdp_id: The id of the PDP configuration, one of the ``pdp_ids`` that
                ``refresh()`` returns, or the ``id`` of one of the ``pdp_configs`` that
                ``permit.api.environments.get_stats()`` returns.
            reason: Why the refresh was triggered, at most 512 characters. The PDPs show it
                in their logs. Not sent when None.
            shard_id: For a sharded PDP, the one shard to refresh, from 0. Not sent when
                None: every shard is refreshed then.

        Returns:
            The id of the data update that carries the refresh, and the id of the PDP
                configuration it was sent to.

        Raises:
            pydantic.v1.ValidationError: If ``reason`` is longer than 512 characters or
                ``shard_id`` is negative. Nothing is sent.
            PermitApiError: If the API returns an error HTTP status code, such as 403 for a
                read-only API key, or 404 when the environment has no PDP configuration
                with this id.
            PermitContextError: If the configured ApiContext does not match the required endpoint
                context.
            ValueError: If ``pdp_id`` is empty, ``"."`` or ``".."``, or has a ``/``, ``?``, ``#``,
                ``%``, backslash or control character. Nothing is sent then.
        """
        pdp = path_segment(pdp_id, name="pdp_id")
        await self._ensure_access_level(ApiKeyAccessLevel.ENVIRONMENT_LEVEL_API_KEY)
        await self._ensure_context(ApiContextLevel.ENVIRONMENT)
        fields: dict[str, str | int] = {}
        if reason is not None:
            fields["reason"] = reason
        if shard_id is not None:
            fields["shard_id"] = shard_id
        return await self.__pdp_configs.post(
            f"/{pdp}/refresh",
            model=PDPDataRefreshResponse,
            json=PDPDataRefreshRequest(**fields),
        )
