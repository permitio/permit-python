"""permit.api.access_requests and permit.elements' access requests on the API (PER-16801).

The routes are early access. Every call acts as a user in a tenant, through an element: the
API decides what the user may do from their roles in the tenant and the permission levels the
element gives those roles. The test's approval-flow element gives the reviewers' role level 1,
which may review every request, and the roles that can be asked for level 3. Filing a request
also takes level 1 or 2 there, so the requester holds the reviewers' role too; the API still
refuses to let a user review their own request.

The permit.elements methods act as the user of an Elements login instead: the test logs the
requester and the reviewer in with permit.elements.login_as() and the API key, and sends each
call with the login's Elements token.

The API answers 403 to every call of the reviewer route (PER-19415); when it refuses
update_reviewer(), that test checks the request is unchanged, cancels it as the requester and
then skips, so the log shows the update did not pass.

The SDK has no method for Elements configuration (the API coverage allowlist excludes it), so
the test creates its element with a plain HTTP request to the Permit API. It makes its own
tenant, roles, users and element in the environment the API key belongs to. Every key is
unique to the run, and every delete is registered before the create it undoes, so a test that
fails part way still removes what it made. Teardown runs in reverse order of registration, and
a 404 there counts as success. No PDP is involved: every route is on the API.
"""

import asyncio
import functools
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack
from typing import Any, Final, NamedTuple, TypedDict
from uuid import UUID

import aiohttp
import pytest

from permit import Permit
from permit.api.models import RequestStatus
from permit.api.roles import RolesApi
from permit.api.tenants import TenantsApi
from permit.api.users import UsersApi
from permit.exceptions import PermitApiError
from permit.sync import Permit as SyncPermit
from tests.utils import delete_quietly, unique_key

pytestmark = pytest.mark.e2e

NOT_FOUND: Final[int] = 404
FORBIDDEN: Final[int] = 403
RATE_LIMITED: Final[int] = 429
# Like the SDK-call retry in conftest.py, which these plain requests bypass: the shared test
# environment hits the API's burst limit during teardown.
RATE_LIMIT_ATTEMPTS: Final[int] = 9
MAX_BACKOFF_S: Final[float] = 30.0


@pytest.fixture
async def teardown() -> AsyncIterator[AsyncExitStack]:
    """The deletes a test registers, run once the test ends."""
    async with AsyncExitStack() as stack:
        yield stack


async def send(permit: Permit, method: str, url: str, body: object = None) -> int:
    """Send ``body`` to the Permit API with the client's API key, and return the status.

    A 429 is retried after the server's Retry-After, or with exponential backoff when it sends
    none, so a throttled teardown still deletes what the test made. The last 429 is returned.
    """
    headers = {"Authorization": f"Bearer {permit.config.token}"}
    async with aiohttp.ClientSession() as session:
        for attempt in range(RATE_LIMIT_ATTEMPTS):
            async with session.request(method, url, json=body, headers=headers) as response:
                await response.read()
                retry_after = response.headers.get("Retry-After", "")
                if response.status != RATE_LIMITED or attempt == RATE_LIMIT_ATTEMPTS - 1:
                    return response.status
            delay = (
                float(retry_after) if retry_after.isdigit() else min(2.0**attempt, MAX_BACKOFF_S)
            )
            await asyncio.sleep(delay)
    msg = "unreachable"
    raise AssertionError(msg)


async def create(
    teardown: AsyncExitStack, api: RolesApi | TenantsApi | UsersApi, key: str, data: dict[str, Any]
) -> None:
    """Create an object through ``api``, its delete registered first."""
    teardown.push_async_callback(delete_quietly, functools.partial(api.delete, key), key)
    await api.create({"key": key, **data})


async def delete_element(permit: Permit, url: str) -> None:
    status = await send(permit, "DELETE", url)
    assert status in {204, NOT_FOUND}, f"could not delete the element {url}: {status}"


async def create_element(
    permit: Permit, teardown: AsyncExitStack, roles_to_levels: dict[str, list[str]]
) -> str:
    """Create an approval-flow element with ``roles_to_levels``, its delete registered first.

    The client's API context must be resolved, which its first API call does.
    """
    context = permit.config.api_context
    assert context.project is not None
    assert context.environment is not None
    elements = f"{permit.config.api_url}/v2/elements/{context.project}/{context.environment}"
    key = unique_key("access-requests")
    teardown.push_async_callback(delete_element, permit, f"{elements}/{key}")
    body = {
        "key": key,
        "name": key,
        "elements_type": "approval_flow",
        "settings": {},
        "roles_to_levels": roles_to_levels,
    }
    status = await send(permit, "POST", f"{elements}/config", body)
    assert status == 200, f"could not create the element: {status}"
    return key


class Scope(TypedDict):
    """The keyword arguments that name who an access-request call acts as, and where."""

    elements_config_key: str
    user_key: str
    tenant_key: str


