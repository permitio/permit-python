import asyncio
import functools
import os
import random
import types
from collections.abc import AsyncIterator, Awaitable, Callable, Coroutine, Iterator
from contextlib import AsyncExitStack
from typing import Any, ParamSpec, TypeVar, cast

import pytest
from loguru import logger
from pytest_httpserver import HTTPServer

import permit.logger as permit_logger
from permit import Permit, PermitConfig
from permit.api.base import SimpleHttpClient
from permit.config import LoggerConfig
from permit.exceptions import PermitApiError
from permit.sync import Permit as SyncPermit
from permit.utils.sdk_logger import SdkLogger, sdk_logger
from tests.utils import (
    CLOUD_PDP_URL,
    Runner,
    SdkRecord,
    directly,
    inside_a_running_event_loop,
    offline_config,
)

# Records the requests the tests send, for the API coverage report. Inert unless a
# record file is given (see that module).
pytest_plugins = ("tests.api_coverage_recorder",)

# pytest_httpserver's `httpserver` fixture binds a free port chosen by the OS,
# so parallel runs on one machine cannot collide. Tests reach it through
# httpserver.url_for(), never a hardcoded port. Set PYTEST_HTTPSERVER_PORT to
# pin one when debugging.


@pytest.fixture(scope="session")
def httpserver_listen_address() -> tuple[str, int]:
    """Where the `httpserver` fixture listens: 127.0.0.1, which its URLs then name too.

    By default it listens on 127.0.0.1 but names "localhost" in its URLs, which resolves to
    ::1 first, where nothing listens. Now and then the OS gives the client's ::1 socket the
    server's port as its own, and the socket connects to itself and reads back its own
    request.
    """
    return "127.0.0.1", int(os.environ.get("PYTEST_HTTPSERVER_PORT") or 0)


@pytest.fixture
def config(httpserver: HTTPServer) -> PermitConfig:
    """An offline PermitConfig: the API and the PDP are both the local ``httpserver``."""
    return offline_config(httpserver.url_for("").rstrip("/"))


@pytest.fixture
def pdp_server(httpserver_ipv4: HTTPServer) -> HTTPServer:
    """A server of its own for the PDP, so a request reaching it is told from one to the API."""
    return httpserver_ipv4


@pytest.fixture
def split_config(config: PermitConfig, pdp_server: HTTPServer) -> PermitConfig:
    """The offline config with the API on ``httpserver`` and the PDP on ``pdp_server``."""
    config.pdp = pdp_server.url_for("").rstrip("/")
    return config


@pytest.fixture
def proxy_config(httpserver: HTTPServer, pdp_server: HTTPServer) -> PermitConfig:
    """The offline config with ``proxy_facts_via_pdp`` on and the PDP on ``pdp_server``."""
    offline = offline_config(httpserver.url_for("").rstrip("/"))
    return PermitConfig(
        token=offline.token,
        api_url=offline.api_url,
        pdp=pdp_server.url_for("").rstrip("/"),
        api_context=offline.api_context,
        proxy_facts_via_pdp=True,
        facts_sync_timeout=2.5,
        facts_sync_timeout_policy="fail",
    )


@pytest.fixture(params=[directly, inside_a_running_event_loop], ids=lambda run: run.__name__)
def run(request: pytest.FixtureRequest) -> Runner:
    """How the test makes the blocking call: from plain code, or from a coroutine."""
    return cast("Runner", request.param)


# --- the SDK's log records ---------------------------------------------------------------


def _probe() -> None:
    logger.log("TRACE", "permit logging probe")


def _permit_records_enabled() -> bool:
    """Whether loguru lets the records of the permit package through right now.

    loguru has no getter for this, so log a TRACE record from a function whose module name
    is in the package, and see whether a sink receives it.
    """
    received: list[str] = []
    probe_module = "permit._logging_probe"
    sink_id = logger.add(
        received.append, level="TRACE", filter=lambda record: record["name"] == probe_module
    )
    try:
        types.FunctionType(_probe.__code__, {"__name__": probe_module, "logger": logger})()
    finally:
        logger.remove(sink_id)
    return bool(received)


