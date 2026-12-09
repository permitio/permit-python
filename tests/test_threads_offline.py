"""Offline tests of tests/threads.py, which the threaded blocking-client tests run on.

A stuck call is a call that waits on an event the test sets only at teardown.
"""

import threading
import time
from collections.abc import Callable, Iterator

import pytest

from tests.threads import close_all, run_in_threads

THREADS = 10
# Short, so that waiting for a stuck call takes little time; every other call returns in
# far less.
TIMEOUT_S = 0.2


@pytest.fixture
def release() -> Iterator[threading.Event]:
    """The event stuck calls wait on, set at teardown so that no thread outlives its test."""
    event = threading.Event()
    yield event
    event.set()


def returns(value: int, after_s: float = 0.0) -> Callable[[], int]:
    def call() -> int:
        time.sleep(after_s)
        return value

    return call


def raises(error: BaseException) -> Callable[[], int]:
    def call() -> int:
        raise error

    return call


def fails(message: str) -> Callable[[], int]:
    """A call that fails as a test does, with an error that is not an Exception."""

    def call() -> int:
        pytest.fail(message)

    return call


def stuck(release: threading.Event) -> Callable[[], int]:
    def call() -> int:
        release.wait()
        return -1

    return call


class Client:
    """A client whose close() counts its calls, then raises ``error`` or waits on ``hold``."""

    def __init__(self, hold: threading.Event | None = None, error: Exception | None = None) -> None:
        self.hold = hold
        self.error = error
        self.closed = 0

    def close(self) -> None:
        self.closed += 1
        if self.error is not None:
            raise self.error
        if self.hold is not None:
            self.hold.wait()


def test_the_results_come_back_in_the_order_of_the_calls() -> None:
    # The later a call is in the list, the sooner it returns.
    calls = [returns(index, after_s=0.01 * (THREADS - index)) for index in range(THREADS)]

    assert run_in_threads(calls, TIMEOUT_S) == list(range(THREADS))


def test_the_one_error_is_raised_as_it_is() -> None:
    error = ValueError("only")

    with pytest.raises(ValueError, match="only") as caught:
        run_in_threads([returns(0), raises(error), returns(2)], TIMEOUT_S)

    assert caught.value is error


def test_every_error_is_named_when_several_calls_raise() -> None:
    first = ValueError("first")
    calls = [raises(first), returns(1), raises(KeyError("second")), fails("no")]

    with pytest.raises(AssertionError) as caught:
        run_in_threads(calls, TIMEOUT_S)

    assert str(caught.value) == (
        "3 of 4 threads raised:\n"
        "  call 0: ValueError: first\n"
        "  call 2: KeyError: 'second'\n"
        "  call 3: Failed: no"
    )
    assert caught.value.__cause__ is first


def test_an_error_and_a_stuck_call_are_both_reported(release: threading.Event) -> None:
    first = ValueError("first")

    with pytest.raises(AssertionError) as caught:
        run_in_threads([raises(first), returns(1), stuck(release)], TIMEOUT_S)

    assert str(caught.value) == (
        f"1 of 3 threads raised and 1 did not return within {TIMEOUT_S}s:\n"
        "  call 0: ValueError: first"
    )
    assert caught.value.__cause__ is first


def test_stuck_calls_alone_raise_timeout_error(release: threading.Event) -> None:
    with pytest.raises(TimeoutError) as caught:
        run_in_threads([returns(0), stuck(release), stuck(release)], TIMEOUT_S)

    assert str(caught.value) == f"2 of 3 threads did not return within {TIMEOUT_S}s"


def test_close_all_closes_every_client_once() -> None:
    clients = [Client() for _ in range(THREADS)]

    close_all(clients, TIMEOUT_S)

    assert [client.closed for client in clients] == [1] * THREADS


def test_stuck_closes_fail_within_one_timeout_however_many_clients(
    release: threading.Event,
) -> None:
    """The clients share one deadline, so ten stuck closes fail after one timeout, not ten."""
    clients = [Client(hold=release) for _ in range(THREADS)]

    started = time.monotonic()
    with pytest.raises(TimeoutError) as caught:
        close_all(clients, TIMEOUT_S)
    elapsed = time.monotonic() - started

    assert str(caught.value) == f"{THREADS} of {THREADS} threads did not return within {TIMEOUT_S}s"
    assert elapsed < THREADS * TIMEOUT_S / 2


def test_an_error_a_close_raises_reaches_the_caller() -> None:
    error = RuntimeError("cannot close")
    clients = [Client(), Client(error=error), Client()]

    with pytest.raises(RuntimeError, match="cannot close") as caught:
        close_all(clients, TIMEOUT_S)

    assert caught.value is error
    assert [client.closed for client in clients] == [1, 1, 1]
