import math
from typing import TYPE_CHECKING

from permit.utils.pydantic_version import PYDANTIC_VERSION

if TYPE_CHECKING:
    # The v1 API is what runs under either pydantic major, so type-check against it.
    from pydantic.v1 import validate_arguments
elif PYDANTIC_VERSION < (2, 0):
    from pydantic import validate_arguments
else:
    from pydantic.v1 import validate_arguments

from permit.api.base import BasePermitApi, pagination_params
from permit.api.context import ApiContextLevel, ApiKeyAccessLevel
from permit.api.models import (
    APIKeyRead,
    EnvironmentCopy,
    EnvironmentCreate,
    EnvironmentRead,
    EnvironmentStats,
    EnvironmentUpdate,
    TaskResultEnvironmentRead,
)
from permit.config import PermitConfig
from permit.utils.model_input import ModelInput
from permit.utils.path_segments import path_segment


def _wait_params(wait: float | None) -> dict[str, float]:
    """The query parameters of a copy task request that waits ``wait`` seconds.

    Raises:
        ValueError: If ``wait`` is negative, infinite or NaN, which pydantic takes as a float
            but no wait is.
    """
    if wait is None:
        return {}
    if not math.isfinite(wait) or wait < 0:
        msg = (
            f"wait must be a finite number of seconds, 0 or more, got {wait!r}. Pass None to "
            "get the answer at once without sending wait."
        )
        raise ValueError(msg)
    return {"wait": wait}


