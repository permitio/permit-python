"""Offline tests that the SDK's email fields never reach dnspython (PER-18024).

pydantic validates an EmailStr with email-validator, which installs dnspython. On Python 3.10
dnspython stays at 2.8.0, which has two advisories in its DNS message and zone parsers, and the
dependency audit accepts them there (.github/scripts/audit_exceptions.json) because permit does
not call dnspython: pydantic checks the address with check_deliverability=False, so no DNS
query is made. These tests keep that reason true on both pydantic majors, for a model built
directly and for one the SDK builds from a request.
"""

from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

import dns.resolver
import email_validator
import pytest
from pytest_httpserver import HTTPServer

from permit import Permit, PermitConfig
from permit.api.models import UserCreate
from tests.utils import FACTS

# email-validator rejects special-use domains such as .invalid before any lookup, so the
# address uses an ordinary one; the fixture below makes every lookup fail anyway.
EMAIL = "user-1@example.com"

# Every way into dnspython's resolver: email-validator asks for the default resolver and
# queries it, and a caller could also build a Resolver or use the module-level helpers.
RESOLVER_FUNCTIONS = (
    "get_default_resolver",
    "resolve",
    "resolve_address",
    "resolve_name",
    "resolve_at",
    "query",
    "canonical_name",
    "zone_for_name",
)
RESOLVER_METHODS = ("resolve", "resolve_address", "resolve_name", "query", "canonical_name")


class DnsLookupError(AssertionError):
    """Raised by every patched dnspython entry point."""


def _refuse(*args: object, **kwargs: object) -> None:
    raise DnsLookupError((args, kwargs))


@pytest.fixture
def no_dns(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in RESOLVER_FUNCTIONS:
        monkeypatch.setattr(dns.resolver, name, _refuse)
    for name in RESOLVER_METHODS:
        monkeypatch.setattr(dns.resolver.Resolver, name, _refuse)
    # Proof that the patch covers what email-validator calls when it does look up a domain.
    with pytest.raises(DnsLookupError):
        email_validator.validate_email(EMAIL, check_deliverability=True)


def user_read(key: str, email: str) -> dict[str, Any]:
    now = datetime.now(timezone.utc).isoformat()
    return {
        "key": key,
        "email": email,
        "id": str(uuid4()),
        "organization_id": str(uuid4()),
        "project_id": str(uuid4()),
        "environment_id": str(uuid4()),
        "created_at": now,
        "updated_at": now,
    }


@pytest.mark.usefixtures("no_dns")
def test_building_a_model_with_an_email_field_makes_no_dns_lookup() -> None:
    user = UserCreate(key="user-1", email=EMAIL)
    parsed = UserCreate.parse_obj({"key": "user-2", "email": EMAIL})

    assert user.email == EMAIL
    assert parsed.email == EMAIL


@pytest.mark.usefixtures("no_dns")
async def test_the_sdk_builds_and_reads_email_fields_without_a_dns_lookup(
    httpserver: HTTPServer, config: PermitConfig
) -> None:
    httpserver.expect_request(f"{FACTS}/users", method="POST").respond_with_json(
        user_read("user-1", EMAIL)
    )

    async with Permit(config) as permit:
        created = await permit.api.users.create({"key": "user-1", "email": EMAIL})

    assert created.email == EMAIL
    assert [request.get_json()["email"] for request, _ in httpserver.log] == [EMAIL]
