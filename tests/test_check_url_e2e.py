"""permit.check_url() against the Permit API and a container PDP (PER-16737).

``check_url()`` asks the PDP whether a user may send an HTTP request to a URL. The PDP
finds the URL mapping rule that matches the request's method and URL, and decides on the
resource and action the rule names, in the tenant the call gives, as ``check()`` decides.
Mapping rules belong to the environment's proxy configs. The SDK has no proxy config
methods (the API coverage allowlist excludes them), so the test creates its proxy config
with a plain HTTP request to the Permit API.

Only a container PDP serves the route, so the tests skip when the PDP in use is the hosted
cloud PDP (conftest.py's ``container_pdp`` fixture); ``tests/test_cloud_pdp_e2e.py`` checks
the cloud PDP's 404 for it.

The test makes its own resource type, role, tenant, users and proxy config in the
environment the API key belongs to. Every key is unique to the run, and every delete is
registered before the create it undoes, so a test that fails part way still removes what it
made. Teardown runs in reverse order of registration, and a 404 there counts as success.
"""

import functools
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack
from typing import Any, Final

import aiohttp
import pytest

from permit import Permit
from permit.api.resources import ResourcesApi
from permit.api.roles import RolesApi
from permit.api.tenants import TenantsApi
from permit.api.users import UsersApi
from permit.sync import Permit as SyncPermit
from tests.utils import delete_quietly, poll_for, unique_key

pytestmark = [pytest.mark.e2e, pytest.mark.usefixtures("container_pdp")]

# Writes reach the PDP asynchronously. The bound is reached only when an answer never
# converges; polling returns as soon as it does.
PROPAGATION_TIMEOUT: Final[float] = 120.0
POLL_INTERVAL: Final[float] = 1.0
NOT_FOUND: Final[int] = 404

settled = functools.partial(poll_for, timeout=PROPAGATION_TIMEOUT, interval=POLL_INTERVAL)


@pytest.fixture
async def teardown() -> AsyncIterator[AsyncExitStack]:
    """The deletes a test registers, run once the test ends."""
    async with AsyncExitStack() as stack:
        yield stack


def proxy_configs_url(permit: Permit) -> str:
    """The proxy configs route of the environment the client's API context names.

    The context is resolved by the first API call the client makes.
    """
    context = permit.config.api_context
    assert context.project is not None
    assert context.environment is not None
    return f"{permit.config.api_url}/v2/facts/{context.project}/{context.environment}/proxy_configs"


async def send(permit: Permit, method: str, url: str, body: object = None) -> int:
    """Send ``body`` to the Permit API with the client's API key, and return the status."""
    headers = {"Authorization": f"Bearer {permit.config.token}"}
    async with (
        aiohttp.ClientSession() as session,
        session.request(method, url, json=body, headers=headers) as response,
    ):
        await response.read()
        return response.status


async def delete_proxy_config(permit: Permit, url: str) -> None:
    status = await send(permit, "DELETE", url)
    assert status in {204, NOT_FOUND}, f"could not delete the proxy config {url}: {status}"


async def create_proxy_config(
    permit: Permit, teardown: AsyncExitStack, mapping_rules: list[dict[str, Any]]
) -> None:
    """Create a proxy config holding ``mapping_rules``, its delete registered first."""
    key = unique_key("url-proxy")
    url = proxy_configs_url(permit)
    teardown.push_async_callback(delete_proxy_config, permit, f"{url}/{key}")
    body = {
        "key": key,
        "name": key,
        # The PDP never sends a request through the proxy config, so the secret is unused.
        "secret": "permit-python-e2e-unused",
        "auth_mechanism": "Bearer",
        "mapping_rules": mapping_rules,
    }
    status = await send(permit, "POST", url, body)
    assert status == 200, f"could not create the proxy config: {status}"


async def create(
    teardown: AsyncExitStack,
    api: ResourcesApi | RolesApi | TenantsApi | UsersApi,
    key: str,
    data: dict[str, Any],
) -> None:
    """Create an object through ``api``, its delete registered first."""
    teardown.push_async_callback(delete_quietly, functools.partial(api.delete, key), key)
    await api.create({"key": key, **data})


async def test_check_url_decides_on_the_resource_and_action_of_the_matching_rule(
    permit: Permit, sync_permit: SyncPermit, teardown: AsyncExitStack
) -> None:
    resource = unique_key("url-document")
    role = unique_key("url-reader")
    tenant = unique_key("url-tenant")
    reader = unique_key("url-reader-user")
    outsider = unique_key("url-outsider")
    await create(
        teardown,
        permit.api.resources,
        resource,
        {"name": resource, "actions": {"read": {}, "delete": {}}},
    )
    await create(
        teardown, permit.api.roles, role, {"name": role, "permissions": [f"{resource}:read"]}
    )
    await create(teardown, permit.api.tenants, tenant, {"name": tenant})
    await create(teardown, permit.api.users, reader, {})
    await create(teardown, permit.api.users, outsider, {})
    await permit.api.users.assign_role({"user": reader, "role": role, "tenant": tenant})
    # A host of its own, so no other test's rule can match the test's URLs.
    base = f"https://{resource}.example.com"
    await create_proxy_config(
        permit,
        teardown,
        [
            {
                "url": f"{base}/documents/{{id}}",
                "http_method": "get",
                "resource": resource,
                "action": "read",
            },
            {
                "url": f"{base}/documents/{{id}}",
                "http_method": "delete",
                "resource": resource,
                "action": "delete",
            },
        ],
    )

    async def reader_may_get() -> bool:
        return await permit.check_url(reader, "GET", f"{base}/documents/42", tenant)

    assert await settled(reader_may_get, expected=True) is True
    # The rule names the read action, which the reader's role grants in this tenant only.
    assert await permit.check_url({"key": reader}, "get", f"{base}/documents/7", tenant) is True
    assert await permit.check_url(reader, "DELETE", f"{base}/documents/42", tenant) is False
    other_tenant = unique_key("url-other-tenant")
    await create(teardown, permit.api.tenants, other_tenant, {"name": other_tenant})
    assert await permit.check_url(reader, "GET", f"{base}/documents/42", other_tenant) is False
    assert await permit.check_url(outsider, "GET", f"{base}/documents/42", tenant) is False
    # No rule matches these, so the PDP answers that the user is not authorized.
    assert await permit.check_url(reader, "POST", f"{base}/documents/42", tenant) is False
    assert await permit.check_url(reader, "GET", f"{base}/folders/42", tenant) is False
    assert sync_permit.check_url(reader, "GET", f"{base}/documents/42", tenant) is True
    assert sync_permit.check_url(outsider, "GET", f"{base}/documents/42", tenant) is False