class EnvironmentsApi(BasePermitApi):
    """Manage the environments of a project."""

    def __init__(self, config: PermitConfig) -> None:
        super().__init__(config)
        self.__environments = self._build_http_client("")

    @validate_arguments
    async def list(
        self, project_key: str, page: int = 1, per_page: int = 100
    ) -> list[EnvironmentRead]:
        """Retrieves a list of environments.

        Args:
            project_key: The key of the project whose environments to list.
            page: The page number to fetch (default: 1).
            per_page: How many items to fetch per page (default: 100).

        Returns:
            an array of EnvironmentRead objects representing the listed environments.

        Raises:
            PermitApiError: If the API returns an error HTTP status code.
            PermitContextError: If the configured ApiContext does not match the required endpoint
                context.
            ValueError: If ``project_key`` is empty, ``"."`` or ``".."``, or has a ``/``, ``?``,
                ``#``, ``%``, backslash or control character. Nothing is sent then.
        """
        project = path_segment(project_key, name="project_key")
        await self._ensure_access_level(ApiKeyAccessLevel.ENVIRONMENT_LEVEL_API_KEY)
        await self._ensure_context(ApiContextLevel.ORGANIZATION)
        return await self.__environments.get(
            f"/v2/projects/{project}/envs",
            model=list[EnvironmentRead],
            params=pagination_params(page, per_page),
        )

    async def _get(self, project: str, environment: str) -> EnvironmentRead:
        return await self.__environments.get(
            f"/v2/projects/{project}/envs/{environment}", model=EnvironmentRead
        )

    @validate_arguments
    async def get(self, project_key: str, environment_key: str) -> EnvironmentRead:
        """Gets an environment by project key and environment key.

        Args:
            project_key: The project key.
            environment_key: The environment key.

        Returns:
            an EnvironmentRead object representing the retrieved environment.

        Raises:
            PermitApiError: If the API returns an error HTTP status code.
            PermitContextError: If the configured ApiContext does not match the required endpoint
                context.
            ValueError: If ``project_key`` or ``environment_key`` is empty, ``"."`` or ``".."``, or
                has a ``/``, ``?``, ``#``, ``%``, backslash or control character. Nothing is sent
                then.
        """
        project = path_segment(project_key, name="project_key")
        environment = path_segment(environment_key, name="environment_key")
        await self._ensure_access_level(ApiKeyAccessLevel.ENVIRONMENT_LEVEL_API_KEY)
        await self._ensure_context(ApiContextLevel.ORGANIZATION)
        return await self._get(project, environment)

    @validate_arguments
    async def get_by_key(self, project_key: str, environment_key: str) -> EnvironmentRead:
        """Gets an environment by project key and environment key.

        Alias for the get method.

        Args:
            project_key: The project key.
            environment_key: The environment key.

        Returns:
            an EnvironmentRead object representing the retrieved environment.

        Raises:
            PermitApiError: If the API returns an error HTTP status code.
            PermitContextError: If the configured ApiContext does not match the required endpoint
                context.
            ValueError: If ``project_key`` or ``environment_key`` is empty, ``"."`` or ``".."``, or
                has a ``/``, ``?``, ``#``, ``%``, backslash or control character. Nothing is sent
                then.
        """
        project = path_segment(project_key, name="project_key")
        environment = path_segment(environment_key, name="environment_key")
        await self._ensure_access_level(ApiKeyAccessLevel.ENVIRONMENT_LEVEL_API_KEY)
        await self._ensure_context(ApiContextLevel.ORGANIZATION)
        return await self._get(project, environment)

    @validate_arguments
    async def get_by_id(self, project_id: str, environment_id: str) -> EnvironmentRead:
        """Gets an environment by project ID and environment ID.

        Alias for the get method.

        Args:
            project_id: The project ID.
            environment_id: The environment ID.

        Returns:
            an EnvironmentRead object representing the retrieved environment.

        Raises:
            PermitApiError: If the API returns an error HTTP status code.
            PermitContextError: If the configured ApiContext does not match the required endpoint
                context.
            ValueError: If ``project_id`` or ``environment_id`` is empty, ``"."`` or ``".."``, or
                has a ``/``, ``?``, ``#``, ``%``, backslash or control character. Nothing is sent
                then.
        """
        project = path_segment(project_id, name="project_id")
        environment = path_segment(environment_id, name="environment_id")
        await self._ensure_access_level(ApiKeyAccessLevel.ENVIRONMENT_LEVEL_API_KEY)
        await self._ensure_context(ApiContextLevel.ORGANIZATION)
        return await self._get(project, environment)

    @validate_arguments
    async def get_stats(self, project_key: str, environment_key: str) -> EnvironmentStats:
        """Retrieves statistics and metadata for an environment.

        Args:
            project_key: The project key.
            environment_key: The environment key.

        Returns:
            an EnvironmentStats object representing the statistics data.

        Raises:
            PermitApiError: If the API returns an error HTTP status code.
            PermitContextError: If the configured ApiContext does not match the required endpoint
                context.
            ValueError: If ``project_key`` or ``environment_key`` is empty, ``"."`` or ``".."``, or
                has a ``/``, ``?``, ``#``, ``%``, backslash or control character. Nothing is sent
                then.
        """
        project = path_segment(project_key, name="project_key")
        environment = path_segment(environment_key, name="environment_key")
        await self._ensure_access_level(ApiKeyAccessLevel.ENVIRONMENT_LEVEL_API_KEY)
        await self._ensure_context(ApiContextLevel.ORGANIZATION)
        return await self.__environments.get(
            f"/v2/projects/{project}/envs/{environment}/stats",
            model=EnvironmentStats,
        )

    @validate_arguments
    async def get_api_key(self, project_key: str, environment_key: str) -> APIKeyRead:
        """Retrieves the API key that grants access for an environment.

        Args:
            project_key: The project key.
            environment_key: The environment key.

        Returns:
            an APIKeyRead object containing the API key and its metadata.

        Raises:
            PermitApiError: If the API returns an error HTTP status code.
            PermitContextError: If the configured ApiContext does not match the required endpoint
                context.
            ValueError: If ``project_key`` or ``environment_key`` is empty, ``"."`` or ``".."``, or
                has a ``/``, ``?``, ``#``, ``%``, backslash or control character. Nothing is sent
                then.
        """
        project = path_segment(project_key, name="project_key")
        environment = path_segment(environment_key, name="environment_key")
        await self._ensure_access_level(ApiKeyAccessLevel.ENVIRONMENT_LEVEL_API_KEY)
        await self._ensure_context(ApiContextLevel.ORGANIZATION)
        return await self.__environments.get(
            f"/v2/api-key/{project}/{environment}",
            model=APIKeyRead,
        )

    @validate_arguments
    async def create(
        self, project_key: str, environment_data: ModelInput[EnvironmentCreate]
    ) -> EnvironmentRead:
        """Creates a new environment.

        Args:
            project_key: The project key.
            environment_data: The data for creating the environment.

        Returns:
            an EnvironmentRead object representing the created environment.

        Raises:
            PermitApiError: If the API returns an error HTTP status code.
            PermitContextError: If the configured ApiContext does not match the required endpoint
                context.
            ValueError: If ``project_key`` is empty, ``"."`` or ``".."``, or has a ``/``, ``?``,
                ``#``, ``%``, backslash or control character. Nothing is sent then.
        """
        project = path_segment(project_key, name="project_key")
        await self._ensure_access_level(ApiKeyAccessLevel.PROJECT_LEVEL_API_KEY)
        await self._ensure_context(ApiContextLevel.ORGANIZATION)
        return await self.__environments.post(
            f"/v2/projects/{project}/envs",
            model=EnvironmentRead,
            json=environment_data,
        )

    @validate_arguments
    async def update(
        self,
        project_key: str,
        environment_key: str,
        environment_data: ModelInput[EnvironmentUpdate],
    ) -> EnvironmentRead:
        """Updates an existing environment.

        Args:
            project_key: The project key.
            environment_key: The environment key.
            environment_data: The data for updating the environment.

        Returns:
            an EnvironmentRead object representing the updated environment.

        Raises:
            PermitApiError: If the API returns an error HTTP status code.
            PermitContextError: If the configured ApiContext does not match the required endpoint
                context.
            ValueError: If ``project_key`` or ``environment_key`` is empty, ``"."`` or ``".."``, or
                has a ``/``, ``?``, ``#``, ``%``, backslash or control character. Nothing is sent
                then.
        """
        project = path_segment(project_key, name="project_key")
        environment = path_segment(environment_key, name="environment_key")
        await self._ensure_access_level(ApiKeyAccessLevel.ENVIRONMENT_LEVEL_API_KEY)
        await self._ensure_context(ApiContextLevel.ORGANIZATION)
        return await self.__environments.patch(
            f"/v2/projects/{project}/envs/{environment}",
            model=EnvironmentRead,
            json=environment_data,
        )

    @validate_arguments
    async def copy(
        self, project_key: str, environment_key: str, copy_params: ModelInput[EnvironmentCopy]
    ) -> EnvironmentRead:
        """Clones data from a source environment into another environment of the same project.

        Args:
            project_key: The project key.
            environment_key: The environment key.
            copy_params: The parameters for copying the environment.

        Returns:
            an EnvironmentRead object representing the copied environment.

        Raises:
            PermitApiError: If the API returns an error HTTP status code.
            PermitContextError: If the configured ApiContext does not match the required endpoint
                context.
            ValueError: If ``project_key`` or ``environment_key`` is empty, ``"."`` or ``".."``, or
                has a ``/``, ``?``, ``#``, ``%``, backslash or control character. Nothing is sent
                then.
        """
        project = path_segment(project_key, name="project_key")
        environment = path_segment(environment_key, name="environment_key")
        await self._ensure_access_level(ApiKeyAccessLevel.PROJECT_LEVEL_API_KEY)
        await self._ensure_context(ApiContextLevel.ORGANIZATION)
        return await self.__environments.post(
            f"/v2/projects/{project}/envs/{environment}/copy",
            model=EnvironmentRead,
            json=copy_params,
        )

    @validate_arguments
    async def copy_async(
        self,
        project_key: str,
        environment_key: str,
        copy_params: ModelInput[EnvironmentCopy],
        *,
        wait: float | None = None,
    ) -> TaskResultEnvironmentRead:
        """Starts copying an environment as a task, and returns the task.

        It copies what ``copy()`` copies, but runs the copy as a task on Permit's servers
        instead of holding the request open until the copy ends, which can take longer
        than an HTTP request lasts for a large environment. Poll the task with
        ``get_copy_result()``, through the same project and environment.

        Needs a project-level API key, or an organization-level one, as ``copy()`` does. The
        API also checks the key's permissions on the target: write access to the project
        to copy into a new environment, or to the target environment to copy into an
        existing one.

        Args:
            project_key: The key or id of the project.
            environment_key: The key or id of the environment to copy from.
            copy_params: What to copy, and where to: a new environment or an existing one
                (``target_env``), and what to do on a conflict.
            wait: How many seconds the API waits for the copy to finish before it answers.
                Not sent when None: the API then answers at once. The API waits at most 60
                seconds, however large the value. A request that takes longer than
                ``api_timeout``, when it is set, raises ``PermitConnectionError``.

        Returns:
            The copy task: its ``task_id`` and ``status``, which is ``processing`` while
                the copy waits for a worker or runs. Once the copy has ended within
                ``wait``, ``result`` holds the target environment on success and ``error``
                the API's error details on failure.

        Raises:
            PermitApiError: If the API returns an error HTTP status code, such as 403 when
                the key may not write to the target, or 503 when the target is protected by
                a policy guard whose decision point cannot be reached. Nothing is copied
                then.
            PermitContextError: If the API key is narrower than project level.
            ValueError: If ``wait`` is negative, infinite or NaN, or if ``project_key`` or
                ``environment_key`` is empty, ``"."`` or ``".."``, or has a ``/``, ``?``, ``#``,
                ``%``, backslash or control character. Nothing is sent then.
        """
        project = path_segment(project_key, name="project_key")
        environment = path_segment(environment_key, name="environment_key")
        params = _wait_params(wait)
        await self._ensure_access_level(ApiKeyAccessLevel.PROJECT_LEVEL_API_KEY)
        await self._ensure_context(ApiContextLevel.ORGANIZATION)
        return await self.__environments.post(
            f"/v2/projects/{project}/envs/{environment}/copy/async",
            model=TaskResultEnvironmentRead,
            json=copy_params,
            params=params,
        )

    @validate_arguments
    async def get_copy_result(
        self,
        project_key: str,
        environment_key: str,
        task_id: str,
        *,
        wait: float | None = None,
    ) -> TaskResultEnvironmentRead:
        """Retrieves the state of a copy task that ``copy_async()`` started.

        Ask through the project and environment the copy was started from. A copy that
        failed is returned with its error, not raised.

        Needs a project-level API key, or an organization-level one, as ``copy_async()``
        does. The API checks the key's permissions on the copy's target again on every
        call.

        Args:
            project_key: The key or id of the project.
            environment_key: The key or id of the environment the copy was started from.
            task_id: The ``task_id`` that ``copy_async()`` returned.
            wait: How many seconds the API waits for the copy to finish before it answers.
                Not sent when None: the API then answers at once. The API waits at most 60
                seconds, however large the value. A request that takes longer than
                ``api_timeout``, when it is set, raises ``PermitConnectionError``.

        Returns:
            The copy task: its ``status`` is ``processing`` while the copy waits for a
                worker or runs, then ``success``, with the target environment in
                ``result``, or ``failure``, with the API's error details in ``error``.

        Raises:
            PermitNotFoundError: If no copy task with this id was started from this
                environment, or its record has expired.
            PermitApiError: If the API returns any other error HTTP status code.
            PermitContextError: If the API key is narrower than project level.
            ValueError: If ``wait`` is negative, infinite or NaN, or if ``project_key``,
                ``environment_key`` or ``task_id`` is empty, ``"."`` or ``".."``, or has a ``/``,
                ``?``, ``#``, ``%``, backslash or control character. Nothing is sent then.
        """
        project = path_segment(project_key, name="project_key")
        environment = path_segment(environment_key, name="environment_key")
        task = path_segment(task_id, name="task_id")
        params = _wait_params(wait)
        await self._ensure_access_level(ApiKeyAccessLevel.PROJECT_LEVEL_API_KEY)
        await self._ensure_context(ApiContextLevel.ORGANIZATION)
        return await self.__environments.get(
            f"/v2/projects/{project}/envs/{environment}/copy/async/{task}/result",
            model=TaskResultEnvironmentRead,
            params=params,
        )

    @validate_arguments
    async def delete(self, project_key: str, environment_key: str) -> None:
        """Deletes an environment.

        Args:
            project_key: The project key.
            environment_key: The environment key.

        Raises:
            PermitApiError: If the API returns an error HTTP status code.
            PermitContextError: If the configured ApiContext does not match the required endpoint
                context.
            ValueError: If ``project_key`` or ``environment_key`` is empty, ``"."`` or ``".."``, or
                has a ``/``, ``?``, ``#``, ``%``, backslash or control character. Nothing is sent
                then.
        """
        project = path_segment(project_key, name="project_key")
        environment = path_segment(environment_key, name="environment_key")
        await self._ensure_access_level(ApiKeyAccessLevel.ENVIRONMENT_LEVEL_API_KEY)
        await self._ensure_context(ApiContextLevel.ORGANIZATION)
        return await self.__environments.delete(f"/v2/projects/{project}/envs/{environment}")
