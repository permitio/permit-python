"""Run blocking calls on threads of their own, all within one time limit.

tests/test_sync_client.py calls the blocking client from many threads with these helpers;
tests/test_threads_offline.py checks them without a network.
"""

import threading
from collections.abc import Callable, Iterable
from concurrent.futures import Future, wait
from typing import Protocol, TypeVar

T = TypeVar("T")


class SupportsClose(Protocol):
    """A client whose close() returns once the client is closed."""

    def close(self) -> None: ...


def run_in_threads(calls: list[Callable[[], T]], timeout_s: float) -> list[T]:
    """Run each call on a thread of its own, all at once, and return what each returned.

    It waits for every thread, for ``timeout_s`` in all, so that each one has cleaned up before
    the caller closes its clients. The threads are daemons, unlike a ThreadPoolExecutor's,
    which the interpreter waits for at exit, so a stuck one cannot hold up the end of the
    test session either.

    Raises:
        BaseException: The error of the one call that raised, as it is, when every other
            call returned.
        AssertionError: When more than one call raised, or one raised and another has not
            returned. It names each call that raised, by its place in ``calls``, with its
            error, and says how many have not returned; the first error is its cause.
        TimeoutError: When no call raised but at least one has not returned.
    """
    futures: list[Future[T]] = [Future() for _ in calls]

    def run(work: Callable[[], T], future: Future[T]) -> None:
        try:
            future.set_result(work())
        # BaseException: a pytest failure, such as pytest.raises() not raising, is not an Exception.
        except BaseException as error:
            future.set_exception(error)

    for work, future in zip(calls, futures, strict=True):
        threading.Thread(target=run, args=(work, future), daemon=True).start()
    _, pending = wait(futures, timeout=timeout_s)
    errors = [
        (index, error)
        for index, future in enumerate(futures)
        if future.done() and (error := future.exception()) is not None
    ]
    if len(errors) == 1 and not pending:
        raise errors[0][1]
    if errors:
        summary = f"{len(errors)} of {len(futures)} threads raised"
        if pending:
            summary += f" and {len(pending)} did not return within {timeout_s}s"
        lines = [f"  call {index}: {type(error).__name__}: {error}" for index, error in errors]
        msg = "\n".join([f"{summary}:", *lines])
        raise AssertionError(msg) from errors[0][1]
    if pending:
        msg = f"{len(pending)} of {len(futures)} threads did not return within {timeout_s}s"
        raise TimeoutError(msg)
    return [future.result() for future in futures]


def close_all(clients: Iterable[SupportsClose], timeout_s: float) -> None:
    """Close every client at once, each on a thread of its own, within ``timeout_s`` in all.

    A client's close() waits for the calls in flight on it, so one that does not return
    means a call is stuck. The closes share one deadline, so a stuck call fails the test
    after ``timeout_s``, however many clients there are. An error a close() raises is raised
    here, as `run_in_threads` raises it.
    """
    run_in_threads([client.close for client in clients], timeout_s)
