"""``SdkLogger.redacting()``: a secret replaced while a block runs, then dropped (PER-16801).

The Elements-route methods of ``permit.elements`` hold the end user's Elements token for one
call. They register it with ``redacting()``, so the SDK's log records and exceptions show
``[REDACTED]`` in its place during the call, and the registered secrets don't grow with
every call. Each test uses an ``SdkLogger`` of its own, so the process-wide one is untouched.
"""

import asyncio

import pytest

from permit.utils.sdk_logger import REDACTED, SdkLogger

TOKEN = "permit_elements_permit_login_4d1e8b2c6a0f"
API_KEY = "permit_key_fake_0123456789abcdef"


def test_a_secret_is_replaced_in_the_block_only() -> None:
    redactor = SdkLogger()

    with redactor.redacting(TOKEN):
        assert redactor.scrub(f"Bearer {TOKEN}") == f"Bearer {REDACTED}"
        assert redactor.scrub_bytes(TOKEN.encode()) == REDACTED.encode()

    assert redactor.scrub(f"Bearer {TOKEN}") == f"Bearer {TOKEN}"


def test_the_forms_redact_replaces_are_replaced() -> None:
    """Without surrounding whitespace, and in lower case, as for the API key."""
    redactor = SdkLogger()
    secret = f" {TOKEN.upper()} "

    with redactor.redacting(secret):
        assert redactor.scrub(TOKEN.upper()) == REDACTED
        assert redactor.scrub(TOKEN) == REDACTED

    assert redactor.scrub(TOKEN) == TOKEN


def test_a_secret_stays_until_the_last_block_that_holds_it_ends() -> None:
    redactor = SdkLogger()

    with redactor.redacting(TOKEN):
        with redactor.redacting(TOKEN):
            pass
        assert redactor.scrub(TOKEN) == REDACTED

    assert redactor.scrub(TOKEN) == TOKEN


def test_concurrent_calls_with_one_token_keep_it_redacted() -> None:
    """Two tasks at once: the first to end does not drop the other's secret."""
    redactor = SdkLogger()
    seen: list[str] = []

    async def call(first: asyncio.Event, second: asyncio.Event) -> None:
        with redactor.redacting(TOKEN):
            first.set()
            await second.wait()
            seen.append(redactor.scrub(TOKEN))

    async def both() -> None:
        started, ended = asyncio.Event(), asyncio.Event()
        late = asyncio.create_task(call(started, ended))
        await started.wait()
        with redactor.redacting(TOKEN):
            pass
        ended.set()
        await late

    asyncio.run(both())

    assert seen == [REDACTED]
    assert redactor.scrub(TOKEN) == TOKEN


def test_a_secret_is_dropped_when_the_block_raises() -> None:
    redactor = SdkLogger()

    with pytest.raises(RuntimeError), redactor.redacting(TOKEN):
        raise RuntimeError(redactor.scrub(TOKEN))

    assert redactor.scrub(TOKEN) == TOKEN


def test_a_secret_redact_registered_stays_after_a_block_of_it() -> None:
    redactor = SdkLogger()
    redactor.redact(API_KEY)

    with redactor.redacting(API_KEY), redactor.redacting(TOKEN):
        assert redactor.scrub(f"{API_KEY} {TOKEN}") == f"{REDACTED} {REDACTED}"

    assert redactor.scrub(f"{API_KEY} {TOKEN}") == f"{REDACTED} {TOKEN}"


def test_a_short_secret_is_ignored() -> None:
    """Replacing a short value everywhere would mangle the SDK's own text."""
    redactor = SdkLogger()

    with redactor.redacting("Bearer"):
        assert redactor.scrub("Bearer abc") == "Bearer abc"


def test_a_copy_of_the_state_taken_before_a_secret_is_registered_restores_it() -> None:
    """Tests save ``vars()`` of the process-wide logger and put it back after them."""
    redactor = SdkLogger()
    saved = vars(redactor).copy()

    redactor.redact(API_KEY)
    with redactor.redacting(TOKEN):
        vars(redactor).update(saved)
    vars(redactor).update(saved)
    redactor.redact(API_KEY)

    assert redactor.scrub(f"{API_KEY} {TOKEN}") == f"{REDACTED} {TOKEN}"
