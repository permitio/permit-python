"""permit.api.pdps against the Permit API (PER-16337, PER-16737).

``refresh()`` asks Permit to make every PDP of the environment the API key belongs to fetch
its data again, and ``refresh_pdp()`` the PDPs of one of its PDP configurations. Every
environment has at least one PDP configuration, and the calls return once Permit has sent
the refresh, so these tests check what they return, not what the PDPs do with it. The tests
create nothing, so there is nothing to tear down.
"""

from uuid import UUID, uuid4

import pytest

from permit import Permit
from permit.api.models import PDPDataRefreshResponse
from permit.exceptions import PermitNotFoundError
from permit.sync import Permit as SyncPermit

pytestmark = pytest.mark.e2e


async def test_refresh_returns_a_new_update_for_the_environments_pdps(permit: Permit) -> None:
    first = await permit.api.pdps.refresh(reason="permit-python e2e")
    second = await permit.api.pdps.refresh()

    for refreshed in (first, second):
        assert type(refreshed) is PDPDataRefreshResponse
        assert isinstance(refreshed.update_id, UUID)
        assert refreshed.pdp_ids
        assert len(set(refreshed.pdp_ids)) == len(refreshed.pdp_ids)
    # Each call sends an update of its own, to the same PDP configurations.
    assert first.update_id != second.update_id
    assert set(first.pdp_ids) == set(second.pdp_ids)


def test_the_blocking_client_refreshes_the_pdps(sync_permit: SyncPermit) -> None:
    refreshed = sync_permit.api.pdps.refresh(reason="permit-python e2e, blocking client")

    assert type(refreshed) is PDPDataRefreshResponse
    assert refreshed.pdp_ids


async def test_refresh_pdp_refreshes_one_pdp_configuration_of_the_environment(
    permit: Permit,
) -> None:
    pdp_id = (await permit.api.pdps.refresh()).pdp_ids[0]

    first = await permit.api.pdps.refresh_pdp(pdp_id, "permit-python e2e, one PDP")
    second = await permit.api.pdps.refresh_pdp(str(pdp_id))

    for refreshed in (first, second):
        assert type(refreshed) is PDPDataRefreshResponse
        assert isinstance(refreshed.update_id, UUID)
        assert refreshed.pdp_ids == [pdp_id]
    assert first.update_id != second.update_id


async def test_refresh_pdp_of_a_pdp_configuration_the_environment_lacks_raises_not_found(
    permit: Permit,
) -> None:
    with pytest.raises(PermitNotFoundError) as raised:
        await permit.api.pdps.refresh_pdp(uuid4())

    assert raised.value.status_code == 404


def test_the_blocking_client_refreshes_one_pdp(sync_permit: SyncPermit) -> None:
    pdp_id = sync_permit.api.pdps.refresh().pdp_ids[0]

    refreshed = sync_permit.api.pdps.refresh_pdp(pdp_id, "permit-python e2e, blocking client")

    assert type(refreshed) is PDPDataRefreshResponse
    assert refreshed.pdp_ids == [pdp_id]
