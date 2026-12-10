"""permit.api.environments.copy_async() and get_copy_result() against the Permit API (PER-16737).

``copy_async()`` starts copying an environment as a task and returns the task;
``get_copy_result()`` reports on it, through the environment the copy was started from.
Both need a project-level API key, as ``copy()`` does, so the test reads the key from
``PROJECT_PDP_API_KEY``, as ``tests/endpoints/test_envs.py`` does, and skips, with the
reason, when that key is not a project-level key. CI runs this module in a step of its own
in one ``pytest`` lane, with the CI project's key (PER-20664), and fails that step when the
test skips.

The test makes its own source environment and copies it into a new one, in the project the
key belongs to. Each key is unique to the run, and each delete is registered before the
create it undoes, so a test that fails part way still removes what it made. Teardown waits
for the copy to end before it deletes the target, so a copy still running when the test
gave up cannot make the target after its delete. CI sets ``COPY_ENV_PREFIX``, unique to the
run, and the keys are ``<prefix>-source`` and ``<prefix>-target``: a cancelled or timed-out
run kills pytest before its teardown, and a later step of the job deletes both by key.
"""

import functools
import os
import time
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack
from http import HTTPStatus
from typing import Final

import pytest

from permit import Permit, PermitConfig
from permit.api.context import ApiKeyAccessLevel
from permit.api.environments import EnvironmentsApi
from permit.api.models import EnvironmentRead, TaskResultEnvironmentRead, TaskStatus
from permit.config import LoggerConfig
from permit.exceptions import PermitApiError
from permit.sync import Permit as SyncPermit
from tests.utils import delete_quietly, unique_key

pytestmark = pytest.mark.e2e

# How long the API holds each request open waiting for the copy to end, and how long the
# test waits for it in all. A copy of an empty environment ends in seconds.
WAIT: Final[float] = 30.0
COPY_TIMEOUT: Final[float] = 300.0


@pytest.fixture
async def project_config() -> PermitConfig:
    """A configuration with the project-level key of ``PROJECT_PDP_API_KEY``, or a skip."""
    token = os.getenv("PROJECT_PDP_API_KEY", "")
    if not token:
        pytest.fail(
            "PROJECT_PDP_API_KEY is not configured, test cannot run! "
            'This module is marked e2e: deselect it with -m "not e2e".'
        )
    config = PermitConfig(
        token=token,
        pdp=os.getenv("PDP_URL", "http://localhost:7766"),
        api_url=os.getenv("PDP_CONTROL_PLANE", "https://api.permit.io"),
        log=LoggerConfig(level="debug", enable=True),
    )
    async with Permit(config) as permit:
        # Resolves the key's scope; every key may call an environment-level method.
        await permit.api._ensure_access_level(ApiKeyAccessLevel.ENVIRONMENT_LEVEL_API_KEY)
    level = config.api_context.permitted_access_level
    if level != ApiKeyAccessLevel.PROJECT_LEVEL_API_KEY:
        pytest.skip(
            f"copy_async() needs a project-level API key, and PROJECT_PDP_API_KEY is {level}. "
            "Set PROJECT_PDP_API_KEY to a project-level key to run this test."
        )
    return config


@pytest.fixture
async def teardown() -> AsyncIterator[AsyncExitStack]:
    """The deletes a test registers, run once the test ends."""
    async with AsyncExitStack() as stack:
        yield stack


def environment_keys() -> tuple[str, str]:
    """The source and target keys: from ``COPY_ENV_PREFIX`` when CI sets it, else unique."""
    prefix = os.getenv("COPY_ENV_PREFIX", "")
    if prefix:
        return f"{prefix}-source", f"{prefix}-target"
    return unique_key("copy-source"), unique_key("copy-target")


async def poll_until_the_copy_ends(
    environments: EnvironmentsApi, project: str, source: str, task: TaskResultEnvironmentRead
) -> TaskResultEnvironmentRead:
    """Poll the copy task until it is no longer processing, or ``COPY_TIMEOUT`` passes."""
    deadline = time.monotonic() + COPY_TIMEOUT
    while task.status is TaskStatus.processing and time.monotonic() < deadline:
        task = await environments.get_copy_result(project, source, task.task_id, wait=WAIT)
    return task


async def wait_for_the_copy_to_end(
    environments: EnvironmentsApi, project: str, source: str, task_id: str, target: str
) -> None:
    """At teardown, before the target's delete: a copy that ends later would make it again.

    A 404 means the API no longer holds the task, so the copy has ended.
    """
    try:
        task = await environments.get_copy_result(project, source, task_id, wait=WAIT)
    except PermitApiError as error:
        if error.status_code == HTTPStatus.NOT_FOUND:
            return
        raise
    task = await poll_until_the_copy_ends(environments, project, source, task)
    if task.status is TaskStatus.processing:
        pytest.fail(
            f"The copy into '{target}' was still running at teardown, so it may make '{target}' "
            "after its delete. Delete that environment by hand once the copy ends."
        )


async def test_copy_async_copies_an_environment_into_a_new_one(
    project_config: PermitConfig, teardown: AsyncExitStack
) -> None:
    permit = Permit(project_config)
    teardown.push_async_callback(permit.close)
    environments = permit.api.environments
    project = str(project_config.api_context.project)
    source, target = environment_keys()
    for key in (source, target):
        teardown.push_async_callback(
            delete_quietly,
            functools.partial(environments.delete, project, key),
            f"environment '{key}'",
        )
    await environments.create(project, {"key": source, "name": source})

    task = await environments.copy_async(
        project, source, {"target_env": {"new": {"key": target, "name": target}}}, wait=WAIT
    )

    assert type(task) is TaskResultEnvironmentRead
    task_id = task.task_id
    assert task_id
    # Runs before the deletes above, as the stack runs its callbacks last in, first out.
    teardown.push_async_callback(
        wait_for_the_copy_to_end, environments, project, source, task_id, target
    )
    task = await poll_until_the_copy_ends(environments, project, source, task)
    assert task.task_id == task_id
    assert task.status is TaskStatus.success, task.error
    assert type(task.result) is EnvironmentRead
    assert task.result.key == target
    assert task.error is None
    assert (await environments.get(project, target)).id == task.result.id

    # The task is polled through the environment it was started from, and no other. The API
    # answers this 404 with a plain {"detail": ...} body, so the SDK raises PermitApiError.
    with pytest.raises(PermitApiError) as not_found:
        await environments.get_copy_result(project, target, task_id)
    assert not_found.value.status_code == HTTPStatus.NOT_FOUND

    with SyncPermit(project_config) as sync_permit:
        polled = sync_permit.api.environments.get_copy_result(project, source, task_id)
    assert type(polled) is TaskResultEnvironmentRead
    assert polled.status is TaskStatus.success
