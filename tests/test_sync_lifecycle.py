"""Offline tests of the sync client's lifecycle: its background thread, close() and `with`.

permit.sync.Permit runs every blocking call on an event loop in a daemon thread of its own,
so that its calls share HTTP connections (PER-16344). These tests read what can be observed
from outside: the connections a local keep-alive server counts, the state of the client's
thread, the warnings issued, and how a separate interpreter exits.
"""

import asyncio
import concurrent.futures
import contextlib
import contextvars
import gc
import inspect
import os
import re
import subprocess
import sys
import threading
import time
import traceback
import types
import warnings
import weakref
from collections.abc import Callable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from contextvars import ContextVar
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, NoReturn, TypeVar
from uuid import uuid4

import pytest
from loguru import logger
from pytest_httpserver import HTTPServer

from permit.config import PermitConfig
from permit.exceptions import PermitApiError, PermitConnectionError
from permit.sync import Permit as SyncPermit
from permit.utils.http_sessions import LoopSessions
from permit.utils.sdk_logger import sdk_logger
from permit.utils.sync import (
    _FAST_RESTARTS,
    _RESTART_DELAY,
    SyncClass,
    _background_loop_of,
    _BackgroundLoop,
    _LoopThread,
)
from tests.keepalive_server import KeepAliveServer
from tests.utils import FACTS, SdkRecord, offline_config

REPO_ROOT = Path(__file__).resolve().parents[1]
LOOP_THREAD_NAME = "permit-sync-loop"
E = TypeVar("E", bound=BaseException)


@pytest.fixture
def server() -> Iterator[KeepAliveServer]:
    with KeepAliveServer() as server:
        yield server


@pytest.fixture
def permit(server: KeepAliveServer) -> Iterator[SyncPermit]:
    client = SyncPermit(offline_config(server.url))
    yield client
    close_within(client)


def close_within(client: SyncPermit, timeout: float = 5.0) -> None:
    """Close `client`, failing instead of waiting forever if its loop thread is stuck.

    A regression that deadlocks the thread, such as a blocking call the client lets wait for
    its own thread, would otherwise hang the test session here. The stuck thread is a
    daemon, and close() has already left the exit hook nothing to wait for.
    """
    closing = threading.Thread(target=client.close, daemon=True)
    closing.start()
    closing.join(timeout)
    assert not closing.is_alive(), "close() did not return: the client's loop thread is stuck"


def loop_thread(client: SyncPermit) -> threading.Thread | None:
    """The client's background thread, or None while it has none."""
    running = client._background_loop._thread
    return None if running is None else running.thread


def started_loop_threads(before: list[threading.Thread]) -> list[threading.Thread]:
    """The background loop threads running now that were not in `before`."""
    return [
        thread
        for thread in threading.enumerate()
        if thread.name == LOOP_THREAD_NAME and thread not in before
    ]


def wait_until_stopped(thread: threading.Thread, timeout: float = 5.0) -> None:
    """Wait for `thread` to end, a slice at a time.

    On a free-threaded build, an object that another thread releases is freed by the thread
    that created it, once that thread runs again. So a collected client's loop is only
    stopped when this thread wakes up, which one long join() would not let it do.
    """
    deadline = time.monotonic() + timeout
    while thread.is_alive() and time.monotonic() < deadline:
        thread.join(timeout=0.05)


def check(client: SyncPermit) -> bool:
    return client.check("user", "read", "document")


def user_payload(key: str) -> dict[str, Any]:
    now = datetime.now(UTC).isoformat()
    ids = {name: str(uuid4()) for name in ("id", "organization_id", "project_id", "environment_id")}
    return {"key": key, **ids, "created_at": now, "updated_at": now}


# --- the background thread ------------------------------------------------------------


def test_the_client_starts_no_thread_before_its_first_call(permit: SyncPermit) -> None:
    assert loop_thread(permit) is None


def test_the_calls_of_a_client_run_on_one_daemon_thread(permit: SyncPermit) -> None:
    before = threading.enumerate()

    assert check(permit) is True
    thread = loop_thread(permit)
    assert check(permit) is True

    assert thread is not None
    assert thread.is_alive()
    assert thread.daemon
    assert loop_thread(permit) is thread
    assert started_loop_threads(before) == [thread]


def test_many_threads_share_one_client_and_its_thread(
    permit: SyncPermit, server: KeepAliveServer
) -> None:
    threads, calls = 16, 10
    all_started = threading.Barrier(threads)
    before = threading.enumerate()

    def caller(index: int) -> list[bool]:
        all_started.wait(timeout=10)
        return [permit.check(f"user-{index}-{call}", "read", "document") for call in range(calls)]

    with ThreadPoolExecutor(max_workers=threads) as executor:
        results = list(executor.map(caller, range(threads)))

    assert results == [[True] * calls] * threads
    assert len(server.requests) == threads * calls
    assert started_loop_threads(before) == [loop_thread(permit)]


def test_a_call_from_a_thread_that_runs_an_event_loop(permit: SyncPermit) -> None:
    """The caller's loop is blocked for the call, which runs on the client's thread."""

    async def main() -> tuple[bool, threading.Thread]:
        return check(permit), threading.current_thread()

    allowed, caller = asyncio.run(main())

    assert allowed is True
    assert loop_thread(permit) not in (None, caller)


def sync_api_objects(root: object) -> list[object]:
    """Every object of a `SyncClass` class that `root` holds, through instance attributes."""
    found: list[object] = []
    pending, seen = [root], set()
    while pending:
        obj = pending.pop()
        if id(obj) in seen or not hasattr(obj, "__dict__"):
            continue
        seen.add(id(obj))
        if isinstance(type(obj), SyncClass):
            found.append(obj)
        pending.extend(
            value for value in vars(obj).values() if value.__class__.__module__.startswith("permit")
        )
    return found


@pytest.mark.parametrize("copy", [False, True], ids=["client", "wait_for_sync copy"])
def test_every_blocking_api_object_of_the_client_runs_on_its_loop(
    config: PermitConfig, *, copy: bool
) -> None:
    config.proxy_facts_via_pdp = True
    client = SyncPermit(config)
    with client.wait_for_sync() as waiting:
        objects = sync_api_objects(waiting if copy else client)

    # The enforcer, permit.api and its 19 sub-APIs, permit.elements and the PDP's role
    # assignments.
    assert len(objects) >= 23
    assert [obj for obj in objects if _background_loop_of(obj) is not client._background_loop] == []


@pytest.mark.parametrize(
    ("path", "response", "call"),
    [
        ("/allowed", {"allow": True}, lambda client: client.check("u", "read", "document")),
        (f"{FACTS}/users/u", None, lambda client: client.api.users.get("u")),
        ("/local/role_assignments", [], lambda client: client.pdp_api.role_assignments.list()),
    ],
    ids=["check", "api.users.get", "pdp_api.role_assignments.list"],
)
def test_a_call_through_any_api_starts_the_client_thread(
    httpserver: HTTPServer,
    config: PermitConfig,
    path: str,
    response: object,
    call: Callable[[SyncPermit], object],
) -> None:
    httpserver.expect_oneshot_request(path).respond_with_json(
        user_payload("u") if response is None else response
    )
    with SyncPermit(config) as client:
        call(client)
        thread = loop_thread(client)

    assert thread is not None
    assert not thread.is_alive()
    httpserver.check_assertions()


# --- close() and `with` ---------------------------------------------------------------


def test_close_stops_and_joins_the_thread(permit: SyncPermit) -> None:
    check(permit)
    thread = loop_thread(permit)

    permit.close()

    assert thread is not None
    assert not thread.is_alive()
    assert loop_thread(permit) is None


def test_close_can_be_called_twice_and_before_any_call(server: KeepAliveServer) -> None:
    unused = SyncPermit(offline_config(server.url))
    unused.close()
    unused.close()
    used = SyncPermit(offline_config(server.url))
    check(used)
    used.close()
    used.close()

    assert loop_thread(unused) is None
    assert loop_thread(used) is None


def test_a_call_after_close_starts_a_new_thread(permit: SyncPermit) -> None:
    check(permit)
    first = loop_thread(permit)
    permit.close()

    assert check(permit) is True
    second = loop_thread(permit)

    assert second is not None
    assert second is not first
    assert second.is_alive()


def test_a_with_block_gives_the_client_and_closes_it(server: KeepAliveServer) -> None:
    client = SyncPermit(offline_config(server.url))

    with client as entered:
        check(entered)
        thread = loop_thread(entered)

    assert entered is client
    assert thread is not None
    assert not thread.is_alive()


def test_a_with_block_that_raises_still_closes_the_client(
    server: KeepAliveServer,
) -> None:
    client = SyncPermit(offline_config(server.url))
    check(client)
    thread = loop_thread(client)

    def fail_in_a_with_block() -> None:
        with client:
            raise LookupError

    with pytest.raises(LookupError):
        fail_in_a_with_block()

    assert thread is not None
    assert not thread.is_alive()


def test_async_with_is_refused(server: KeepAliveServer) -> None:
    client = SyncPermit(offline_config(server.url))

    async def enter() -> None:
        # The mistake a type checker reports too: this checks what it does at runtime.
        async with client:  # type: ignore[misc]  # ty: ignore[invalid-context-manager]
            check(client)

    with pytest.raises(TypeError, match=r"use `with Permit\(\.\.\.\) as permit:`"):
        asyncio.run(enter())
    assert loop_thread(client) is None
    assert server.opened == 0


def test_close_waits_for_a_call_in_flight(permit: SyncPermit, server: KeepAliveServer) -> None:
    server.respond("/allowed", {"allow": True}, delay=0.5)
    with ThreadPoolExecutor(max_workers=1) as executor:
        in_flight = executor.submit(check, permit)
        assert server.wait_for_requests(1)
        permit.close()

        assert in_flight.result(timeout=5) is True


def wait_until_closing(client: SyncPermit, timeout: float = 5.0) -> None:
    """Wait until a close() of `client` has started stopping its thread."""
    deadline = time.monotonic() + timeout
    while client._background_loop._closing is None:
        assert time.monotonic() < deadline, "close() did not start"
        time.sleep(0.01)


def in_a_daemon_thread(function: Callable[[], object]) -> Future[object]:
    """Call `function` in a daemon thread, which cannot hold up the exit if it gets stuck."""
    outcome: Future[object] = Future()

    def call() -> None:
        try:
            outcome.set_result(function())
        except Exception as error:
            outcome.set_exception(error)

    threading.Thread(target=call, daemon=True).start()
    return outcome


def test_a_call_made_during_close_waits_for_it_then_starts_a_new_thread(
    permit: SyncPermit, server: KeepAliveServer
) -> None:
    server.respond("/allowed", {"allow": True}, delay=0.5)
    in_flight = in_a_daemon_thread(lambda: check(permit))
    assert server.wait_for_requests(1)
    first = loop_thread(permit)
    closing = in_a_daemon_thread(permit.close)
    wait_until_closing(permit)

    during_close = in_a_daemon_thread(lambda: check(permit))

    assert in_flight.result(timeout=5) is True
    assert closing.result(timeout=5) is None
    assert during_close.result(timeout=5) is True
    second = loop_thread(permit)
    assert first is not None
    assert not first.is_alive()
    assert second not in (None, first)
    assert (server.opened, server.wait_until_closed(1)) == (2, 1)