class Setup(NamedTuple):
    """A tenant, an element, a requester and a reviewer in that tenant, and two roles to ask for."""

    tenant: str
    element: str
    requester: str
    requester_id: UUID
    reviewer: str
    auditor: str
    billing: str

    def acting_as(self, user: str) -> Scope:
        """The scope of a call that acts as ``user`` in the tenant, through the element."""
        return Scope(elements_config_key=self.element, user_key=user, tenant_key=self.tenant)


@pytest.fixture
async def setup(permit: Permit, teardown: AsyncExitStack) -> Setup:
    tenant = unique_key("ar-tenant")
    reviewers = unique_key("ar-reviewers")
    auditor = unique_key("ar-auditor")
    billing = unique_key("ar-billing")
    requester = unique_key("ar-requester")
    reviewer = unique_key("ar-reviewer")
    await create(teardown, permit.api.tenants, tenant, {"name": tenant})
    for role in (reviewers, auditor, billing):
        await create(teardown, permit.api.roles, role, {"name": role})
    await create(teardown, permit.api.users, requester, {})
    await create(teardown, permit.api.users, reviewer, {})
    for user in (requester, reviewer):
        await permit.api.users.assign_role({"user": user, "role": reviewers, "tenant": tenant})
    element = await create_element(
        permit, teardown, {"LEVEL_1": [reviewers], "LEVEL_3": [auditor, billing]}
    )
    requester_id = (await permit.api.users.get(requester)).id
    return Setup(tenant, element, requester, requester_id, reviewer, auditor, billing)


async def has_role(permit: Permit, user: str, role: str, tenant: str) -> bool:
    """Whether the API lists an assignment of ``role`` to ``user`` in ``tenant``."""
    assignments = await permit.api.role_assignments.list(
        user_key=user, role_key=role, tenant_key=tenant
    )
    return len(assignments) > 0


async def test_an_access_request_is_filed_listed_approved_denied_and_canceled(
    permit: Permit, sync_permit: SyncPermit, setup: Setup
) -> None:
    access_requests = permit.api.access_requests
    as_requester = setup.acting_as(setup.requester)
    as_reviewer = setup.acting_as(setup.reviewer)

    def asking_for(role: str) -> dict[str, Any]:
        return {
            "access_request_details": {"tenant": setup.tenant, "role": role},
            "reason": f"PER-16801 e2e: {role}",
        }

    filed = await access_requests.create(asking_for(setup.auditor), **as_requester)
    assert filed.status == RequestStatus.pending
    assert filed.requesting_user_id == setup.requester_id
    assert filed.reason == f"PER-16801 e2e: {setup.auditor}"

    pending = await access_requests.list(**as_reviewer, status=RequestStatus.pending)
    assert [request.id for request in pending.data] == [filed.id]
    assert pending.total_count == 1
    fetched = await access_requests.get(filed.id, **as_reviewer)
    assert fetched.id == filed.id
    assert fetched.status == RequestStatus.pending
    assert sync_permit.api.access_requests.get(filed.id, **as_reviewer) == fetched

    # The requester may not review their own request, even at level 1.
    with pytest.raises(PermitApiError) as refused:
        await access_requests.approve(filed.id, {}, **as_requester)
    assert refused.value.status_code == FORBIDDEN
    assert not await has_role(permit, setup.requester, setup.auditor, setup.tenant)

    approved = await access_requests.approve(
        filed.id, {"reviewer_comment": "Welcome"}, **as_reviewer
    )
    assert approved.id == filed.id
    assert approved.status == RequestStatus.approved
    assert approved.reviewer_comment == "Welcome"
    # Approving granted the role the request asked for, in its tenant.
    assert await has_role(permit, setup.requester, setup.auditor, setup.tenant)

    to_deny = await access_requests.create(asking_for(setup.billing), **as_requester)
    denied = await access_requests.deny(
        to_deny.id, {"reviewer_comment": "Ask your manager"}, **as_reviewer
    )
    assert denied.status == RequestStatus.denied
    assert denied.reviewer_comment == "Ask your manager"

    to_cancel = await access_requests.create(asking_for(setup.billing), **as_requester)
    canceled = await access_requests.cancel(to_cancel.id, **as_requester)
    assert canceled.status == RequestStatus.canceled
    assert not await has_role(permit, setup.requester, setup.billing, setup.tenant)

    statuses = {
        request.id: request.status for request in (await access_requests.list(**as_reviewer)).data
    }
    assert statuses == {
        filed.id: RequestStatus.approved,
        to_deny.id: RequestStatus.denied,
        to_cancel.id: RequestStatus.canceled,
    }
    for_billing = await access_requests.list(**as_reviewer, role=setup.billing)
    assert {request.id for request in for_billing.data} == {to_deny.id, to_cancel.id}