@pytest.fixture
def isolated_logging(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Start as a fresh process does, and put the SdkLogger and loguru's switches back after.

    Restoring loguru's switch for "permit" also drops any switch a test set for a module of
    the package.
    """
    monkeypatch.setattr(permit_logger, "_warned_levels", set())
    was_enabled = _permit_records_enabled()
    saved = vars(sdk_logger).copy()
    vars(sdk_logger).update(vars(SdkLogger()))
    logger.enable("permit")
    yield
    vars(sdk_logger).update(saved)
    if was_enabled:
        logger.enable("permit")
    else:
        logger.disable("permit")


@pytest.fixture
def sdk_records(
    isolated_logging: None,  # noqa: ARG001 - requested for its setup and teardown
) -> Iterator[list[SdkRecord]]:
    """Every record the SDK passes to loguru's sinks during the test, oldest first.

    loguru's default sink prints each of them to stderr. The test starts with the SDK's log
    settings as a fresh process has them, as ``isolated_logging`` does.
    """
    records: list[SdkRecord] = []
    sink_id = logger.add(
        lambda message: records.append(
            SdkRecord(message.record["level"].name, message.record["message"])
        ),
        level=0,
        filter="permit",
    )
    yield records
    logger.remove(sink_id)


P = ParamSpec("P")
R = TypeVar("R")


# The fixtures below need a real API key, the Permit API and a PDP. Every test
# that uses them is marked e2e, which the offline CI job deselects.
MISSING_KEY = (
    "PDP_API_KEY is not configured, test cannot run! "
    'Tests that need it are marked e2e: deselect them with -m "not e2e".'
)


@pytest.fixture
def permit_config() -> PermitConfig:
    default_pdp_address = (
        CLOUD_PDP_URL if os.getenv("CLOUD_PDP") == "true" else "http://localhost:7766"
    )
    default_api_address = (
        "https://api.permit.io" if os.getenv("API_TIER") == "prod" else "http://localhost:8000"
    )

    token = os.getenv("PDP_API_KEY", "")
    pdp_address = os.getenv("PDP_URL", default_pdp_address)
    api_url = os.getenv("PDP_CONTROL_PLANE", default_api_address)

    if not token:
        pytest.fail(MISSING_KEY)

    return PermitConfig(
        token=token,
        pdp=pdp_address,
        api_url=api_url,
        log=LoggerConfig(level="debug", enable=True),
    )


@pytest.fixture
async def permit(permit_config: PermitConfig, teardown: AsyncExitStack) -> Permit:
    """A client of the API and PDP the e2e tests use, closed once the test's teardown ends.

    Its ``close()`` is the first callback on ``teardown``, so it runs last: after the deletes
    the test registers there, which send their requests through it.
    """
    client = Permit(permit_config)
    teardown.push_async_callback(client.close)
    return client


@pytest.fixture
async def teardown() -> AsyncIterator[AsyncExitStack]:
    """The deletes a test and its fixtures register, run once the test ends.

    Register each delete just before the create it undoes. Teardown then removes what the
    test made, even when it fails part way, and sends no delete for an object it never got
    as far as creating. Deletes run in reverse order of registration.
    """
    async with AsyncExitStack() as stack:
        yield stack


@pytest.fixture
def container_pdp(permit_config: PermitConfig) -> None:
    """Skip the test when the PDP the ``permit`` fixtures call is the hosted cloud PDP.

    That PDP is the one PDP_URL names, or with PDP_URL unset and CLOUD_PDP=true, the cloud
    PDP. The CI jobs that run these tests start a container PDP and point PDP_URL at it.

    For the tests of what only a container PDP serves: ``check_url``, ``check_all_tenants``,
    the routes of ``permit.pdp_api``, and the ``/facts`` routes that ``proxy_facts_via_pdp``
    sends facts to, for which the cloud PDP answers 404, and ABAC decisions, which the cloud
    PDP does not evaluate. The tenant membership tests use it too: they pin the container
    PDP's answer to ``get_user_tenants``, and ``tests/test_cloud_pdp_e2e.py`` checks the
    cloud PDP's.
    """
    if permit_config.pdp.startswith(CLOUD_PDP_URL):
        pytest.skip(
            f"container-PDP-only test: the PDP in use is the cloud PDP ({permit_config.pdp}), "
            "and this test checks what a container PDP answers. "
            "Point PDP_URL at a container PDP."
        )


@pytest.fixture
def sync_permit(permit_config: PermitConfig) -> Iterator[SyncPermit]:
    """The blocking client of the API and PDP the e2e tests use, closed when the test ends."""
    with SyncPermit(permit_config) as client:
        yield client


@pytest.fixture
def permit_config_cloud() -> PermitConfig:
    token = os.getenv("PDP_API_KEY", "")
    pdp_address = os.getenv("PDP_URL", CLOUD_PDP_URL)
    api_url = os.getenv("PDP_CONTROL_PLANE", "https://api.permit.io")

    if not token:
        pytest.fail(MISSING_KEY)

    return PermitConfig(
        token=token,
        pdp=pdp_address,
        api_url=api_url,
        log=LoggerConfig(level="debug", enable=True),
    )


@pytest.fixture
async def permit_cloud(permit_config_cloud: PermitConfig, teardown: AsyncExitStack) -> Permit:
    """A client of the cloud PDP, closed after the test's teardown, as ``permit`` is."""
    client = Permit(permit_config_cloud)
    teardown.push_async_callback(client.close)
    return client


# --------------------------------------------------------------------------
# Rate-limit resilience
#
# The whole suite runs against ONE environment on the shared cloud test
# project, and it creates and tears down a lot. That exceeds the API's burst
# limit, which surfaces as HTTP 429 part-way through a test or during its
# teardown -- a throttled request, not a product defect.
#
# Previously eight of these tests were @pytest.mark.xfail, so their 429s were
# swallowed and nobody noticed. With the markers removed the throttling is
# visible, so it has to be handled honestly: retry with backoff until the call
# actually succeeds, rather than tolerating the failure. Tolerating is worse
# than it looks -- a tolerated DELETE leaves the object alive, and the
# assert-it-is-gone check that follows then fails with "DID NOT RAISE".
#
# This wraps the SDK's HTTP layer for the TEST SESSION ONLY. The SDK itself is
# unchanged: adding implicit retries to a published client is a behaviour
# change callers did not ask for.
# --------------------------------------------------------------------------

_RATE_LIMIT_STATUS = 429
# Six attempts (~63s of backoff) was not always enough: a teardown still
# exhausted them. Nine caps a single call at ~two minutes of waiting, which is
# cheap next to a red build, and the loop exits the moment the call succeeds.
_MAX_RETRIES = 9
_BASE_BACKOFF_S = 1.0
_MAX_BACKOFF_S = 30.0


def _retry_after_seconds(err: PermitApiError) -> float | None:
    """The server's own Retry-After, when it sends one."""
    try:
        raw = err.response.headers.get("Retry-After")
    except Exception:  # a missing/odd header must never mask the 429
        return None
    if not raw:
        return None
    try:
        return max(0.0, float(raw))
    except ValueError:
        return None


def _retry_on_rate_limit(
    method: Callable[P, Awaitable[R]],
) -> Callable[P, Coroutine[Any, Any, R]]:
    @functools.wraps(method)
    async def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
        for attempt in range(_MAX_RETRIES):
            try:
                return await method(*args, **kwargs)
            except PermitApiError as err:
                if err.status_code != _RATE_LIMIT_STATUS or attempt == _MAX_RETRIES - 1:
                    raise
                # Prefer what the server asked for; otherwise exponential
                # backoff with jitter, so parallel callers do not retry in
                # lockstep and re-trip the limit together.
                delay = _retry_after_seconds(err)
                if delay is None:
                    delay = min(_BASE_BACKOFF_S * (2**attempt), _MAX_BACKOFF_S)
                    delay *= 0.5 + random.random() / 2  # noqa: S311 - jitter, not crypto
                logger.warning(
                    f"rate limited (429); retrying in {delay:.1f}s "
                    f"(attempt {attempt + 1}/{_MAX_RETRIES})"
                )
                await asyncio.sleep(delay)
        msg = "unreachable"
        raise AssertionError(msg)  # pragma: no cover

    return wrapper


@pytest.fixture(scope="session", autouse=True)
def retry_rate_limited_requests() -> Iterator[None]:
    """Make every SDK HTTP verb retry a 429 for the duration of the test session."""
    verbs = ("get", "post", "put", "patch", "delete")
    originals = {verb: getattr(SimpleHttpClient, verb) for verb in verbs}
    for verb, original in originals.items():
        setattr(SimpleHttpClient, verb, _retry_on_rate_limit(original))
    yield
    for verb, original in originals.items():
        setattr(SimpleHttpClient, verb, original)
