"""Offline tests of the resource strings the authorization queries take (PER-20717).

A resource given as a string is ``"type"`` or ``"type:key"``. A string with more parts raises
a ``ValueError`` that names the method it was given to, before any request is sent.

Each call goes through the async and the blocking client, and every request would be served
by a local ``pytest_httpserver``, so no API key or PDP is needed.
"""

import pytest
from pytest_httpserver import HTTPServer

from permit.config import PermitConfig
from tests.utils import Call, call, invoke_permit

FLAVOURS = ["async", "sync"]
INVALID = "document:readme:extra"

# Each method that takes a resource string, called with one that has too many parts.
CALLS = {
    "check": call("check", "alice", "read", INVALID),
    "check_all_tenants": call("check_all_tenants", "alice", "read", INVALID),
    "bulk_check": call(
        "bulk_check",
        [
            {"user": "alice", "action": "read", "resource": "document"},
            {"user": "alice", "action": "read", "resource": INVALID},
        ],
    ),
    "authorized_users": call("authorized_users", "read", INVALID),
}


@pytest.mark.parametrize("flavour", FLAVOURS)
@pytest.mark.parametrize("target", CALLS.values(), ids=CALLS.keys())
def test_a_resource_string_with_too_many_parts_raises_naming_the_method_called(
    httpserver: HTTPServer, config: PermitConfig, target: Call, flavour: str
) -> None:
    with pytest.raises(ValueError, match="invalid resource string") as raised:
        invoke_permit(config, flavour, target)

    assert str(raised.value) == f"permit.{target.path}() got invalid resource string: {INVALID}"
    assert httpserver.log == []