async def test_update_reviewer_changes_the_role_a_pending_request_asks_for(
    permit: Permit, setup: Setup
) -> None:
    access_requests = permit.api.access_requests
    as_requester = setup.acting_as(setup.requester)
    as_reviewer = setup.acting_as(setup.reviewer)
    filed = await access_requests.create(
        {"access_request_details": {"tenant": setup.tenant, "role": setup.billing}},
        **as_requester,
    )
    billing_role_id = filed.access_request_details.role
    # The reviewer can read the request through the element, so a 403 from update_reviewer()
    # below is the reviewer route's own refusal, not a fault in the setup.
    before = await access_requests.get(filed.id, **as_reviewer)
    assert before.status == RequestStatus.pending

    try:
        updated = await access_requests.update_reviewer(
            filed.id, {"role": setup.auditor, "reviewer_comment": "Auditor fits"}, **as_reviewer
        )
    except PermitApiError as error:
        if error.status_code != FORBIDDEN:
            raise
        assert await access_requests.get(filed.id, **as_reviewer) == before
        canceled = await access_requests.cancel(filed.id, **as_requester)
        assert canceled.status == RequestStatus.canceled
        pytest.skip(
            "The API answers 403 to every call of the reviewer route (PER-19415); "
            "un-skip when PER-19415 is deployed."
        )

    assert updated.status == RequestStatus.pending
    assert updated.reviewer_comment == "Auditor fits"
    assert updated.access_request_details.role != billing_role_id
    approved = await access_requests.approve(filed.id, {}, **as_reviewer)
    assert approved.status == RequestStatus.approved
    assert await has_role(permit, setup.requester, setup.auditor, setup.tenant)
    assert not await has_role(permit, setup.requester, setup.billing, setup.tenant)


class ElementsLogin(TypedDict):
    """The keyword arguments that name the element and the login a permit.elements call uses."""

    elements_config_key: str
    elements_token: str


async def elements_token(permit: Permit, user: str, tenant: str) -> str:
    """The Elements token of a login as ``user`` in ``tenant``, through ``login_as()``."""
    ticket = await permit.elements.login_as(user, tenant)
    assert ticket.error is None, f"login_as was refused: {ticket.error} ({ticket.error_code})"
    assert ticket.element_bearer_token is not None
    return ticket.element_bearer_token


async def test_access_requests_are_filed_listed_read_canceled_and_approved_as_an_elements_login(
    permit: Permit, sync_permit: SyncPermit, setup: Setup
) -> None:
    elements = permit.elements
    as_requester = ElementsLogin(
        elements_config_key=setup.element,
        elements_token=await elements_token(permit, setup.requester, setup.tenant),
    )
    as_reviewer = ElementsLogin(
        elements_config_key=setup.element,
        elements_token=await elements_token(permit, setup.reviewer, setup.tenant),
    )

    filed = await elements.create_access_request(
        {
            "access_request_details": {"tenant": setup.tenant, "role": setup.auditor},
            "reason": "PER-16801 e2e: as an Elements login",
        },
        **as_requester,
    )
    assert filed.status == RequestStatus.pending
    assert filed.requesting_user_id == setup.requester_id

    # The route lists the requests of the whole environment that the reviewer may see; the
    # run's own tenant narrows it to this test's.
    pending = await elements.list_access_requests(
        **as_reviewer, tenant=setup.tenant, status=RequestStatus.pending
    )
    assert [request.id for request in pending.data] == [filed.id]
    assert pending.data[0].requesting_user_id == setup.requester_id

    fetched = await elements.get_access_request(filed.id, **as_reviewer)
    assert fetched.id == filed.id
    assert fetched.status == RequestStatus.pending
    assert sync_permit.elements.get_access_request(filed.id, **as_reviewer) == fetched

    canceled = await elements.cancel_access_request(filed.id, **as_requester)
    assert canceled.status == RequestStatus.canceled
    # The API-key route reads the same request.
    as_reviewer_by_key = setup.acting_as(setup.reviewer)
    read_by_key = await permit.api.access_requests.get(filed.id, **as_reviewer_by_key)
    assert read_by_key.status == RequestStatus.canceled
    assert not await has_role(permit, setup.requester, setup.auditor, setup.tenant)

    to_approve = await elements.create_access_request(
        {"access_request_details": {"tenant": setup.tenant, "role": setup.billing}},
        **as_requester,
    )
    approved = await elements.approve_access_request(
        to_approve.id, {"reviewer_comment": "Welcome"}, **as_reviewer
    )
    assert approved.id == to_approve.id
    assert approved.status == RequestStatus.approved
    assert approved.reviewer_comment == "Welcome"
    # Approving granted the role the request asked for, in its tenant.
    assert await has_role(permit, setup.requester, setup.billing, setup.tenant)