def test_a_second_close_returns_once_the_first_has_stopped_the_thread(
    permit: SyncPermit, server: KeepAliveServer
) -> None:
    server.respond("/allowed", {"allow": True}, delay=0.5)
    in_flight = in_a_daemon_thread(lambda: check(permit))
    assert server.wait_for_requests(1)
    thread = loop_thread(permit)
    first_close = in_a_daemon_thread(permit.close)
    wait_until_closing(permit)

    second_close = in_a_daemon_thread(permit.close)

    assert second_close.result(timeout=5) is None
    assert thread is not None
    assert not thread.is_alive()
    assert first_close.result(timeout=5) is None
    assert in_flight.result(timeout=5) is True
    assert loop_thread(permit) is None


def test_a_blocking_call_on_the_thread_a_close_stops_raises_instead_of_deadlocking(
    permit: SyncPermit, server: KeepAliveServer
) -> None:
    server.respond("/allowed", {"allow": True}, delay=0.5)
    in_flight = in_a_daemon_thread(lambda: check(permit))
    assert server.wait_for_requests(1)
    stopping = permit._background_loop._thread
    assert stopping is not None
    closing = in_a_daemon_thread(permit.close)
    wait_until_closing(permit)
    outcome: Future[object] = Future()

    def call() -> None:
        try:
            outcome.set_result(check(permit))
        except Exception as error:
            outcome.set_exception(error)

    stopping.loop.call_soon_threadsafe(call, context=contextvars.Context())
    error = outcome.exception(timeout=5)

    assert isinstance(error, RuntimeError)
    assert "own event loop thread" in str(error)
    assert closing.result(timeout=5) is None
    assert in_flight.result(timeout=5) is True


def test_close_closes_the_connections(permit: SyncPermit, server: KeepAliveServer) -> None:
    check(permit)

    permit.close()

    assert server.wait_until_closed(1) == 1


def test_closing_a_wait_for_sync_copy_leaves_its_client_thread_and_connection_open(
    server: KeepAliveServer,
) -> None:
    """A copy runs on its client's thread and connections, and leaves closing them to it."""
    config = offline_config(server.url)
    config.proxy_facts_via_pdp = True
    client = SyncPermit(config)
    with client.wait_for_sync() as waiting:
        assert check(waiting) is True
        thread = loop_thread(client)
        assert loop_thread(waiting) is thread
        waiting.close()
        waiting.close()

    assert thread is not None
    assert thread.is_alive()
    assert check(client) is True
    assert loop_thread(client) is thread
    assert (server.opened, server.closed) == (1, 0)

    client.close()

    assert not thread.is_alive()
    assert server.wait_until_closed(1) == 1


# --- errors and re-entrancy ------------------------------------------------------------


def test_an_error_keeps_its_type_and_traceback(permit: SyncPermit) -> None:
    with pytest.raises(ValueError, match="invalid resource string") as caught:
        permit.check("user", "read", "too:many:parts")

    frames = [
        (Path(frame.filename).name, frame.name)
        for frame in traceback.extract_tb(caught.value.__traceback__)
    ]
    assert ("enforcer.py", "_resource_from_string") in frames
    assert (Path(__file__).name, test_an_error_keeps_its_type_and_traceback.__name__) in frames
    assert loop_thread(permit) is not None


def test_a_timeout_keeps_its_traceback_and_cause(server: KeepAliveServer) -> None:
    """The error of a query that timed out reaches the caller with its traceback and cause."""
    server.respond("/allowed", {"allow": True}, delay=1.5)
    config = offline_config(server.url)
    config.pdp_timeout = 1

    with SyncPermit(config) as client, pytest.raises(PermitConnectionError) as caught:
        check(client)

    frames = [
        (Path(frame.filename).name, frame.name)
        for frame in traceback.extract_tb(caught.value.__traceback__)
    ]
    assert ("enforcer.py", "check") in frames
    assert (Path(__file__).name, test_a_timeout_keeps_its_traceback_and_cause.__name__) in frames
    timeout = caught.value.__cause__
    assert isinstance(timeout, asyncio.TimeoutError)
    assert timeout.__traceback__ is not None
    assert timeout.__cause__ is not None


def test_a_client_whose_call_raised_is_freed_by_reference_counting(server: KeepAliveServer) -> None:
    """The exception a call raised leaves no reference cycle that would hold the client."""
    client = SyncPermit(offline_config(server.url))
    with pytest.raises(ValueError, match="invalid resource string"):
        client.check("user", "read", "too:many:parts")
    freed = weakref.ref(client)
    running = client._background_loop._thread
    assert running is not None

    gc.disable()
    try:
        del client
        # On a free-threaded build, an object that another thread releases is freed by the
        # thread that created it, once that thread runs again: wake the client's thread and
        # let both threads run. Freeing the client at `del` may already have stopped or closed
        # its loop, so the wake-up is best effort and only the client being freed is checked.
        with contextlib.suppress(RuntimeError):
            running.loop.call_soon_threadsafe(lambda: None)
        deadline = time.monotonic() + 5
        while freed() is not None and time.monotonic() < deadline:
            time.sleep(0.01)
        assert freed() is None
    finally:
        gc.enable()


def test_a_client_whose_call_raised_an_api_error_is_freed_by_reference_counting(
    httpserver: HTTPServer, config: PermitConfig
) -> None:
    """The API error a call raised leaves no reference cycle that would hold the client."""
    httpserver.expect_request(f"{FACTS}/users/user-1").respond_with_data(
        "not json", status=500, content_type="application/json"
    )
    client = SyncPermit(config)
    freed = [weakref.ref(held) for held in (client, client._api_sessions)]

    # From before the raise, so that no collection can free a cycle before the check.
    gc.disable()
    try:
        with pytest.raises(PermitApiError):
            client.api.users.get("user-1")
        running = client._background_loop._thread
        assert running is not None
        del client
        # As in the test above: wake the client's thread for a free-threaded build.
        with contextlib.suppress(RuntimeError):
            running.loop.call_soon_threadsafe(lambda: None)
        deadline = time.monotonic() + 5
        while any(ref() is not None for ref in freed) and time.monotonic() < deadline:
            time.sleep(0.01)
        assert [ref() for ref in freed] == [None, None]
    finally:
        gc.enable()


def run_on_client_thread(client: SyncPermit, function: Callable[[], object]) -> Future[object]:
    """Call `function` on the client's thread, in a fresh context, as a loop callback would."""
    running = client._background_loop._thread
    assert running is not None
    outcome: Future[object] = Future()

    def call() -> None:
        try:
            outcome.set_result(function())
        except Exception as error:
            outcome.set_exception(error)

    running.loop.call_soon_threadsafe(call, context=contextvars.Context())
    return outcome


def test_a_blocking_call_on_the_client_thread_raises_instead_of_deadlocking(
    permit: SyncPermit,
) -> None:
    check(permit)

    outcome = run_on_client_thread(permit, lambda: check(permit))
    error = outcome.exception(timeout=5)

    assert isinstance(error, RuntimeError)
    assert "own event loop thread" in str(error)
    assert check(permit) is True
    # The refused call's coroutine was closed, so collecting it does not report it unawaited.
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        del outcome, error
        gc.collect()
    assert [f"{w.category.__name__}: {w.message}" for w in caught] == []


def test_close_on_the_client_thread_raises_instead_of_deadlocking(permit: SyncPermit) -> None:
    check(permit)

    outcome = run_on_client_thread(permit, permit.close)

    with pytest.raises(RuntimeError, match="own event loop thread"):
        outcome.result(timeout=5)
    assert check(permit) is True


class RecordingPermit(SyncPermit):
    """A sync client that records the thread on which its HTTP sessions are closed.

    A client wait_for_sync() makes records nothing: it closes no sessions.
    """

    closed_on: list[str]

    async def _close_sessions(self) -> None:
        await super()._close_sessions()
        if self._owns_sessions:
            self.closed_on.append(threading.current_thread().name)


def recording_client(url: str) -> RecordingPermit:
    client = RecordingPermit(offline_config(url))
    client.closed_on = []
    return client


def test_close_closes_the_sessions_once_on_the_client_thread_while_a_copy_is_alive(
    config: PermitConfig, httpserver: HTTPServer
) -> None:
    """A wait_for_sync() copy shares its client's sessions, so they are closed once."""
    httpserver.expect_request("/allowed").respond_with_json({"allow": True})
    config.proxy_facts_via_pdp = True
    client = RecordingPermit(config)
    client.closed_on = []
    with client.wait_for_sync() as waiting:
        check(waiting)
        client.close()

    assert client.closed_on == [LOOP_THREAD_NAME]


class FailingPermit(SyncPermit):
    """A sync client whose HTTP sessions fail to close."""

    async def _close_sessions(self) -> None:
        await super()._close_sessions()
        msg = "the sessions did not close"
        raise OSError(msg)


def test_close_raises_what_closing_the_sessions_raised_and_still_stops(
    server: KeepAliveServer,
) -> None:
    client = FailingPermit(offline_config(server.url))
    check(client)
    thread = loop_thread(client)

    with pytest.raises(OSError, match="the sessions did not close"):
        client.close()

    assert thread is not None
    assert not thread.is_alive()
    assert loop_thread(client) is None


def test_close_without_a_call_closes_no_sessions(server: KeepAliveServer) -> None:
    client = recording_client(server.url)

    client.close()

    assert client.closed_on == []


# --- a client that is never closed -----------------------------------------------------


def test_an_api_object_outliving_its_client_keeps_working() -> None:
    with KeepAliveServer() as server:
        server.respond("/local/role_assignments", [])
        role_assignments = SyncPermit(offline_config(server.url)).pdp_api.role_assignments
        gc.collect()

        assert role_assignments.list(user_key="u") == []
        background_loop = _background_loop_of(role_assignments)
        assert background_loop is not None
        running = background_loop._thread
        assert running is not None

        del role_assignments, background_loop
        gc.collect()
        wait_until_stopped(running.thread)
        assert not running.thread.is_alive()


@pytest.mark.parametrize("in_a_cycle", [False, True], ids=["unreferenced", "in-a-cycle"])
def test_a_client_never_closed_stops_its_thread_and_closes_its_connection_without_a_warning(
    server: KeepAliveServer, *, in_a_cycle: bool
) -> None:
    """A client never closed stops its thread and closes its connection once it is freed.

    That holds whether the client is simply unreferenced or left in a reference cycle, as an
    exception it raised can hold it, which only gc frees. Either way no warning is issued:
    the client's sessions must not be collected with it while they are open, or aiohttp
    reports them unclosed.
    """
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        client = SyncPermit(offline_config(server.url))
        check(client)
        thread = loop_thread(client)
        if in_a_cycle:
            cycle: list[object] = [client]
            cycle.append(cycle)
            del cycle
        del client
        gc.collect()
        assert thread is not None
        wait_until_stopped(thread)
        gc.collect()

    assert [f"{w.category.__name__}: {w.message}" for w in caught] == []
    assert not thread.is_alive()
    assert server.wait_until_closed(1) == 1


def run_script(script: str, timeout: float = 60) -> subprocess.CompletedProcess[str]:
    """Run `script` in a new interpreter that turns every warning into an error."""
    env = {
        name: value
        for name, value in os.environ.items()
        if name not in ("PYTHONWARNINGS", "PYTHONDEVMODE")
    }
    env["PYTHONPATH"] = str(REPO_ROOT)
    return subprocess.run(
        [
            sys.executable,
            "-W",
            "error",
            "-c",
            script,
        ],
        env=env,
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


SCRIPT_HEADER = """\
import atexit
import threading

from loguru import logger

from tests.keepalive_server import KeepAliveServer

logger.disable("permit")
server = KeepAliveServer()
server.start()


def report() -> None:
    opened = server.opened
    print("connections closed:", server.wait_until_closed(opened) == opened)
    loop_threads = [t for t in threading.enumerate() if t.name == "permit-sync-loop"]
    print("loop threads left:", len(loop_threads))


# Registered before permit is imported, so it runs after permit's own exit hook.
atexit.register(report)

from permit.sync import Permit
from tests.utils import offline_config


class Client(Permit):
    async def _close_sessions(self) -> None:
        await super()._close_sessions()
        print("sessions closed on", threading.current_thread().name)


client = Client(offline_config(server.url))
"""
AT_EXIT = "sessions closed on permit-sync-loop\nconnections closed: True\nloop threads left: 0\n"


def test_a_client_never_closed_is_closed_at_exit_without_noise() -> None:
    result = run_script(SCRIPT_HEADER + "print(client.check('user', 'read', 'document'))\n")

    assert (result.returncode, result.stderr) == (0, "")
    assert result.stdout == "True\n" + AT_EXIT


def test_a_call_in_flight_does_not_hold_up_the_exit() -> None:
    """The exit hook cancels the call, which raises a PermitConnectionError in its thread.

    The hook registered first runs last, after permit's own exit hook and ``report()``: it
    waits for the calling thread and prints what its call raised.
    """
    caller_report = """\
import atexit
import threading

caller_done = threading.Event()
caller_got: list[str] = []


def report_the_caller() -> None:
    caller_done.wait(5)
    print("the call raised:", *caller_got)


atexit.register(report_the_caller)
"""
    script = (
        caller_report
        + SCRIPT_HEADER
        + (
            "from permit.exceptions import PermitError\n"
            "server.respond('/allowed', {'allow': True}, delay=60)\n"
            "def call():\n"
            "    try:\n"
            "        client.check('user', 'read', 'document')\n"
            "    except PermitError as error:\n"
            "        caller_got.extend([type(error).__name__, str(error)])\n"
            "    finally:\n"
            "        caller_done.set()\n"
            "threading.Thread(target=call, daemon=True).start()\n"
            "print('in flight:', server.wait_for_requests(1))\n"
        )
    )
    started = time.monotonic()

    result = run_script(script, timeout=30)

    assert (result.returncode, result.stderr) == (0, "")
    in_flight, at_exit, caller = result.stdout.partition(AT_EXIT)
    assert (in_flight, at_exit) == ("in flight: True\n", AT_EXIT)
    assert caller.startswith("the call raised: PermitConnectionError ")
    assert "closed as the interpreter exits" in caller
    assert time.monotonic() - started < 30


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals")
def test_ctrl_c_while_waiting_cancels_the_call() -> None:
    script = """\
import asyncio
import concurrent.futures
import os
import signal
import sys
import threading
import time

from permit.utils.sync import SyncClass, _BackgroundLoop

started = threading.Event()
cancelled = threading.Event()
interrupted = threading.Event()


class Api(metaclass=SyncClass):
    async def wait(self) -> None:
        started.set()
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            cancelled.set()
            raise


def waits_for_the_result(frame) -> bool:
    while frame is not None:
        if frame.f_code is concurrent.futures.Future.result.__code__:
            return True
        frame = frame.f_back
    return False


def give_up(reason: str) -> None:
    # Ends the process now, so the test fails with the reason rather than at its timeout.
    print("interrupt() gave up:", reason, file=sys.stderr, flush=True)
    os._exit(1)


def interrupt() -> None:
    if not started.wait(10):
        give_up("the call's coroutine did not start within 10 s")
    # The loop thread can start the coroutine while the main thread is still submitting it,
    # before it waits.
    main_thread = threading.main_thread().ident
    deadline = time.monotonic() + 10
    while not waits_for_the_result(sys._current_frames().get(main_thread)):
        if time.monotonic() > deadline:
            give_up("the main thread did not wait in Future.result() within 10 s")
        time.sleep(0.001)
    # Python acts on a SIGINT in the main thread's bytecode, or when it interrupts a blocking
    # wait. One that arrives after the main thread's last check, but before it blocks, is
    # acted on only when the wait ends, so it is sent again until the main thread has it.
    for _ in range(10):
        os.kill(os.getpid(), signal.SIGINT)
        if interrupted.wait(1):
            return
    give_up("the main thread handled none of 10 SIGINTs, sent 1 s apart")


def on_sigint(signum, frame) -> None:
    # Only the first SIGINT raises: a second one may arrive before interrupt() sees the first
    # was handled.
    if not interrupted.is_set():
        interrupted.set()
        raise KeyboardInterrupt


# Set even in a process started with SIGINT ignored, as a shell's background job is.
signal.signal(signal.SIGINT, on_sigint)
background_loop = _BackgroundLoop()
api = Api()
background_loop.bind(api)
threading.Thread(target=interrupt).start()
try:
    api.wait()
except KeyboardInterrupt:
    print("interrupted")
print("cancelled:", cancelled.wait(10))
background_loop.close()
"""
    result = run_script(script, timeout=30)

    assert (result.returncode, result.stderr) == (0, "")
    assert result.stdout == "interrupted\ncancelled: True\n"


@pytest.mark.skipif(sys.platform == "win32", reason="os.fork")
def test_a_forked_child_starts_a_thread_of_its_own_and_closes_it() -> None:
    """The child leaves the parent's loop and connections alone, so close() cannot hang on them."""
    script = SCRIPT_HEADER + (
        "import os\n"
        "import sys\n"
        "import warnings\n"
        "print('parent:', client.check('user', 'read', 'document'), flush=True)\n"
        "# Python 3.12+ warns that forking a process that runs threads can deadlock the child.\n"
        "warnings.simplefilter('ignore', DeprecationWarning)\n"
        "pid = os.fork()\n"
        "if pid == 0:\n"
        "    # The server's thread runs in the parent only.\n"
        "    atexit.unregister(report)\n"
        "    print('child:', client.check('user', 'read', 'document'), flush=True)\n"
        "    client.close()\n"
        "    print('child:', client.check('user', 'read', 'document'), flush=True)\n"
        "    sys.exit(0)\n"
        "_, status = os.waitpid(pid, 0)\n"
        "print('child exit status:', status)\n"
    )

    result = run_script(script, timeout=30)

    assert (result.returncode, result.stderr) == (0, "")
    closed_in_the_child = "sessions closed on permit-sync-loop\n"
    assert result.stdout == (
        "parent: True\n"
        f"child: True\n{closed_in_the_child}"
        f"child: True\n{closed_in_the_child}"
        "child exit status: 0\n" + AT_EXIT
    )


@pytest.mark.skipif(sys.platform == "win32", reason="os.fork")
def test_a_child_forked_while_close_runs_starts_a_thread_of_its_own() -> None:
    """The close() the parent runs does not run in the child, so a call must not wait for it."""
    script = SCRIPT_HEADER + (
        "import os\n"
        "import sys\n"
        "import time\n"
        "import warnings\n"
        "server.respond('/allowed', {'allow': True}, delay=1)\n"
        "threading.Thread(target=client.check, args=('user', 'read', 'document')).start()\n"
        "server.wait_for_requests(1)\n"
        "closing = threading.Thread(target=client.close)\n"
        "closing.start()\n"
        "while client._background_loop._closing is None:\n"
        "    time.sleep(0.01)\n"
        "# Python 3.12+ warns that forking a process that runs threads can deadlock the child.\n"
        "warnings.simplefilter('ignore', DeprecationWarning)\n"
        "pid = os.fork()\n"
        "if pid == 0:\n"
        "    # The server's thread runs in the parent only.\n"
        "    atexit.unregister(report)\n"
        "    print('child:', client.check('user', 'read', 'document'), flush=True)\n"
        "    client.close()\n"
        "    sys.exit(0)\n"
        "_, status = os.waitpid(pid, 0)\n"
        "closing.join()\n"
        "print('child exit status:', status)\n"
    )

    result = run_script(script, timeout=30)

    assert (result.returncode, result.stderr) == (0, "")
    assert "child: True\n" in result.stdout
    assert "child exit status: 0\n" in result.stdout


# --- the background loop on its own ----------------------------------------------------

request_id: ContextVar[str] = ContextVar("request_id", default="<unset>")


class Probe(metaclass=SyncClass):
    """A blocking API object for the tests of the background loop itself."""

    async def request_id(self) -> str:
        return request_id.get()

    async def thread(self) -> threading.Thread:
        return threading.current_thread()

    async def time_out(self) -> None:
        await asyncio.sleep(0)
        raise TimeoutError from LookupError("the cause")


def blocking(method: Callable[[], object]) -> object:
    """Call a method of `Probe`, whose methods mypy sees as returning coroutines."""
    return method()


@pytest.fixture
def probe() -> Iterator[Probe]:
    background_loop = _BackgroundLoop()
    bound = Probe()
    background_loop.bind(bound)
    yield bound
    background_loop.close()


def test_close_cancels_the_tasks_a_call_left_running() -> None:
    left_running: list[asyncio.Task[None]] = []
    cancelled = threading.Event()

    async def linger() -> None:
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            cancelled.set()
            raise

    class Spawner(metaclass=SyncClass):
        async def spawn(self) -> None:
            left_running.append(asyncio.get_running_loop().create_task(linger()))
            await asyncio.sleep(0)

    background_loop = _BackgroundLoop()
    spawner = Spawner()
    background_loop.bind(spawner)
    blocking(spawner.spawn)

    background_loop.close()

    assert cancelled.is_set()
    assert left_running[0].cancelled()


def test_a_call_the_exit_hook_cancels_raises_permit_connection_error() -> None:
    """The exit hook closes the loop with ``cancel_calls=True``; the caller gets a PermitError."""
    started = threading.Event()

    class Waiter(metaclass=SyncClass):
        async def wait(self) -> None:
            started.set()
            await asyncio.sleep(60)

    background_loop = _BackgroundLoop()
    waiter = Waiter()
    background_loop.bind(waiter)
    raised: list[BaseException] = []

    def call() -> None:
        try:
            blocking(waiter.wait)
        except BaseException as error:
            raised.append(error)

    caller = threading.Thread(target=call)
    caller.start()
    assert started.wait(timeout=5)
    background_loop.close(cancel_calls=True)
    caller.join(timeout=5)

    [error] = raised
    assert isinstance(error, PermitConnectionError)
    assert "closed as the interpreter exits" in str(error)
    assert (error.__cause__, error.__context__) == (None, None)


class StartedMeanwhile(weakref.WeakSet[_BackgroundLoop]):
    """The running loops, one more of which is started as the exit hook goes through them."""

    def __init__(self) -> None:
        super().__init__()
        self.start: Callable[[], object] = lambda: None

    def __iter__(self) -> Iterator[_BackgroundLoop]:
        start, self.start = self.start, lambda: None
        for running in super().__iter__():
            yield running
            # As another thread can, such as a daemon thread making a call meanwhile.
            start()


def test_the_exit_hook_closes_the_running_clients_when_another_thread_starts_one_meanwhile(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Before Python 3.14, going through a WeakSet raises if another thread adds to it.

    The exit hook then closed no client, and Python printed the RuntimeError at exit. The
    client started meanwhile may be closed too, or not, as its thread is a daemon one.
    """
    running = StartedMeanwhile()
    monkeypatch.setattr("permit.utils.sync._running_loops", running)
    clients = [_BackgroundLoop(), _BackgroundLoop()]
    probes = [Probe(), Probe()]
    for client, probe in zip(clients, probes, strict=True):
        client.bind(probe)
    thread = call_within(probes[0].thread)
    started_meanwhile: list[object] = []
    running.start = lambda: started_meanwhile.append(call_within(probes[1].thread))

    sys.modules["permit.utils.sync"]._close_running_loops()

    assert len(started_meanwhile) == 1
    assert isinstance(thread, threading.Thread)
    assert not thread.is_alive()
    call_within(clients[1].close)


def test_a_call_whose_coroutine_raises_cancelled_error_raises_it_as_it_is(probe: Probe) -> None:
    """Only a cancellation by a close that cancels the calls becomes a PermitConnectionError."""

    class Canceller(metaclass=SyncClass):
        async def cancel_itself(self) -> None:
            await asyncio.sleep(0)
            raise asyncio.CancelledError

    background_loop = _background_loop_of(probe)
    assert background_loop is not None
    canceller = Canceller()
    background_loop.bind(canceller)

    with pytest.raises(concurrent.futures.CancelledError):
        blocking(canceller.cancel_itself)


# --- Ctrl+C as a blocking call is queued, before the caller waits for it ------------------


async def running_loop() -> asyncio.AbstractEventLoop:
    return asyncio.get_running_loop()


class CallRecord:
    """The coroutine of a blocking call, and what it went through on which thread."""

    def __init__(self) -> None:
        self.started = threading.Event()
        self.suspended = threading.Event()
        self.release = threading.Event()
        self.finished = threading.Event()
        self.raised: list[str] = []
        self.cleanup_thread = ""

    async def wait(self, *, hold_the_loop: bool) -> None:
        """Wait a minute, holding the loop thread until `release` first if `hold_the_loop`."""
        self.started.set()
        try:
            if hold_the_loop:
                self.release.wait(5)
            # Runs once this step has ended, with the coroutine waiting in the sleep.
            asyncio.get_running_loop().call_soon(self.suspended.set)
            await asyncio.sleep(60)
        except BaseException as error:
            self.raised.append(type(error).__name__)
            raise
        finally:
            self.cleanup_thread = threading.current_thread().name
            self.finished.set()


def interrupt_the_queuing(
    monkeypatch: pytest.MonkeyPatch,
    loop: asyncio.AbstractEventLoop,
    *,
    queued: bool,
    then: Callable[[], object] = lambda: None,
    error: type[BaseException] = KeyboardInterrupt,
) -> None:
    """Make the next ``call_soon_threadsafe()`` on `loop` raise `error`.

    With `queued`, it raises once it has queued the callback and `then()` has returned, as when
    Ctrl+C runs the signal handler during its write to the loop's self-pipe. Without, it raises
    before it queues anything, as Ctrl+C, or a closed loop, can.
    """
    queue = loop.call_soon_threadsafe

    def queue_then_interrupt(
        callback: Callable[..., object], *args: object, context: contextvars.Context | None = None
    ) -> asyncio.Handle:
        monkeypatch.undo()
        if queued:
            queue(callback, *args, context=context)
            then()
        raise error

    monkeypatch.setattr(loop, "call_soon_threadsafe", queue_then_interrupt)


@pytest.mark.parametrize("hold_the_loop", [False, True], ids=["suspended", "executing"])
def test_ctrl_c_after_the_loop_started_the_call_cancels_it_on_the_loop_thread(
    monkeypatch: pytest.MonkeyPatch, *, hold_the_loop: bool
) -> None:
    """The coroutine gets CancelledError where it runs, not GeneratorExit from the caller.

    The caller is interrupted while the coroutine waits in an await (`suspended`), or while
    the loop thread runs it (`executing`).
    """
    background_loop = _BackgroundLoop()
    loop = background_loop.run(running_loop())
    record = CallRecord()
    coroutine = record.wait(hold_the_loop=hold_the_loop)
    started = record.started if hold_the_loop else record.suspended
    interrupt_the_queuing(monkeypatch, loop, queued=True, then=lambda: started.wait(5))

    try:
        with pytest.raises(KeyboardInterrupt):
            background_loop.run(coroutine)
    finally:
        record.release.set()

    assert record.finished.wait(5)
    call_within(background_loop.close)
    assert record.raised == ["CancelledError"]
    assert record.cleanup_thread == LOOP_THREAD_NAME
    assert inspect.getcoroutinestate(coroutine) == inspect.CORO_CLOSED


def interrupt_the_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make the next wait for a future's result raise KeyboardInterrupt, as Ctrl+C can."""

    def interrupt(*_args: object, **_kwargs: object) -> NoReturn:
        monkeypatch.undo()
        raise KeyboardInterrupt

    monkeypatch.setattr(Future, "result", interrupt)


def interrupt_the_making_of_a_call(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make the next blocking call raise KeyboardInterrupt as it is made, as Ctrl+C can.

    It comes before anything but the caller refers to the call's coroutine.
    """

    def interrupt(*_args: object) -> NoReturn:
        monkeypatch.undo()
        raise KeyboardInterrupt

    monkeypatch.setattr("permit.utils.sync._Call.__init__", interrupt)


def test_ctrl_c_as_the_call_is_made_closes_its_coroutine(monkeypatch: pytest.MonkeyPatch) -> None:
    """The coroutine never runs: it is closed, so it is not reported as never awaited."""
    background_loop = _BackgroundLoop()
    loop = background_loop.run(running_loop())
    coroutine = running_loop()
    interrupt_the_making_of_a_call(monkeypatch)

    with pytest.raises(KeyboardInterrupt):
        background_loop.run(coroutine)

    assert inspect.getcoroutinestate(coroutine) == inspect.CORO_CLOSED
    assert background_loop.run(running_loop()) is loop
    background_loop.close()


@pytest.mark.parametrize("when", ["before-queued", "queued", "waiting"])
def test_ctrl_c_before_the_loop_starts_the_call_closes_its_coroutine_unstarted(
    monkeypatch: pytest.MonkeyPatch, when: str
) -> None:
    """The coroutine never runs: it is closed, so it is not reported as never awaited.

    The caller is interrupted as it queues the call (before or after the call is in the
    loop's queue), or as it starts waiting for it.
    """
    background_loop = _BackgroundLoop()
    loop = background_loop.run(running_loop())
    # Keeps the loop from starting the call until the caller has been interrupted.
    busy = threading.Event()
    loop.call_soon_threadsafe(busy.wait, 5)
    record = CallRecord()
    coroutine = record.wait(hold_the_loop=False)
    if when == "waiting":
        interrupt_the_wait(monkeypatch)
    else:
        interrupt_the_queuing(monkeypatch, loop, queued=when == "queued")

    try:
        with pytest.raises(KeyboardInterrupt):
            background_loop.run(coroutine)
    finally:
        busy.set()

    # Queued after the interrupted call, so it returns once the loop has dealt with that one.
    assert call_within(lambda: background_loop.run(running_loop())) is loop
    call_within(background_loop.close)
    assert not record.started.is_set()
    assert inspect.getcoroutinestate(coroutine) == inspect.CORO_CLOSED


def test_the_loop_keeps_no_call_it_has_finished_or_that_its_caller_gave_up(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """It keeps the calls it has not finished, to fail them if it fails; it lets go of the rest.

    One call's caller gives up on it, by Ctrl+C, before the loop starts it; another completes.
    """
    background_loop = _BackgroundLoop()
    loop = background_loop.run(running_loop())
    loop_thread = background_loop._thread
    assert loop_thread is not None
    busy = threading.Event()
    loop.call_soon_threadsafe(busy.wait, 5)
    interrupt_the_wait(monkeypatch)
    try:
        with pytest.raises(KeyboardInterrupt):
            background_loop.run(running_loop())
    finally:
        busy.set()

    assert background_loop.run(running_loop()) is loop
    assert loop_thread._calls == set()
    background_loop.close()


# --- a blocking call whose coroutine raises SystemExit or KeyboardInterrupt ---------------


def errors(records: list[SdkRecord]) -> list[str]:
    """The messages of the ERROR records in `records`."""
    return [record.message for record in records if record.level == "ERROR"]


class Exiter(metaclass=SyncClass):
    async def exit(self) -> None:
        await asyncio.sleep(0)
        sys.exit(3)

    async def interrupt(self) -> None:
        await asyncio.sleep(0)
        raise KeyboardInterrupt


EXIT_LOGGED = "A task or callback left running on the event loop of a Permit sync client raised"


def in_another_thread(function: Callable[[], object]) -> Future[object]:
    """Make a blocking call in a daemon thread; the future gets what it returns or raises."""
    outcome: Future[object] = Future()

    def call() -> None:
        try:
            outcome.set_result(function())
        except BaseException as error:
            outcome.set_exception(error)

    threading.Thread(target=call, daemon=True).start()
    return outcome


def result_of(outcome: Future[object], timeout: float = 5.0) -> object:
    """What the call behind `outcome` returns, failing the test if it raises or hangs.

    What the call raises is not raised here: pytest takes a KeyboardInterrupt for Ctrl+C and
    ends the session, instead of failing the test.
    """
    error = outcome.exception(timeout)
    if error is None:
        return outcome.result()
    message = f"the call raised {error!r}"
    raise AssertionError(message) from error


def exception_of(outcome: Future[object], expected: type[E], timeout: float = 5.0) -> E:
    """What the call behind `outcome` raises, failing the test unless it is an `expected`.

    The test also fails if the call hangs. As in `result_of`, nothing the call raises is
    raised here.
    """
    error = outcome.exception(timeout)
    if isinstance(error, expected):
        return error
    message = f"the call did not raise {expected.__name__}: {error!r}"
    raise AssertionError(message) from error


def call_within(function: Callable[[], object], timeout: float = 5.0) -> object:
    """Make a blocking call in another thread, failing instead of waiting forever if it hangs.

    Returns:
        What the call returns. If it raises, the test fails.
    """
    return result_of(in_another_thread(function), timeout)


def exception_within(function: Callable[[], object], expected: type[E], timeout: float = 5.0) -> E:
    """Make a blocking call in another thread that must raise an `expected` within `timeout`.

    Returns:
        What the call raises.
    """
    return exception_of(in_another_thread(function), expected, timeout)


@pytest.mark.parametrize(
    ("method", "raised"),
    [("exit", SystemExit), ("interrupt", KeyboardInterrupt)],
    ids=["SystemExit", "KeyboardInterrupt"],
)
def test_a_call_whose_coroutine_exits_raises_it_and_keeps_the_client_usable(
    sdk_records: list[SdkRecord], method: str, raised: type[BaseException]
) -> None:
    """The caller gets what the coroutine raised, and the loop thread goes on serving calls.

    asyncio raises SystemExit and KeyboardInterrupt out of the event loop. Before, that ended
    the loop thread, so the call waited forever and every later call, and close(), raised
    RuntimeError('Event loop is closed'). The exit does not stop the loop, so another call in
    flight carries on, and nothing is logged.
    """
    background_loop = _BackgroundLoop()
    exiter, probe, stray = Exiter(), Probe(), Stray()
    background_loop.bind(exiter, probe, stray)
    release = threading.Event()
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        thread = call_within(probe.thread)
        in_flight = in_another_thread(lambda: blocking(lambda: stray.wait_until(release)))
        assert stray.waiting.wait(5)
        try:
            error = exception_within(getattr(exiter, method), raised)
        finally:
            release.set()
        assert result_of(in_flight) == "released"
        assert call_within(probe.thread) is thread
        call_within(background_loop.close)
        gc.collect()

    if raised is SystemExit:
        assert error.args == (3,)
    assert isinstance(thread, threading.Thread)
    assert thread.name == LOOP_THREAD_NAME
    assert not thread.is_alive()
    assert [f"{w.category.__name__}: {w.message}" for w in caught] == []
    assert sdk_records == []


class Stray(metaclass=SyncClass):
    """Blocking calls that wait, or that leave a task running on the loop, which raises."""

    def __init__(self) -> None:
        self.waiting = threading.Event()
        self.seen: list[str] = []
        self.left: list[asyncio.Task[None]] = []

    async def wait(self) -> None:
        self.waiting.set()
        try:
            await asyncio.sleep(60)
        except BaseException as error:
            self.seen.append(f"{type(error).__name__} on {threading.current_thread().name}")
            raise

    async def wait_until(self, release: threading.Event) -> str:
        self.waiting.set()
        await asyncio.to_thread(release.wait, 5)
        return "released"

    async def leave_a_task_raising(self, error: BaseException) -> None:
        async def raise_soon() -> None:
            await asyncio.sleep(0)
            raise error

        self.left.append(asyncio.get_running_loop().create_task(raise_soon()))


@pytest.mark.parametrize(
    "error", [SystemExit(4), KeyboardInterrupt()], ids=lambda e: type(e).__name__
)
def test_a_task_left_running_that_exits_makes_the_calls_in_flight_raise_it_too(
    sdk_records: list[SdkRecord], error: BaseException
) -> None:
    """SystemExit or KeyboardInterrupt from any task on the loop makes asyncio stop it.

    Each call in flight raises at once an exception of the same type, of its own, caused by
    it, as asyncio.run() would raise it: `except Exception` does not catch it, and a SystemExit
    keeps its exit code. The loop runs on. Before, that ended the loop thread: the calls in
    flight waited forever, and every later call, and close(), raised
    RuntimeError('Event loop is closed').
    """
    background_loop = _BackgroundLoop()
    strays, probe = [Stray(), Stray()], Probe()
    background_loop.bind(*strays, probe)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        thread = call_within(probe.thread)
        in_flight = [in_another_thread(stray.wait) for stray in strays]
        assert all(stray.waiting.wait(5) for stray in strays)

        call_within(lambda: blocking(lambda: strays[0].leave_a_task_raising(error)))

        raised = [exception_of(call, type(error)) for call in in_flight]
        assert call_within(probe.thread) is thread
        call_within(background_loop.close)
        gc.collect()

    first, second = raised
    assert first is not second
    for each in raised:
        assert each is not error
        assert each.args == error.args
        assert each.__cause__ is error
        assert "left running on the event loop of a Permit sync client" in each.__notes__[0]
    assert [stray.seen for stray in strays] == [[f"CancelledError on {LOOP_THREAD_NAME}"]] * 2
    assert strays[0].left[0].exception() is error
    [message] = errors(sdk_records)
    assert message.startswith(
        f"{EXIT_LOGGED} {error!r}, which stopped the loop. Each blocking call in flight raises "
        "it too. The loop restarts.\nTraceback (most recent call last):\n"
    )
    assert ", in raise_soon\n" in message
    assert message.endswith("".join(traceback.format_exception_only(error)))
    assert isinstance(thread, threading.Thread)
    assert not thread.is_alive()
    assert [f"{w.category.__name__}: {w.message}" for w in caught] == []


def test_a_stop_in_the_loop_iteration_in_which_a_task_exits_still_stops_the_loop(
    monkeypatch: pytest.MonkeyPatch, sdk_records: list[SdkRecord]
) -> None:
    """close() stops the loop even when SystemExit comes right after the stop it asked for.

    The loop forgets a stop once SystemExit leaves it, so restarting it then would run it on
    forever, and close() would wait for its thread forever.
    """
    background_loop = _BackgroundLoop()
    probe = Probe()
    background_loop.bind(probe)
    loop = background_loop.run(running_loop())
    thread = call_within(probe.thread)
    stop = loop.stop

    def stop_then_exit() -> None:
        monkeypatch.undo()
        stop()
        raise SystemExit(5)

    monkeypatch.setattr(loop, "stop", stop_then_exit)

    call_within(background_loop.close)

    assert isinstance(thread, threading.Thread)
    assert not thread.is_alive()
    [message] = errors(sdk_records)
    assert message.startswith(
        f"{EXIT_LOGGED} SystemExit(5), which stopped the loop. No blocking call was in flight. "
        "The loop was asked to stop, and stops.\nTraceback (most recent call last):\n"
    )


LOGGING_ERROR = "--- Logging error in the Permit SDK ---\n"
END_OF_LOGGING_ERROR = "--- End of logging error ---\n"


def raised_in_flight(stray_exit: SystemExit) -> SystemExit:
    """What a call in flight raises when a task left running on its loop raises `stray_exit`.

    Also checks that the loop then serves the next call on the same thread, and closes.
    """
    background_loop = _BackgroundLoop()
    stray, probe = Stray(), Probe()
    background_loop.bind(stray, probe)
    thread = call_within(probe.thread)
    in_flight = in_another_thread(stray.wait)
    assert stray.waiting.wait(5)
    call_within(lambda: blocking(lambda: stray.leave_a_task_raising(stray_exit)))
    raised = exception_of(in_flight, SystemExit)
    assert call_within(probe.thread) is thread
    call_within(background_loop.close)
    assert isinstance(thread, threading.Thread)
    assert not thread.is_alive()
    assert stray.left[0].exception() is stray_exit
    return raised


def exit_on_errors(_message: object) -> NoReturn:
    sys.exit(2)


def fail_on_errors(_message: object) -> NoReturn:
    failure = "the sink failed"
    raise ValueError(failure)


@pytest.mark.parametrize(
    ("sink", "sink_raised"),
    [(exit_on_errors, "SystemExit: 2"), (fail_on_errors, "ValueError: the sink failed")],
    ids=["SystemExit", "ValueError"],
)
def test_a_log_sink_that_raises_on_the_line_about_an_exit_leaves_the_loop_running(
    capsys: pytest.CaptureFixture[str],
    sdk_records: list[SdkRecord],
    sink: Callable[[object], NoReturn],
    sink_raised: str,
) -> None:
    """A sink that raises as the loop logs an exit, such as one that exits on ERROR records.

    The loop logs on its own thread, outside any call, so no caller can raise what the sink
    raised: stderr gets it, as loguru reports an error of a sink. The call in flight raises
    the exit, and the loop runs on. Before, what the sink raised ended the loop thread: the
    call in flight waited forever, and every later call, and close(), raised
    RuntimeError('Event loop is closed').
    """
    stray_exit = SystemExit(4)
    sink_id = logger.add(sink, level="ERROR", filter="permit", catch=False)
    try:
        raised = raised_in_flight(stray_exit)
    finally:
        logger.remove(sink_id)

    assert raised.args == (4,)
    assert raised.__cause__ is stray_exit
    [message] = errors(sdk_records)
    assert message.startswith(f"{EXIT_LOGGED} SystemExit(4), which stopped the loop.")
    report = capsys.readouterr().err
    assert report.startswith(f"{LOGGING_ERROR}Traceback (most recent call last):\n")
    assert "\nSystemExit: 4\n\nDuring handling of the above exception" in report
    assert report.endswith(f"\n{sink_raised}\n{END_OF_LOGGING_ERROR}")


def test_a_line_about_an_exit_that_fails_to_log_is_redacted_on_stderr(
    capsys: pytest.CaptureFixture[str], sdk_records: list[SdkRecord]
) -> None:
    """What logging raised goes to stderr redacted, as a log line is: the exit may hold one."""
    secret = f"permit_key_{uuid4().hex}"
    sink_id = logger.add(exit_on_errors, level="ERROR", filter="permit")
    try:
        with sdk_logger.redacting(secret):
            raised = raised_in_flight(SystemExit(f"bad key {secret} for https://user:pw@host/x"))
    finally:
        logger.remove(sink_id)

    assert raised.code == f"bad key {secret} for https://user:pw@host/x"
    [message] = errors(sdk_records)
    report = capsys.readouterr().err
    assert "SystemExit: bad key [REDACTED] for https://[REDACTED]@host/x\n" in report
    assert secret not in report + message
    assert "user:pw@" not in report + message


class Unprintable:
    """An exit code whose repr() raises, as does its str(), which falls back on repr()."""

    def __repr__(self) -> str:
        failure = "no repr"
        raise ValueError(failure)


def test_an_exit_with_a_code_repr_cannot_show_still_reaches_the_calls_in_flight(
    capsys: pytest.CaptureFixture[str], sdk_records: list[SdkRecord]
) -> None:
    """The call in flight raises the exit, though its repr() raises.

    The log line, which shows the exit's repr(), cannot be built, so stderr gets the error.
    Before, that error ended the loop thread; and the note on the caller's exception, which
    showed that repr() too, raised in the callback that ends the call, so the call waited
    forever.
    """
    code = Unprintable()
    stray_exit = SystemExit(code)

    raised = raised_in_flight(stray_exit)

    assert raised.args[0] is code
    assert raised.__cause__ is stray_exit
    assert errors(sdk_records) == []
    assert capsys.readouterr().err.endswith(f"\nValueError: no repr\n{END_OF_LOGGING_ERROR}")


def test_an_exit_whose_code_was_set_after_it_was_made_keeps_that_code_in_the_calls_in_flight(
    sdk_records: list[SdkRecord],
) -> None:
    """asyncio.run() raises the exit itself, which ends the process with the `code` it has.

    Each call in flight raises a new one with that code too, though its arguments differ.
    """
    stray_exit = SystemExit(1)
    stray_exit.code = 7

    raised = raised_in_flight(stray_exit)

    assert raised.code == 7
    assert raised.args == (1,)
    assert raised.__cause__ is stray_exit
    [message] = errors(sdk_records)
    assert message.startswith(f"{EXIT_LOGGED} SystemExit(1), which stopped the loop.")


def exit_in_a_row(loop: asyncio.AbstractEventLoop, times: int) -> threading.Event:
    """Make a callback on `loop` raise SystemExit `times` times in a row.

    Returns:
        An event set as the last one raises.
    """
    last = threading.Event()

    def exit_again(left: int) -> None:
        if left > 1:
            loop.call_soon(exit_again, left - 1)
        else:
            last.set()
        raise SystemExit(left)

    loop.call_soon_threadsafe(exit_again, times)
    return last


def test_exits_in_a_row_are_logged_in_full_once_then_as_a_count(
    sdk_records: list[SdkRecord],
) -> None:
    """The first exit is logged with its traceback; the ones right after it, as a count.

    So a task or callback that keeps raising does not flood the log.
    """
    background_loop = _BackgroundLoop()
    probe = Probe()
    background_loop.bind(probe)
    loop = background_loop.run(running_loop())
    thread = call_within(probe.thread)

    assert exit_in_a_row(loop, 8).wait(5)
    assert call_within(probe.thread) is thread
    call_within(background_loop.close)

    first, count = errors(sdk_records)
    assert first.startswith(
        f"{EXIT_LOGGED} SystemExit(8), which stopped the loop. No blocking call was in flight. "
        "The loop restarts.\nTraceback (most recent call last):\n"
    )
    assert ", in exit_again\n" in first
    assert count == (
        f"{EXIT_LOGGED} SystemExit or KeyboardInterrupt 7 more times since the last message "
        "about it."
    )


def test_a_callback_that_keeps_exiting_slows_down_the_restarts_and_the_log(
    monkeypatch: pytest.MonkeyPatch, sdk_records: list[SdkRecord]
) -> None:
    """After `_FAST_RESTARTS` exits in a row, the loop waits before each restart.

    So the callback does not keep a CPU busy. The log gets a count once per interval at most.
    """
    delay = interval = 0.1
    monkeypatch.setattr("permit.utils.sync._RESTART_DELAY", delay)
    monkeypatch.setattr("permit.utils.sync._EXIT_LOG_INTERVAL", interval)
    background_loop = _BackgroundLoop()
    probe = Probe()
    background_loop.bind(probe)
    loop = background_loop.run(running_loop())
    thread = call_within(probe.thread)
    raises: list[float] = []
    calm = threading.Event()

    def keep_exiting() -> None:
        raises.append(time.monotonic())
        if not calm.is_set():
            loop.call_soon(keep_exiting)
        raise SystemExit(1)

    started = time.monotonic()
    loop.call_soon_threadsafe(keep_exiting)
    time.sleep(0.5)
    calm.set()
    assert call_within(probe.thread) is thread
    seconds = time.monotonic() - started
    storm_raises, storm_lines = len(raises), errors(sdk_records)
    call_within(background_loop.close)

    # Each exit after the first _FAST_RESTARTS + 1 comes after a wait of `delay` at least.
    assert _FAST_RESTARTS < storm_raises <= _FAST_RESTARTS + 1 + seconds / delay
    assert storm_lines[0].startswith(f"{EXIT_LOGGED} SystemExit(1), which stopped the loop.")
    assert 1 < len(storm_lines) <= 1 + seconds / interval
    count = (
        f"{re.escape(EXIT_LOGGED)} SystemExit or KeyboardInterrupt (once more|[0-9]+ more times) "
        "since the last message about it\\."
    )
    assert [line for line in storm_lines[1:] if not re.fullmatch(count, line)] == []


@pytest.fixture
def restart_waits() -> Iterator[list[float]]:
    """The seconds each loop thread waits before a restart, recorded instead of waited.

    Patched apart from the test's `monkeypatch`, which a patched call may undo.
    """
    waits: list[float] = []
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("permit.utils.sync.time", types.SimpleNamespace(sleep=waits.append))
        yield waits


def test_only_the_exits_after_fast_restarts_in_a_row_wait_before_the_restart(
    restart_waits: list[float],
) -> None:
    """The first `_FAST_RESTARTS` exits in a row restart the loop at once, each later one waits.

    A call that completes starts a new count.
    """
    background_loop = _BackgroundLoop()
    probe = Probe()
    background_loop.bind(probe)
    loop = background_loop.run(running_loop())

    assert exit_in_a_row(loop, _FAST_RESTARTS).wait(5)
    # Completes once the loop has restarted after the last exit.
    call_within(probe.thread)
    at_once = restart_waits[:]
    assert exit_in_a_row(loop, _FAST_RESTARTS + 2).wait(5)
    call_within(probe.thread)
    call_within(background_loop.close)

    assert at_once == []
    assert restart_waits == [_RESTART_DELAY] * 2


def test_a_call_that_an_exit_cancels_does_not_start_a_new_count(
    restart_waits: list[float],
) -> None:
    """So the calls in flight during exits in a row do not keep the loop restarting at once."""
    background_loop = _BackgroundLoop()
    stray, probe = Stray(), Probe()
    background_loop.bind(stray, probe)
    loop = background_loop.run(running_loop())
    in_flight = in_another_thread(stray.wait)
    assert stray.waiting.wait(5)

    assert exit_in_a_row(loop, _FAST_RESTARTS + 1).wait(5)
    exception_of(in_flight, SystemExit)
    call_within(probe.thread)
    call_within(background_loop.close)

    assert restart_waits == [_RESTART_DELAY]


def test_an_exit_once_the_loop_was_asked_to_stop_does_not_wait(
    monkeypatch: pytest.MonkeyPatch, restart_waits: list[float]
) -> None:
    """The loop stops instead of restarting, so close() does not wait `_RESTART_DELAY` first."""
    background_loop = _BackgroundLoop()
    probe = Probe()
    background_loop.bind(probe)
    loop = background_loop.run(running_loop())
    thread = call_within(probe.thread)
    assert exit_in_a_row(loop, _FAST_RESTARTS).wait(5)
    stop = loop.stop

    def stop_then_exit() -> None:
        monkeypatch.undo()
        stop()
        raise SystemExit(5)

    monkeypatch.setattr(loop, "stop", stop_then_exit)
    call_within(background_loop.close)

    assert isinstance(thread, threading.Thread)
    assert not thread.is_alive()
    assert restart_waits == []


@pytest.mark.parametrize("interval", [0.1, 60.0], ids=["after an interval", "at close"])
def test_a_log_sink_that_raises_on_a_count_of_exits_leaves_the_loop_running(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    sdk_records: list[SdkRecord],
    interval: float,
) -> None:
    """What the sink raised goes to stderr, as for the full line, and the loop goes on.

    The loop logs a count once an interval is over, or as it stops for good. What the sink
    raises then is no exit of a task or callback: as one, it would cancel the calls in flight
    and be logged as an exit; raised as the loop stops for good, it would end its thread.
    """
    monkeypatch.setattr("permit.utils.sync._EXIT_LOG_INTERVAL", interval)
    sink_id = logger.add(exit_on_errors, level="ERROR", filter="permit")
    background_loop = _BackgroundLoop()
    probe = Probe()
    background_loop.bind(probe)
    try:
        loop = background_loop.run(running_loop())
        thread = call_within(probe.thread)
        assert exit_in_a_row(loop, 3).wait(5)
        assert call_within(probe.thread) is thread
        deadline = time.monotonic() + 5
        while interval < 1 and len(errors(sdk_records)) < 2 and time.monotonic() < deadline:
            time.sleep(0.01)
        call_within(background_loop.close)
    finally:
        logger.remove(sink_id)

    assert isinstance(thread, threading.Thread)
    assert not thread.is_alive()
    first, count = errors(sdk_records)
    assert first.startswith(f"{EXIT_LOGGED} SystemExit(3), which stopped the loop.")
    assert count == (
        f"{EXIT_LOGGED} SystemExit or KeyboardInterrupt 2 more times since the last message "
        "about it."
    )
    report = capsys.readouterr().err
    assert report.count(LOGGING_ERROR) == 2
    assert report.endswith(f"\nSystemExit: 2\n{END_OF_LOGGING_ERROR}")


def test_an_exit_as_the_loop_settles_does_not_cut_the_settling_short(
    monkeypatch: pytest.MonkeyPatch, sdk_records: list[SdkRecord]
) -> None:
    """An exit after the stop that close() asks for is handled as one before it.

    So the loop still settles: it cancels the tasks left running, and its thread ends without
    an error. Before, the exit ended the thread before the loop settled, with those tasks
    never finished, and Python warned that `_LoopThread._settle` was never awaited.
    """
    background_loop = _BackgroundLoop()
    probe = Probe()
    background_loop.bind(probe)
    loop = background_loop.run(running_loop())
    thread = call_within(probe.thread)
    left = asyncio.run_coroutine_threadsafe(asyncio.sleep(60), loop)
    loop_thread = background_loop._thread
    assert loop_thread is not None
    stop = loop_thread._stop

    def exit_as_the_loop_settles() -> NoReturn:
        raise SystemExit(7)

    def stop_then_exit() -> None:
        stop()
        # In the next iteration of the loop, the first one that settles it.
        loop.call_soon(exit_as_the_loop_settles)

    monkeypatch.setattr(loop_thread, "_stop", stop_then_exit)

    call_within(background_loop.close)

    assert isinstance(thread, threading.Thread)
    assert not thread.is_alive()
    assert left.cancelled()
    [message] = errors(sdk_records)
    assert message.startswith(
        f"{EXIT_LOGGED} SystemExit(7), which stopped the loop. No blocking call was in flight. "
        "The loop was asked to stop, and stops.\nTraceback (most recent call last):\n"
    )


# --- Ctrl+C during close() ---------------------------------------------------------------


def interrupt_as_the_lock_is_released(
    monkeypatch: pytest.MonkeyPatch, background_loop: _BackgroundLoop
) -> None:
    """Make the next ``with`` block on the lock of `background_loop` raise KeyboardInterrupt.

    It raises as the block ends, once the lock is released, as Ctrl+C can: Python runs the
    signal handler when the call that releases the lock returns.
    """
    lock = background_loop._lock

    class InterruptedAtExit:
        def __enter__(self) -> bool:
            return lock.__enter__()

        def __exit__(self, *_exc_info: object) -> None:
            lock.release()
            monkeypatch.undo()
            raise KeyboardInterrupt

    monkeypatch.setattr(background_loop, "_lock", InterruptedAtExit())


def test_ctrl_c_as_close_releases_its_lock_leaves_the_client_usable_and_stops_the_thread(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A later call starts a new thread, and a later close() returns, instead of waiting forever.

    Ctrl+C comes once close() has taken the thread to stop, as it releases its lock. Before,
    the client then stayed closing for good, and the thread close() took ran on.
    """
    background_loop = _BackgroundLoop()
    probe = Probe()
    background_loop.bind(probe)
    thread = call_within(probe.thread)
    interrupt_as_the_lock_is_released(monkeypatch, background_loop)

    with pytest.raises(KeyboardInterrupt):
        background_loop.close()

    assert call_within(probe.thread) is not thread
    call_within(background_loop.close)
    assert isinstance(thread, threading.Thread)
    thread.join(5)
    assert not thread.is_alive()


class WatchedCondition(threading.Condition):
    """The condition the calls and close()s waiting for a close() wait on, watched by a test."""

    def __init__(self, lock: threading.Lock, *, interrupt_the_wake_up: bool) -> None:
        super().__init__(lock)
        self.waiting = threading.Event()
        self._interrupt_the_wake_up = interrupt_the_wake_up

    def wait(self, timeout: float | None = None) -> bool:
        self.waiting.set()
        return super().wait(timeout)

    def notify_all(self) -> None:
        if self._interrupt_the_wake_up:
            self._interrupt_the_wake_up = False
            raise KeyboardInterrupt
        super().notify_all()


@pytest.mark.parametrize(
    "as_it_wakes_them", [False, True], ids=["before_it_lets_them_go_on", "as_it_wakes_them"]
)
def test_ctrl_c_as_close_ends_leaves_no_call_or_close_waiting_for_it(
    monkeypatch: pytest.MonkeyPatch, *, as_it_wakes_them: bool
) -> None:
    """A call made during close(), a later call and a later close() each go on.

    Ctrl+C comes once close() has stopped the thread, before it lets the calls and close()s
    that wait for it go on, or as it wakes them. Before, the client stayed closing for good,
    or the calls already waiting were never woken: either way, they waited forever.
    """
    background_loop = _BackgroundLoop()
    stray, probe = Stray(), Probe()
    background_loop.bind(stray, probe)
    thread = call_within(probe.thread)
    closed = WatchedCondition(background_loop._lock, interrupt_the_wake_up=as_it_wakes_them)
    monkeypatch.setattr(background_loop, "_closed", closed)
    if not as_it_wakes_them:

        def end_close_interrupted(_loop_thread: _LoopThread) -> NoReturn:
            # Once: the close()s that follow end as usual.
            del vars(background_loop)["_end_close"]
            raise KeyboardInterrupt

        vars(background_loop)["_end_close"] = end_close_interrupted
    release = threading.Event()
    in_flight = in_another_thread(lambda: blocking(lambda: stray.wait_until(release)))
    assert stray.waiting.wait(5)
    closing = in_another_thread(background_loop.close)
    deadline = time.monotonic() + 5
    while background_loop._closing is None:
        assert time.monotonic() < deadline, "close() did not start"
        time.sleep(0.01)

    during_close = in_another_thread(probe.thread)
    assert closed.waiting.wait(5)
    release.set()

    assert isinstance(closing.exception(5), KeyboardInterrupt)
    assert in_flight.result(5) == "released"
    new_thread = during_close.result(5)
    assert new_thread is not thread
    assert call_within(probe.thread) is new_thread
    call_within(background_loop.close)
    assert isinstance(thread, threading.Thread)
    assert not thread.is_alive()


def test_a_close_that_ends_late_leaves_a_later_close_to_be_waited_for(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A close() that has stopped its thread, but not yet ended, cannot end a later close().

    A call that finds the thread stopped goes on, and a second close() takes the thread it
    starts. A third close() then still waits for the second to stop that thread.
    """
    background_loop = _BackgroundLoop()
    stray, probe = Stray(), Probe()
    background_loop.bind(stray, probe)
    first_thread = call_within(probe.thread)
    closed = WatchedCondition(background_loop._lock, interrupt_the_wake_up=False)
    monkeypatch.setattr(background_loop, "_closed", closed)
    end_close = background_loop._end_close
    end_first_close = threading.Event()

    def end_close_late(loop_thread: _LoopThread) -> None:
        del vars(background_loop)["_end_close"]
        assert end_first_close.wait(5)
        end_close(loop_thread)

    vars(background_loop)["_end_close"] = end_close_late
    first_close = in_another_thread(background_loop.close)
    assert isinstance(first_thread, threading.Thread)
    first_thread.join(5)
    second_thread = call_within(probe.thread)
    release = threading.Event()
    in_flight = in_another_thread(lambda: blocking(lambda: stray.wait_until(release)))
    assert stray.waiting.wait(5)
    second_close = in_another_thread(background_loop.close)
    deadline = time.monotonic() + 5
    while background_loop._closing is None:
        assert time.monotonic() < deadline, "close() did not start"
        time.sleep(0.01)
    end_first_close.set()
    assert first_close.result(5) is None

    third_close = in_another_thread(background_loop.close)
    assert closed.waiting.wait(5)
    release.set()

    assert third_close.result(5) is None
    assert isinstance(second_thread, threading.Thread)
    assert not second_thread.is_alive()
    assert second_close.result(5) is None
    assert in_flight.result(5) == "released"


@pytest.mark.parametrize("error", [KeyboardInterrupt, RuntimeError], ids=lambda e: e.__name__)
def test_a_close_that_fails_to_queue_its_work_leaves_no_coroutine_never_awaited(
    monkeypatch: pytest.MonkeyPatch, error: type[BaseException]
) -> None:
    """close() raises what queuing raised, as Ctrl+C or a closed loop makes it, and still stops.

    Before, it left the coroutine that waits for the calls and closes the sessions unawaited,
    which Python reports with a RuntimeWarning once the coroutine is collected.
    """
    background_loop = _BackgroundLoop()
    probe = Probe()
    background_loop.bind(probe)
    loop = background_loop.run(running_loop())
    thread = call_within(probe.thread)
    interrupt_the_queuing(monkeypatch, loop, queued=False, error=error)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        with pytest.raises(error):
            background_loop.close()
        gc.collect()

    assert isinstance(thread, threading.Thread)
    assert not thread.is_alive()
    assert call_within(probe.thread) is not thread
    call_within(background_loop.close)
    assert [f"{w.category.__name__}: {w.message}" for w in caught] == []


def test_ctrl_c_as_close_makes_its_work_leaves_no_coroutine_never_awaited(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """close() raises KeyboardInterrupt, closes the coroutine of its work unstarted, and stops.

    Ctrl+C comes before the call that carries that work to the loop exists.
    """
    background_loop = _BackgroundLoop()
    probe = Probe()
    background_loop.bind(probe)
    thread = call_within(probe.thread)
    interrupt_the_making_of_a_call(monkeypatch)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        with pytest.raises(KeyboardInterrupt):
            background_loop.close()
        gc.collect()

    assert isinstance(thread, threading.Thread)
    assert not thread.is_alive()
    assert call_within(probe.thread) is not thread
    call_within(background_loop.close)
    assert [f"{w.category.__name__}: {w.message}" for w in caught] == []


class Lingerer(metaclass=SyncClass):
    """Leaves a task on the loop that, once cancelled, ends only after `release` is set."""

    def __init__(self) -> None:
        self.cancelled = threading.Event()
        self.release = threading.Event()
        self.ended = threading.Event()
        self.left: list[asyncio.Task[None]] = []

    async def leave_a_task(self) -> None:
        async def linger() -> None:
            try:
                await asyncio.sleep(60)
            except asyncio.CancelledError:
                self.cancelled.set()
                await asyncio.to_thread(self.release.wait, 5)
                self.ended.set()
                raise

        self.left.append(asyncio.get_running_loop().create_task(linger()))


def test_ctrl_c_as_close_joins_the_thread_lets_the_loop_finish_stopping(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The thread stops on its own, once the task left on the loop has ended.

    Ctrl+C comes while close() joins the thread, which waits for that task as it stops. close()
    then makes sure the thread stops, which must not cut that wait short.
    """
    background_loop = _BackgroundLoop()
    lingerer, probe = Lingerer(), Probe()
    background_loop.bind(lingerer, probe)
    loop = background_loop.run(running_loop())
    thread = call_within(probe.thread)
    call_within(lingerer.leave_a_task)

    def interrupt_once_stopping(*_args: object, **_kwargs: object) -> NoReturn:
        monkeypatch.undo()
        assert lingerer.cancelled.wait(5)
        raise KeyboardInterrupt

    monkeypatch.setattr(threading.Thread, "join", interrupt_once_stopping)

    try:
        with pytest.raises(KeyboardInterrupt):
            background_loop.close()
        # Set once the loop has run what close() queued for it as it was interrupted.
        handled = threading.Event()
        loop.call_soon_threadsafe(handled.set)
        assert handled.wait(5)
    finally:
        lingerer.release.set()

    assert isinstance(thread, threading.Thread)
    thread.join(5)
    assert lingerer.ended.is_set()
    assert not thread.is_alive()


class Stopper(metaclass=SyncClass):
    async def stop_the_loop(self) -> str:
        asyncio.get_running_loop().stop()
        await asyncio.sleep(0)
        return "stopped"


def test_a_loop_stop_from_a_call_leaves_the_loop_running() -> None:
    """The loop restarts at once: only close(), or the client being collected, ends it.

    Before, the loop thread ended, so every later call, and close(), raised
    RuntimeError('Event loop is closed').
    """
    background_loop = _BackgroundLoop()
    stopper, probe = Stopper(), Probe()
    background_loop.bind(stopper, probe)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        thread = call_within(probe.thread)
        assert call_within(stopper.stop_the_loop) == "stopped"
        assert call_within(probe.thread) is thread
        call_within(background_loop.close)
        gc.collect()

    assert isinstance(thread, threading.Thread)
    assert not thread.is_alive()
    assert [f"{w.category.__name__}: {w.message}" for w in caught] == []


def make_the_loop_fail(
    monkeypatch: pytest.MonkeyPatch, loop: asyncio.AbstractEventLoop
) -> tuple[OSError, list[threading.ExceptHookArgs]]:
    """Make `loop` fail as it runs again after a stop, as a failing selector would make it.

    Its run_forever() raises OSError, which ends its thread. The report of a thread that ends
    on an error is kept from pytest, which would fail the test on it.

    Returns:
        The OSError, and the list the reports of the threads that end on an error go to.
    """
    failure = OSError("the selector failed")

    def fail() -> NoReturn:
        raise failure

    monkeypatch.setattr(loop, "run_forever", fail)
    reports: list[threading.ExceptHookArgs] = []
    monkeypatch.setattr(threading, "excepthook", reports.append)
    return failure, reports


def collect_the_failed_loop(failure: OSError, reports: list[threading.ExceptHookArgs]) -> None:
    """Collect the failed loop, and the tasks left pending on it, now rather than in a later test.

    Python logs each such task as destroyed while pending. The failure's traceback and its
    report hold the frames of the loop's thread, which hold the loop.
    """
    reports.clear()
    failure.__traceback__ = None
    gc.collect()


def tell_when_queued(
    monkeypatch: pytest.MonkeyPatch, loop: asyncio.AbstractEventLoop
) -> threading.Event:
    """An event set once ``call_soon_threadsafe()`` on `loop` has next queued a callback."""
    queue = loop.call_soon_threadsafe
    queued = threading.Event()

    def queue_and_tell(
        callback: Callable[..., object], *args: object, context: contextvars.Context | None = None
    ) -> asyncio.Handle:
        handle = queue(callback, *args, context=context)
        queued.set()
        return handle

    monkeypatch.setattr(loop, "call_soon_threadsafe", queue_and_tell)
    return queued


def test_close_of_a_client_whose_loop_failed_returns_and_the_next_call_starts_a_new_thread(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The thread has ended and the loop is closed: close() has nothing left to do, and returns.

    Before, it raised RuntimeError('Event loop is closed'), twice over, as a `with` block's exit
    then did, and the exit hook logged it.
    """
    background_loop = _BackgroundLoop()
    probe = Probe()
    background_loop.bind(probe)
    loop = background_loop.run(running_loop())
    thread = call_within(probe.thread)
    failure, reports = make_the_loop_fail(monkeypatch, loop)
    loop.call_soon_threadsafe(loop.stop)
    assert isinstance(thread, threading.Thread)
    thread.join(5)
    assert not thread.is_alive()

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        assert call_within(background_loop.close) is None
        new_thread = call_within(probe.thread)
        call_within(background_loop.close)
        gc.collect()

    assert new_thread is not thread
    assert [report.exc_value for report in reports] == [failure]
    assert [f"{w.category.__name__}: {w.message}" for w in caught] == []
    collect_the_failed_loop(failure, reports)


def test_a_client_whose_loop_failed_and_that_is_never_closed_is_collected_quietly(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Collecting it asks the loop to stop, which has nothing left to do, and must not raise."""
    background_loop = _BackgroundLoop()
    probe = Probe()
    background_loop.bind(probe)
    loop = background_loop.run(running_loop())
    thread = call_within(probe.thread)
    failure, reports = make_the_loop_fail(monkeypatch, loop)
    loop.call_soon_threadsafe(loop.stop)
    assert isinstance(thread, threading.Thread)
    thread.join(5)
    collected = weakref.ref(background_loop)
    unraisable: list[Any] = []
    monkeypatch.setattr(sys, "unraisablehook", unraisable.append)

    del background_loop, probe
    gc.collect()

    assert collected() is None
    assert [repr(each.exc_value) for each in unraisable] == []
    collect_the_failed_loop(failure, reports)


LOOP_FAILED = "The event loop of a Permit sync client failed on the error above"


def test_a_loop_that_fails_fails_the_calls_in_flight_and_queued(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Each raises a RuntimeError caused by what failed the loop. Before, each waited forever.

    The queued call's coroutine, which never started, is closed. The calls that follow, until
    the client is closed, raise a RuntimeError caused by it too, and leave nothing behind.
    """
    background_loop = _BackgroundLoop()
    stray, probe = Stray(), Probe()
    background_loop.bind(stray, probe)
    loop = background_loop.run(running_loop())
    loop_thread = background_loop._thread
    assert loop_thread is not None
    in_flight = in_another_thread(stray.wait)
    assert stray.waiting.wait(5)
    held, stop = threading.Event(), threading.Event()

    def hold_then_stop() -> None:
        held.set()
        stop.wait(5)
        loop.stop()

    loop.call_soon_threadsafe(hold_then_stop)
    assert held.wait(5)
    failure, reports = make_the_loop_fail(monkeypatch, loop)
    queued = tell_when_queued(monkeypatch, loop)
    queued_call = in_another_thread(probe.thread)
    assert queued.wait(5)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        stop.set()
        errors = [in_flight.exception(5), queued_call.exception(5)]
        loop_thread.thread.join(5)
        thread_ended = not loop_thread.thread.is_alive()
        refused = in_another_thread(probe.thread).exception(5)
        calls_left = len(loop_thread._calls)
        call_within(background_loop.close)
        assert call_within(probe.thread) is not loop_thread.thread
        call_within(background_loop.close)
        failed = [
            (type(error), getattr(error, "__cause__", None) is failure, str(error))
            for error in errors
        ]
        distinct = errors[0] is not errors[1]
        refused_with = (type(refused), getattr(refused, "__cause__", None) is failure)
        refused_saying = str(refused)
        reported = [report.exc_value is failure for report in reports]
        # The errors' tracebacks hold the callers' frames, which hold the calls and their tasks.
        del errors, in_flight, queued_call, refused, loop_thread
        collect_the_failed_loop(failure, reports)

    assert [(raised, caused) for raised, caused, _ in failed] == [(RuntimeError, True)] * 2
    assert all(text.startswith(LOOP_FAILED) for *_, text in failed)
    assert distinct
    assert refused_with == (RuntimeError, True)
    assert refused_saying.startswith("The event loop of this Permit sync client stopped")
    assert calls_left == 0
    assert thread_ended
    assert reported == [True]
    assert [f"{w.category.__name__}: {w.message}" for w in caught] == []


def test_a_call_on_a_client_whose_loop_failed_says_to_close_it_and_create_a_new_one(
    permit: SyncPermit, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The call raises a RuntimeError, as before, now caused by what failed the loop.

    Before, it raised RuntimeError('Event loop is closed'), which said neither what had
    happened nor what to do. The message holds nothing of the client's or of the call's.
    """
    loop = permit._background_loop.run(running_loop())
    thread = loop_thread(permit)
    assert thread is not None
    failure, reports = make_the_loop_fail(monkeypatch, loop)
    loop.call_soon_threadsafe(loop.stop)
    thread.join(5)
    assert not thread.is_alive()

    error = in_another_thread(lambda: check(permit)).exception(5)

    assert isinstance(error, RuntimeError)
    assert type(error) is RuntimeError
    assert str(error) == (
        "The event loop of this Permit sync client stopped because of the error above, so the "
        "client can make no more calls. Close it and create a new client."
    )
    assert error.__cause__ is failure
    assert error.__suppress_context__
    assert [report.exc_value for report in reports] == [failure]
    # The error's traceback holds the caller's frames.
    del error
    collect_the_failed_loop(failure, reports)


def test_a_call_that_finds_the_failing_loop_closed_waits_to_say_what_failed_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The loop's thread closes the loop before it records the failure: the call waits for it."""
    background_loop = _BackgroundLoop()
    probe = Probe()
    background_loop.bind(probe)
    loop = background_loop.run(running_loop())
    failure, reports = make_the_loop_fail(monkeypatch, loop)
    close_loop, queue = loop.close, loop.call_soon_threadsafe
    closed, go_on, refused = threading.Event(), threading.Event(), threading.Event()

    def close_then_hold() -> None:
        close_loop()
        closed.set()
        go_on.wait(5)

    def queue_or_tell(
        callback: Callable[..., object], *args: object, context: contextvars.Context | None = None
    ) -> asyncio.Handle:
        try:
            return queue(callback, *args, context=context)
        except RuntimeError:
            refused.set()
            raise

    monkeypatch.setattr(loop, "close", close_then_hold)
    monkeypatch.setattr(loop, "call_soon_threadsafe", queue_or_tell)
    loop.call_soon_threadsafe(loop.stop)
    assert closed.wait(5)
    call = in_another_thread(probe.thread)
    assert refused.wait(5)
    go_on.set()

    error = call.exception(5)
    assert isinstance(error, RuntimeError)
    assert error.__cause__ is failure
    assert str(error).startswith("The event loop of this Permit sync client stopped")
    call_within(background_loop.close)
    assert [report.exc_value for report in reports] == [failure]
    # The error's traceback holds the caller's frames.
    del error, call
    collect_the_failed_loop(failure, reports)


def test_a_loop_that_fails_as_close_waits_for_its_calls_fails_that_close_too(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """close() raises the RuntimeError caused by what failed the loop, once its thread has ended.

    Before, it waited forever.
    """
    background_loop = _BackgroundLoop()
    stray, probe = Stray(), Probe()
    background_loop.bind(stray, probe)
    loop = background_loop.run(running_loop())
    thread = call_within(probe.thread)
    in_flight = in_another_thread(stray.wait)
    assert stray.waiting.wait(5)
    queued = tell_when_queued(monkeypatch, loop)
    closing = in_another_thread(background_loop.close)
    assert queued.wait(5)
    # Set in a loop iteration after the one that starts close()'s work, once that has started.
    started = threading.Event()
    loop.call_soon_threadsafe(loop.call_soon, started.set)
    assert started.wait(5)

    failure, reports = make_the_loop_fail(monkeypatch, loop)
    loop.call_soon_threadsafe(loop.stop)

    error = closing.exception(5)
    assert isinstance(error, RuntimeError)
    assert error.__cause__ is failure
    assert str(error).startswith(LOOP_FAILED)
    assert isinstance(thread, threading.Thread)
    assert not thread.is_alive()
    assert isinstance(in_flight.exception(5), RuntimeError)
    assert [report.exc_value for report in reports] == [failure]
    assert call_within(probe.thread) is not thread
    call_within(background_loop.close)
    # The errors' tracebacks hold the callers' frames, which hold the calls and their tasks.
    del error, closing, in_flight
    collect_the_failed_loop(failure, reports)


def test_a_session_close_handed_to_the_loop_as_it_stops_still_closes_the_session(
    server: KeepAliveServer,
) -> None:
    """The loop cancels that close as it settles; shutting down its async generators closes it."""
    loop_thread = _LoopThread()
    sessions = LoopSessions(ssl_context=None)

    async def open_a_connection(through: LoopSessions) -> None:
        session = await through.current()
        async with session.post(f"{server.url}/allowed") as response:
            await response.read()

    opening = open_a_connection(sessions)
    asyncio.run_coroutine_threadsafe(opening, loop_thread.loop).result(timeout=5)
    del opening
    stopped, release = threading.Event(), threading.Event()

    def stop_and_hold() -> None:
        # The loop leaves run_forever() once this callback returns, as close() makes it.
        loop_thread._stop()
        stopped.set()
        release.wait(timeout=5)

    loop_thread.loop.call_soon_threadsafe(stop_and_hold)
    assert stopped.wait(timeout=5)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        # Collecting the sessions hands the close of the open one to the stopping loop.
        del sessions
        release.set()
        loop_thread.thread.join(timeout=5)
        gc.collect()

    assert not loop_thread.thread.is_alive()
    assert loop_thread.loop.is_closed()
    assert server.wait_until_closed(1) == 1
    assert [f"{w.category.__name__}: {w.message}" for w in caught] == []


def test_an_object_bound_to_no_client_runs_each_call_in_a_loop_of_its_own() -> None:
    unbound = Probe()

    first, second = blocking(unbound.thread), blocking(unbound.thread)

    assert first is threading.current_thread()
    assert second is threading.current_thread()


def test_a_timeout_error_keeps_its_traceback_and_cause(probe: Probe) -> None:
    """On Python 3.11 and 3.12, asyncio would hand the caller a bare copy of the TimeoutError."""
    with pytest.raises(asyncio.TimeoutError) as caught:
        blocking(probe.time_out)

    frames = [
        (Path(frame.filename).name, frame.name)
        for frame in traceback.extract_tb(caught.value.__traceback__)
    ]
    assert (Path(__file__).name, Probe.time_out.__name__) in frames
    assert (
        Path(__file__).name,
        test_a_timeout_error_keeps_its_traceback_and_cause.__name__,
    ) in frames
    assert isinstance(caught.value.__cause__, LookupError)


def test_the_caller_context_reaches_the_call(probe: Probe) -> None:
    token = request_id.set("r-1")
    try:
        inside = blocking(probe.request_id)
    finally:
        request_id.reset(token)

    assert inside == "r-1"
    assert blocking(probe.request_id) == "<unset>"


# --- connection reuse ------------------------------------------------------------------


def test_sequential_calls_reuse_one_connection(permit: SyncPermit, server: KeepAliveServer) -> None:
    for _ in range(20):
        check(permit)

    assert (server.opened, server.closed) == (1, 0)


def test_concurrent_threads_open_at_most_one_connection_each(
    permit: SyncPermit, server: KeepAliveServer
) -> None:
    threads = 8
    all_started = threading.Barrier(threads)

    def caller(_: int) -> None:
        all_started.wait(timeout=10)
        for _call in range(10):
            check(permit)

    with ThreadPoolExecutor(max_workers=threads) as executor:
        list(executor.map(caller, range(threads)))

    assert len(server.requests) == threads * 10
    assert server.opened <= threads


def test_a_check_is_sent_again_when_the_server_closes_its_connection_on_it() -> None:
    """A check that goes out on a kept connection just as the server closes it gets an answer.

    The server answers one request per connection, then closes the connection when the next
    one arrives, as a server whose idle timer fires just then does.
    """
    with KeepAliveServer(answers_per_connection=1) as server:
        client = SyncPermit(offline_config(server.url))
        try:
            allowed = [check(client) for _ in range(3)]
        finally:
            close_within(client)

    assert allowed == [True] * 3
    assert (len(server.requests), server.opened) == (5, 3)


def test_a_check_after_the_server_closed_the_idle_connection_opens_a_new_one() -> None:
    """The background loop runs between calls, so it reads the server's close at once."""
    with KeepAliveServer(idle_timeout=0.1) as server:
        client = SyncPermit(offline_config(server.url))
        try:
            first = check(client)
            assert server.wait_until_closed(1) == 1
            second = check(client)
        finally:
            close_within(client)

    assert (first, second) == (True, True)
    assert (len(server.requests), server.opened) == (2, 2)


def test_an_api_write_after_a_5xx_answer_goes_out_on_a_new_connection() -> None:
    """The server closes the connection of its 500, unanswered, when the next request arrives.

    As uvicorn may close it after an error answer, without ``Connection: close``.
    """
    with KeepAliveServer(answers_per_connection=1) as server:
        server.respond(f"{FACTS}/users/alice", {"detail": "boom"}, status=500)
        server.respond(f"{FACTS}/users", user_payload("alice"))
        client = SyncPermit(offline_config(server.url))
        try:
            with pytest.raises(PermitApiError) as raised:
                client.api.users.update("alice", {"attributes": {"plan": "pro"}})
            created = client.api.users.create({"key": "alice"})
        finally:
            close_within(client)

    assert raised.value.status_code == 500
    assert created.key == "alice"
    assert [request.method for request in server.requests] == ["PATCH", "POST"]
    assert server.opened == 2


def test_a_check_after_a_5xx_answer_is_sent_once_on_a_new_connection() -> None:
    with KeepAliveServer(answers_per_connection=1) as server:
        server.respond("/allowed/bulk", {"detail": "boom"}, status=500)
        client = SyncPermit(offline_config(server.url))
        try:
            with pytest.raises(PermitConnectionError, match="500"):
                client.bulk_check([{"user": "user", "action": "read", "resource": "document"}])
            allowed = check(client)
        finally:
            close_within(client)

    assert allowed
    assert [request.path for request in server.requests] == ["/allowed/bulk", "/allowed"]
    assert server.opened == 2
