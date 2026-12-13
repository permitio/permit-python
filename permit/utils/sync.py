import asyncio
import atexit
import concurrent.futures
import contextlib
import functools
import inspect
import os
import sys
import threading
import time
import traceback
import warnings
import weakref
from collections.abc import Awaitable, Callable, Coroutine
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar
from functools import wraps
from types import FrameType, FunctionType
from typing import (
    Any,
    Generic,
    NamedTuple,
    TypeGuard,
    TypeVar,
    cast,
)

from typing_extensions import ParamSpec

from permit.exceptions import PermitConnectionError
from permit.utils.sdk_logger import Message, redact_url_userinfo, sdk_logger

P = ParamSpec("P")
T = TypeVar("T")

CloseSessions = Callable[[], Coroutine[Any, Any, None]]
"""A coroutine function that closes the HTTP sessions of a sync client."""

SYNC_WRAPPER_MARKER = "__permit_sync_wrapper__"
"""Attribute set on every wrapper produced by `async_to_sync`.

It marks a callable as "already converted", which makes the conversion done by
`SyncClass` idempotent and keeps `iscoroutine_func` from walking
into the coroutine function such a wrapper consumes.
"""


class _CallSite(NamedTuple):
    """A line of code that a warning is attributed to, as `warnings.warn` records a frame."""

    filename: str
    lineno: int
    module_globals: dict[str, Any]

    def __repr__(self) -> str:
        # Without the calling module's globals, which may hold a secret, such as an API key
        # or a URL with a password: a traceback that prints each frame's values shows this.
        return f"_CallSite(filename={self.filename!r}, lineno={self.lineno!r})"

    @classmethod
    def from_frame(cls, frame: FrameType | None) -> "_CallSite":
        """The line `frame` is running, or, with no frame, the place `warnings.warn` blames then.

        There is no frame when C code makes the call directly, as it does an atexit hook or a
        function started with `_thread.start_new_thread`.
        """
        if frame is None:
            return cls("<sys>", 0, sys.__dict__)
        return cls(frame.f_code.co_filename, frame.f_lineno, frame.f_globals)

    def warn(self, message: str, category: type[Warning]) -> None:
        """Issue a warning attributed to this line, exactly as `warnings.warn` would from its frame.

        The module name and the once-per-line registry come from the calling module, as
        `warnings.warn` takes them, so filters that match on the module (such as Python's
        default `default::DeprecationWarning:__main__`) and the `default` action behave the same.
        Like `warnings.warn`, it does not pass the module's globals on: from Python 3.12, with
        them `warn_explicit` asks the module's loader for the source line, which issues a second
        warning for a script's `__main__` and raises for code run by `exec` or `runpy`.

        Args:
            message: The warning's text.
            category: The warning's class.
        """
        warnings.warn_explicit(
            message,
            category,
            self.filename,
            self.lineno,
            module=self.module_globals.get("__name__", "<string>"),
            registry=self.module_globals.setdefault("__warningregistry__", {}),
        )


def creation_site(instance: object) -> _CallSite:
    """The line that created ``instance``, for a warning that its ``__init__`` issues.

    Call it from an ``__init__`` of one of ``instance``'s classes. It returns the line of the
    first frame outside the ``__init__`` methods of those classes: the line that called the
    class, past the ``super().__init__()`` calls between, such as the blocking client's.

    Args:
        instance: The object being created.

    Returns:
        The line that created it, which a warning can be attributed to with ``warn()``.
    """
    inits = {
        init.__code__
        for cls in type(instance).__mro__
        if isinstance(init := vars(cls).get("__init__"), FunctionType)
    }
    here = inspect.currentframe()
    frame = here.f_back if here is not None else None
    try:
        while frame is not None and frame.f_code in inits:
            frame = frame.f_back
        return _CallSite.from_frame(frame)
    finally:
        # This frame, held in its own local, is a reference cycle that keeps the frames above
        # it, and the instance in theirs, alive until the cycle collector runs.
        del here, frame


_in_blocking_call: ContextVar[bool] = ContextVar("permit_in_blocking_call", default=False)
"""True in the context of a coroutine that a blocking call runs.

The converted methods that coroutine calls hand back their coroutines for it to await,
rather than block.
"""


def _run_in_new_event_loop(coroutine: Coroutine[Any, Any, T]) -> T:
    token = _in_blocking_call.set(True)
    try:
        return asyncio.run(coroutine)
    finally:
        _in_blocking_call.reset(token)


def _run_blocking(coroutine: Coroutine[Any, Any, T]) -> T:
    """Run `coroutine` to completion for a blocking call, with `_in_blocking_call` set.

    It is set for the coroutine even when it runs in another thread.
    """
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        in_running_loop = False
    else:
        in_running_loop = True
    # Outside the `except` block, or every exception the coroutine raises would carry the
    # RuntimeError of this check as its context.
    if not in_running_loop:
        return _run_in_new_event_loop(coroutine)

    # This thread already drives a running event loop, which cannot be reused:
    # `loop.run_until_complete()` refuses to re-enter it and scheduling onto it
    # from here would deadlock, since we have to block until the result is in.
    # A dedicated thread with an event loop of its own is the only way out.
    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="permit-sync") as executor:
        return executor.submit(_run_in_new_event_loop, coroutine).result()


def run_coroutine_sync(coroutine: Coroutine[Any, Any, T]) -> T:
    """Run `coroutine` to completion and return its result.

    Args:
        coroutine: The coroutine to run.

    Returns:
        Whatever the coroutine returns.
    """
    return _run_blocking(coroutine)


_CALL_ON_LOOP_THREAD = (
    "A blocking call of permit.sync.Permit was made on the client's own event loop thread "
    "({thread}), where it would wait for itself forever. Make the call from another thread, "
    "or await the async client, permit.Permit."
)
_CLOSE_ON_LOOP_THREAD = (
    "permit.sync.Permit.close() was called on the client's own event loop thread ({thread}), "
    "which close() stops and joins. Call it from another thread."
)

_LOOP_FAILED = (
    "The event loop of a Permit sync client failed on the error above, which ended its thread, "
    "before this blocking call completed: the server may or may not have received the "
    "request. The client can make no more calls: close it and create a new client."
)

_LOOP_STOPPED = (
    "The event loop of this Permit sync client stopped because of the error above, so the "
    "client can make no more calls. Close it and create a new client."
)

_CLOSE_CHECK_INTERVAL = 0.1
"""How often, in seconds, a call or close() waiting for another thread's close() checks its thread.

That close() wakes them as it ends, unless an interrupt, such as KeyboardInterrupt, cuts it
short first: then the thread having stopped tells them it is done.
"""

_BACKGROUND_LOOP_ATTRIBUTE = "_permit_background_loop"
"""The attribute through which an object of a `SyncClass` class reaches its client's loop.

`_BackgroundLoop.bind` sets it. A blocking method of an object without it runs its coroutine
in an event loop of its own, as every blocking call did before the sync client had a
background loop.
"""


class _Raised(NamedTuple):
    """The exception a blocking call's coroutine raised, carried to the caller as a result.

    The caller raises it once it has dropped its own references to it, outside any `except`
    block: the exception's traceback then holds no reference cycle, and it gets no other
    exception as its context.
    """

    error: BaseException


class _Call(Generic[T]):
    """A coroutine for the loop's thread, and its future: a blocking call, or a close()'s work.

    The coroutine belongs to whichever thread claims it first. The loop's thread claims it to
    start it. The calling thread claims it when it gives up on the call, which a
    KeyboardInterrupt can make it do at any point, even while it queues the call. So the
    calling thread closes the coroutine only when the loop has not started it and never will;
    otherwise it cancels the coroutine's task, and the coroutine gets a CancelledError on the
    loop's thread, where it runs.
    """

    def __init__(self, coroutine: Coroutine[Any, Any, T]) -> None:
        self.coroutine = coroutine
        self.future: concurrent.futures.Future[T | _Raised] = concurrent.futures.Future()
        self._claimed = threading.Lock()
        # What stopped the loop with the call in flight, if that is why it was cancelled. Read
        # and written on the loop's thread only.
        self.stopped_by: SystemExit | KeyboardInterrupt | None = None

    def claim(self) -> bool:
        """Claim the coroutine; True for the first thread that asks, False for the other."""
        return self._claimed.acquire(blocking=False)

    def follow(self, task: "asyncio.Task[T | _Raised]") -> None:
        """Link the future to `task`, which runs the coroutine. Called on the loop's thread.

        The task's outcome becomes the future's, as it is. Cancelling the future cancels the
        task, on the loop's thread.
        """
        loop = task.get_loop()

        def cancel_task(future: concurrent.futures.Future[T | _Raised]) -> None:
            if future.cancelled():
                loop.call_soon_threadsafe(task.cancel)

        task.add_done_callback(self._finish)
        self.future.add_done_callback(cancel_task)

    def _finish(self, task: "asyncio.Task[T | _Raised]") -> None:
        if task.cancelled():
            if self.stopped_by is None:
                self.future.cancel()
            elif self.future.set_running_or_notify_cancel():
                self.future.set_result(_Raised(_exit_for_caller(self.stopped_by)))
        elif self.future.set_running_or_notify_cancel():
            error = task.exception()
            if error is None:
                self.future.set_result(task.result())
            else:
                self.future.set_exception(error)

    def give_up(self) -> None:
        """Stop the call, for a caller that no longer waits for it; a no-op once it is done."""
        if self.claim():
            self.coroutine.close()
        else:
            self.future.cancel()


_EXIT_LOG_INTERVAL = 1.0
"""The least time, in seconds, between two log lines about the exits that stop a loop.

An exit is a SystemExit or KeyboardInterrupt from a task or callback on the event loop of a
sync client, which stops the loop.
"""

_FAST_RESTARTS = 10
"""How many exits in a row, with no blocking call completing in between, a loop restarts at once.

After that, it waits `_RESTART_DELAY` seconds before each restart, so that a task or callback
that keeps raising does not keep a CPU busy.
"""

_RESTART_DELAY = 1.0
"""How long, in seconds, a loop waits before a restart once `_FAST_RESTARTS` is reached."""


class _ExitLog:
    """Logs the exits that stop a loop without flooding the log.

    An exit that comes after `_EXIT_LOG_INTERVAL` seconds without one is logged in full, with
    its traceback. The ones that follow it are counted, and the count logged once per interval
    at most. Used on the loop's thread only. It never raises: what logging raises goes to
    stderr.
    """

    def __init__(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop
        self._counted = 0
        # Set while a line logged less than an interval ago keeps the next exits to a count.
        self._interval: asyncio.TimerHandle | None = None

    def add(self, error: SystemExit | KeyboardInterrupt, *, calls: int, stopping: bool) -> None:
        """Log `error`, or count it if an interval that started with a line is not over.

        Args:
            error: What a task or callback on the loop raised.
            calls: How many blocking calls were in flight; each raises the exit too.
            stopping: Whether the loop was asked to stop, so that it does not restart.
        """
        if self._interval is not None:
            self._counted += 1
            return
        self._log(lambda: _exit_message(error, calls=calls, stopping=stopping))
        self._interval = self._loop.call_later(_EXIT_LOG_INTERVAL, self._end_interval)

    def _end_interval(self) -> None:
        self._interval = None
        if self._counted:
            self._log_count()
            self._interval = self._loop.call_later(_EXIT_LOG_INTERVAL, self._end_interval)

    def close(self) -> None:
        """Log the count of the exits not logged yet, as the loop stops for good."""
        if self._interval is not None:
            self._interval.cancel()
            self._interval = None
        if self._counted:
            self._log_count()

    def _log_count(self) -> None:
        counted, self._counted = self._counted, 0
        times = "once more" if counted == 1 else f"{counted} more times"
        self._log(
            "A task or callback left running on the event loop of a Permit sync client raised "
            f"SystemExit or KeyboardInterrupt {times} since the last message about it."
        )

    @staticmethod
    def _log(message: Message) -> None:
        """Log `message` at ERROR; if logging raises, write what it raised to stderr instead.

        A sink that calls sys.exit() on an ERROR record raises, for one. Raised here, on the
        loop's thread and outside any call, it would end the thread, and the calls in flight
        would wait forever. loguru writes the errors of a sink to stderr itself, but not
        SystemExit or KeyboardInterrupt, nor what a sink added with catch=False raises.
        """
        try:
            sdk_logger.error(message)
        except BaseException as failure:  # noqa: BLE001 - written to stderr below
            if sys.stderr:
                report = "".join(traceback.format_exception(failure))
                # Redacted as a log line is: an exit's arguments may hold a secret.
                report = redact_url_userinfo(sdk_logger.scrub(report))
                # As loguru does: a failing stderr leaves nowhere to report it.
                with contextlib.suppress(OSError):
                    sys.stderr.write(
                        "--- Logging error in the Permit SDK ---\n"
                        f"{report}--- End of logging error ---\n"
                    )


class _LoopThread:
    """An event loop that runs in a daemon thread until it is shut down.

    It tracks the tasks it runs for blocking calls, so that a shutdown can wait for them, or
    cancel them. A SystemExit or KeyboardInterrupt from any other task or callback on the loop,
    such as a task a call left running, makes asyncio stop the loop: the calls in flight then
    raise it too, and the loop runs on for the next ones. So it does after a `loop.stop()`
    from code a call runs: only a shutdown ends it.
    """

    def __init__(self) -> None:
        self.loop = asyncio.new_event_loop()
        # Set, before any call is cancelled, by a close() that cancels the calls in flight.
        self.calls_cancelled = False
        # Read and written on the loop's thread only.
        self._tasks: dict[asyncio.Task[Any], _Call[Any]] = {}
        self._stopping: asyncio.Task[None] | None = None
        self._stop_asked = False
        self._exit_log = _ExitLog(self.loop)
        # The exits that stopped the loop since a blocking call last completed.
        self._exits_in_a_row = 0
        # The calls handed to the loop that it has not finished. Changed from any thread.
        self._calls: set[_Call[Any]] = set()
        # What failed the loop, if anything did: written on the loop's thread before `_served`
        # is set, read once it is.
        self.failure: BaseException | None = None
        self._served = threading.Event()
        self.thread = threading.Thread(target=self._run, name="permit-sync-loop", daemon=True)
        self.thread.start()

    def _serve(self) -> None:
        try:
            self._run_until_stopped()
            self._run_through_exits(self.loop.create_task(self._settle()))
            self._run_through_exits(self.loop.create_task(self.loop.shutdown_asyncgens()))
            self._exit_log.close()
        finally:
            self.loop.close()

    def _run_through_exits(self, work: "asyncio.Task[None]") -> None:
        """Run the stopped loop until `work` is done, handling each exit that stops it meanwhile.

        An exit is handled as one before the stop, rather than ending the thread with `work`
        not done. Each run gets further: the handles the raising one left queued run first.
        """
        while not work.done():
            try:
                self.loop.run_until_complete(work)
            except (KeyboardInterrupt, SystemExit) as error:
                self._exited(error)

    def _run_until_stopped(self) -> None:
        """Run the loop until `_stop` stops it, restarting it after any other stop.

        After `_FAST_RESTARTS` exits in a row with no blocking call completing in between, each
        restart waits `_RESTART_DELAY` seconds first.
        """
        while True:
            try:
                self.loop.run_forever()
            except (KeyboardInterrupt, SystemExit) as error:
                self._exited(error)
                self._exits_in_a_row += 1
                if self._exits_in_a_row > _FAST_RESTARTS and not self._stop_asked:
                    time.sleep(_RESTART_DELAY)
            # Not the loop's own state: it forgets a stop asked for in an iteration that raised.
            if self._stop_asked:
                return

    def _exited(self, error: SystemExit | KeyboardInterrupt) -> None:
        """Cancel the calls in flight, which then raise `error` too, and log it."""
        self._cancel_calls(error)
        self._exit_log.add(error, calls=len(self._tasks), stopping=self._stop_asked)

    def _stop(self) -> None:
        self._stop_asked = True
        self.loop.stop()

    def _cancel_calls(self, stopped_by: SystemExit | KeyboardInterrupt) -> None:
        for task, call in self._tasks.items():
            call.stopped_by = stopped_by
            task.cancel()

    async def _settle(self) -> None:
        """Finish the tasks still on the stopped loop: tracked ones run, any other is cancelled.

        Another task may be one that a call left running, or the close of an HTTP session
        that a finalizer handed to the loop as it stopped; shutting down the loop's async
        generators next closes any session such a close left open.
        """
        current = asyncio.current_task()
        while others := asyncio.all_tasks() - {current}:
            for task in others - self._tasks.keys():
                task.cancel()
            await asyncio.wait(others)

    async def _track(self, call: _Call[T]) -> T | _Raised:
        """Await the coroutine of `call` as a tracked task.

        The task runs in a copy of the context of the thread that submitted it, as
        `call_soon_threadsafe` documents, and `_in_blocking_call` is set in that copy.

        Returns:
            What the coroutine returns, or the exception it raises, SystemExit and
                KeyboardInterrupt included, as a `_Raised`. A cancellation, of the task or
                from the coroutine, is raised.
        """
        # Never None: this coroutine only ever runs as a task.
        task = cast("asyncio.Task[Any]", asyncio.current_task())
        self._tasks[task] = call
        try:
            _in_blocking_call.set(True)
            return await call.coroutine
        except Exception as error:  # noqa: BLE001 - the blocking caller raises it
            return _Raised(error)
        except (KeyboardInterrupt, SystemExit) as error:
            # asyncio would raise these out of the loop, which would end its thread and leave
            # the call waiting forever. The blocking caller raises them, in its own thread.
            return _Raised(error)
        finally:
            del self._tasks[task]
            # An exception the coroutine raised keeps this frame in its traceback, and the
            # task, like the call's future, keeps the exception: without this, they form a
            # cycle that holds the coroutine's objects until the cyclic garbage collector runs.
            del task, call

    def submit(self, call: _Call[Any]) -> None:
        """Queue `call` to start on the loop as a tracked task, unless its caller gives up first.

        Args:
            call: The blocking call to start.

        Raises:
            RuntimeError: If the loop is closed. A loop that calls can still reach is closed only
                by a failure, as close() takes its thread from them first: the error then says
                to close the client and create a new one, and is caused by that failure.
        """
        try:
            self._hand_over(self._start, call)
        except RuntimeError:
            if not self.loop.is_closed():
                raise
            # The loop's thread closes the loop, then records what failed it.
            self._served.wait()
            if self.failure is None:
                raise
            raise RuntimeError(_LOOP_STOPPED) from self.failure

    def _hand_over(self, start: Callable[[_Call[Any]], None], call: _Call[Any]) -> None:
        """Queue `start(call)` on the loop, keeping `call` to fail if the loop fails first."""
        self._calls.add(call)
        try:
            self.loop.call_soon_threadsafe(start, call)
        except BaseException:
            self._calls.discard(call)
            raise

    def _start(self, call: _Call[T]) -> None:
        if call.claim():
            tracked = self._track(call)
            task = self.loop.create_task(tracked)
            task.add_done_callback(self._call_done)
            # Before follow()'s callback, which lets the caller go on.
            task.add_done_callback(lambda _: self._calls.discard(call))
            call.follow(task)
        else:
            self._calls.discard(call)

    def _call_done(self, task: "asyncio.Task[Any]") -> None:
        if not task.cancelled():
            self._exits_in_a_row = 0

    def _start_untracked(self, call: _Call[None]) -> None:
        if call.claim():
            task = self.loop.create_task(call.coroutine)
            task.add_done_callback(lambda _: self._calls.discard(call))
            call.follow(task)
        else:
            self._calls.discard(call)

    def _run(self) -> None:
        """Serve the loop in its thread; if the loop fails, fail the calls it has not finished.

        The loop fails when it raises an error of its own, rather than a task or callback on
        it, as a failing selector makes it. The thread then ends on that error, which it
        reports as any thread does.
        """
        try:
            self._serve()
        except BaseException as error:
            self.failure = error
            self._fail_calls(error)
            raise
        finally:
            self._served.set()

    def _fail_calls(self, error: BaseException) -> None:
        """Fail each call the loop has not finished, as `error` failed the loop and closed it.

        A call it never started has its coroutine closed. Each call raises a RuntimeError of
        its own, caused by `error`.
        """
        while self._calls:
            call = self._calls.pop()
            if call.claim():
                call.coroutine.close()
            if call.future.set_running_or_notify_cancel():
                failed = RuntimeError(_LOOP_FAILED)
                failed.__cause__ = error
                call.future.set_exception(failed)

    async def drain(self, *, cancel: bool) -> None:
        """Wait until no tracked task is left, cancelling each one first when `cancel` is True."""
        current = asyncio.current_task()
        while pending := self._tasks.keys() - {current}:
            if cancel:
                for task in pending:
                    task.cancel()
            await asyncio.wait(pending)

    async def _drain_and_close(
        self, close_sessions: CloseSessions | None, *, cancel_calls: bool
    ) -> None:
        await self.drain(cancel=cancel_calls)
        if close_sessions is not None:
            await close_sessions()

    def close(self, close_sessions: CloseSessions | None, *, cancel_calls: bool) -> None:
        """Wait for (or cancel) the tracked tasks, run `close_sessions`, then stop and join.

        A loop that failed is closed, and its thread has ended: then this only joins it.

        Args:
            close_sessions: The coroutine function that closes the sessions opened on this
                loop, if any.
            cancel_calls: Cancel the blocking calls in flight instead of waiting for them, as
                the exit hook does. Each such call raises a PermitConnectionError that
                says the client was closed as the interpreter exits.
        """
        if cancel_calls:
            self.calls_cancelled = True
        if self.loop.is_closed():
            self.thread.join()
            return
        drained: Coroutine[Any, Any, None] | None = None
        call: _Call[None] | None = None
        try:
            drained = self._drain_and_close(close_sessions, cancel_calls=cancel_calls)
            call = _Call(drained)
            # Untracked, unlike a blocking call: it is what waits for those, and a task that
            # stops the loop by raising SystemExit or KeyboardInterrupt does not cancel it.
            self._hand_over(self._start_untracked, call)
            call.future.result()
        finally:
            # As for a blocking call, when queuing or waiting was interrupted.
            if call is not None:
                call.give_up()
            elif drained is not None:
                drained.close()
            # A loop that failed meanwhile is closed: there is nothing left to stop then.
            with contextlib.suppress(RuntimeError):
                self.loop.call_soon_threadsafe(self._stop)
            self.thread.join()

    def stop_soon(self) -> None:
        """Stop the loop once its tracked tasks are done, without waiting; safe in a finalizer.

        A no-op once the loop has stopped, or was asked to.
        """
        # A closed loop raises; there is nothing left to stop then.
        with contextlib.suppress(RuntimeError):
            self.loop.call_soon_threadsafe(self._start_stopping)

    def _start_stopping(self) -> None:
        # After a stop, the loop runs only to settle, which stopping it again would cut short.
        if not self._stop_asked:
            self._stopping = self.loop.create_task(self._drain_and_stop())

    async def _drain_and_stop(self) -> None:
        await self.drain(cancel=False)
        self._stop()


class _BackgroundLoop:
    """The event loop on which a sync client runs its blocking calls, in a daemon thread.

    The thread starts on the first call. Calls from any number of threads are submitted to
    it and waited for, so they share the client's HTTP sessions and connections. `close()`
    waits for the calls in flight, closes the sessions and stops the thread; the next call
    starts a new one. While a `close()` runs, a call or another `close()` from another
    thread waits for it to finish. A client that is never closed has its thread stopped
    once nothing references this object any more, or at interpreter exit.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        # Notified, with the lock held, when a close() finishes.
        self._closed = threading.Condition(self._lock)
        self._thread: _LoopThread | None = None
        # The thread a close() is stopping, until it has stopped.
        self._closing: _LoopThread | None = None
        self._stop_when_collected: weakref.finalize[[], _BackgroundLoop] | None = None
        self._closer: weakref.WeakMethod[CloseSessions] | None = None
        _background_loops.add(self)

    def bind(self, *roots: object) -> None:
        """Run the blocking calls of `roots`, and of every `SyncClass` object they hold, here.

        Args:
            roots: The objects a sync client exposes, such as its enforcer and API clients.
        """
        pending = list(roots)
        seen: set[int] = set()
        while pending:
            obj = pending.pop()
            if id(obj) in seen:
                continue
            seen.add(id(obj))
            if isinstance(type(obj), SyncClass):
                setattr(obj, _BACKGROUND_LOOP_ATTRIBUTE, self)
            pending.extend(
                value for value in vars(obj).values() if isinstance(type(value), SyncClass)
            )

    def set_closer(self, close_sessions: "weakref.WeakMethod[CloseSessions]") -> None:
        """Run `close_sessions` on the loop when it is closed, while its client is alive.

        Args:
            close_sessions: A weak reference to the client's method that closes its sessions.
        """
        with self._lock:
            self._closer = close_sessions

    def run(self, coroutine: Coroutine[Any, Any, T]) -> T:
        """Run `coroutine` on the loop for a blocking call, and wait.

        Args:
            coroutine: The coroutine of the blocking call.

        Returns:
            Whatever the coroutine returns.

        Raises:
            RuntimeError: If called from the loop's own thread, where waiting would deadlock.
                Also if the loop fails before the call completes, as a failing selector can
                make it: then caused by that failure. Each later call, until the client is
                closed, raises one too, caused by that failure, saying to close the client
                and create a new one.
            PermitConnectionError: If the client was closed as the interpreter exits, which
                cancels the calls still in flight.
            concurrent.futures.CancelledError: If the coroutine raises CancelledError, or
                code other than the exit hook cancels its task.
            SystemExit: If the coroutine raises it. Also if a task or callback left running
                on the loop raises it while the call is in flight, which cancels the call:
                then a new SystemExit with the same code, caused by that one. A coroutine
                that handles the cancellation returns or raises as it chooses instead.
            KeyboardInterrupt: In the same two cases as SystemExit, and when Ctrl+C
                interrupts the wait, which cancels the call on the loop.
        """
        call: _Call[T] | None = None
        loop_thread: _LoopThread | None = None
        try:
            call = _Call(coroutine)
            with self._lock:
                loop_thread = self._thread_for_call()
                loop_thread.submit(call)
            outcome = call.future.result()
        except concurrent.futures.CancelledError:
            if loop_thread is None or not loop_thread.calls_cancelled:
                raise
            outcome = _Raised(_cancelled_at_exit())
        finally:
            # When queuing or waiting was interrupted, such as by KeyboardInterrupt, this stops
            # the call, as asyncio.run() would. A no-op once the call is done.
            if call is None:
                coroutine.close()
            else:
                call.give_up()
        if not isinstance(outcome, _Raised):
            return outcome
        error = outcome.error
        # The error's traceback will hold this frame: drop what would lead back to the error.
        del outcome, call
        try:
            raise error
        finally:
            del error

    def _thread_for_call(self) -> _LoopThread:
        """The loop thread to run a call on, started first if there is none.

        Called with the lock held. While a close() stops the thread, this waits for it, then
        starts a new one.

        Raises:
            RuntimeError: If the caller is the loop thread, or the one a close() is stopping,
                where waiting would deadlock.
        """
        if self._thread is None:
            self._wait_for_close(_CALL_ON_LOOP_THREAD)
        if self._thread is None:
            self._thread = _LoopThread()
            stop_when_collected: weakref.finalize[[], _BackgroundLoop] = weakref.finalize(
                self, self._thread.stop_soon
            )
            # Only when collected: at exit, _close_running_loops closes the loop, with the
            # client's sessions.
            stop_when_collected.atexit = False
            self._stop_when_collected = stop_when_collected
            _running_loops.add(self)
        else:
            self._refuse_on(self._thread, _CALL_ON_LOOP_THREAD)
        return self._thread

    def _wait_for_close(self, message: str) -> None:
        """Wait until no close() is stopping a thread. Called with the lock held.

        A close() that an interrupt, such as KeyboardInterrupt, cut short may never say it is
        done: its thread having stopped is enough.

        Raises:
            RuntimeError: With `message`, if the caller is the thread a close() is stopping.
        """
        while self._closing is not None:
            self._refuse_on(self._closing, message)
            if not self._closing.thread.is_alive():
                self._closing = None
                return
            self._closed.wait(_CLOSE_CHECK_INTERVAL)

    @staticmethod
    def _refuse_on(loop_thread: _LoopThread, message: str) -> None:
        """Raise RuntimeError with `message` if the caller runs on `loop_thread`."""
        if loop_thread.thread is threading.current_thread():
            raise RuntimeError(message.format(thread=loop_thread.thread.name))

    def close(self, *, cancel_calls: bool = False) -> None:
        """Close the sessions opened on the loop and stop its thread, if it is running.

        A close() that another thread runs is waited for first. So when this returns, the
        thread has stopped, unless a call started a new one since. If an interrupt, such as
        KeyboardInterrupt, comes while it waits, it still waits for the calls in flight and
        stops the thread before raising it; a second interrupt stops that wait, and the
        thread then stops on its own once its calls are done.

        Args:
            cancel_calls: Cancel the blocking calls in flight instead of waiting for them, as
                the exit hook does. Each such call raises a PermitConnectionError that
                says the client was closed as the interpreter exits.

        Raises:
            RuntimeError: If called from the loop's own thread, which it would have to join.
                Also if the loop fails while this waits for its calls: then caused by that
                failure.
            Exception: Whatever closing the sessions raised, once the thread has stopped.
        """
        loop_thread: _LoopThread | None = None
        try:
            with self._lock:
                self._wait_for_close(_CLOSE_ON_LOOP_THREAD)
                if self._thread is None:
                    return
                self._refuse_on(self._thread, _CLOSE_ON_LOOP_THREAD)
                loop_thread = self._closing = self._thread
                self._thread = None
                if self._stop_when_collected is not None:
                    self._stop_when_collected.detach()
                    self._stop_when_collected = None
                _running_loops.discard(self)
                close_sessions = None if self._closer is None else self._closer()
            loop_thread.close(close_sessions, cancel_calls=cancel_calls)
        finally:
            # Also when an interrupt, such as KeyboardInterrupt, cut this close() short.
            if loop_thread is not None:
                self._end_close(loop_thread)

    def _end_close(self, loop_thread: _LoopThread) -> None:
        """End the close() that took `loop_thread`, letting the calls and close()s waiting go on."""
        with self._lock:
            # Unless a call or close() that found the thread stopped has gone on already:
            # another close() may have begun since.
            if self._closing is loop_thread:
                self._closing = None
            self._closed.notify_all()
        # Joined by now, unless an interrupt cut the close() short. Nothing else would stop it
        # then, as this object no longer refers to it.
        if loop_thread.thread.is_alive():
            loop_thread.stop_soon()

    def forget_thread(self) -> None:
        """In a child process made by fork(): drop the thread, which the fork did not copy.

        The next call starts a new thread. The old loop is kept referenced, not closed: it
        still looks like it is running, so closing it would raise, and collecting it would
        report it, and the sessions bound to it, as unclosed.
        """
        self._lock = threading.Lock()
        self._closed = threading.Condition(self._lock)
        _loops_lost_to_fork.extend(
            lost for lost in (self._thread, self._closing) if lost is not None
        )
        self._thread = None
        self._closing = None
        if self._stop_when_collected is not None:
            self._stop_when_collected.detach()
            self._stop_when_collected = None


_running_loops: "weakref.WeakSet[_BackgroundLoop]" = weakref.WeakSet()
# Every background loop, including those a close() is stopping, which _running_loops leaves
# out so that the exit hook does not wait for them.
_background_loops: "weakref.WeakSet[_BackgroundLoop]" = weakref.WeakSet()
_loops_lost_to_fork: list[_LoopThread] = []


def _close_running_loops() -> None:
    """At interpreter exit, close every running background loop, with its client's sessions.

    The calls still in flight can only come from daemon threads by then, and are cancelled
    rather than waited for, so they cannot hold up the exit.
    """
    while True:
        try:
            running = list(_running_loops)
        except RuntimeError:
            # Before Python 3.14, a WeakSet raises if another thread adds to it as it is
            # copied, as a daemon thread making a client's first call can: copy it again.
            continue
        break
    for background_loop in running:
        _close_at_exit(background_loop)


def _close_at_exit(background_loop: _BackgroundLoop) -> None:
    try:
        background_loop.close(cancel_calls=True)
    except Exception as error:  # noqa: BLE001 - logged; the other clients still get closed
        sdk_logger.error(f"Could not close a Permit sync client at exit: {error!r}")


def _cancelled_at_exit() -> Exception:
    """The error a blocking call raises when the exit hook cancelled it in flight."""
    return PermitConnectionError(
        "A Permit sync client was closed as the interpreter exits, with this blocking call "
        "still waiting for its answer, so the call was cancelled. The server may or may not "
        "have received the request. To let calls finish, close the client before the "
        "program exits: permit.close() waits for the calls in flight."
    )


def _exit_message(error: SystemExit | KeyboardInterrupt, *, calls: int, stopping: bool) -> str:
    """The log message for `error`, an exit from a task or callback on a sync client's loop."""
    if calls:
        in_flight = "Each blocking call in flight raises it too."
    else:
        in_flight = "No blocking call was in flight."
    then = "The loop was asked to stop, and stops." if stopping else "The loop restarts."
    return (
        "A task or callback left running on the event loop of a Permit sync client raised "
        f"{error!r}, which stopped the loop. {in_flight} {then}\n"
        + "".join(traceback.format_exception(error))
    )


def _exit_for_caller(cause: SystemExit | KeyboardInterrupt) -> SystemExit | KeyboardInterrupt:
    """What a blocking call raises when a task or callback on its loop raised `cause` in flight.

    A new SystemExit or KeyboardInterrupt, whichever `cause` is, with its arguments, where
    asyncio.run() would raise `cause` itself: `except Exception` does not catch it, and a
    SystemExit keeps its exit code. Each call gets one of its own, so that threads do not
    share a traceback. A subclass of either gives a plain SystemExit or KeyboardInterrupt:
    making the subclass would run its code here, in a callback on the loop. The cause's
    repr() is not used either: it may raise, which would leave the call waiting forever.
    """
    error: SystemExit | KeyboardInterrupt
    if isinstance(cause, SystemExit):
        error = SystemExit(*cause.args)
        # The exit code, which may have been set after the cause was made.
        error.code = cause.code
    else:
        error = KeyboardInterrupt(*cause.args)
    error.add_note(
        "A task or callback left running on the event loop of a Permit sync client raised the "
        "cause above while this blocking call was in flight. The call was cancelled: the "
        "server may or may not have received the request. The loop runs on for the next calls."
    )
    # Also sets __suppress_context__, as `raise ... from cause` would.
    error.__cause__ = cause
    return error


def _forget_threads_after_fork() -> None:
    for background_loop in list(_background_loops):
        background_loop.forget_thread()
    _running_loops.clear()


atexit.register(_close_running_loops)
if sys.platform != "win32":
    os.register_at_fork(after_in_child=_forget_threads_after_fork)


def _background_loop_of(obj: object) -> _BackgroundLoop | None:
    """The background loop `obj` was bound to, if it was."""
    candidate = getattr(obj, _BACKGROUND_LOOP_ATTRIBUTE, None)
    return candidate if isinstance(candidate, _BackgroundLoop) else None


def async_to_sync(func: Callable[P, Coroutine[Any, Any, T]]) -> Callable[P, T]:
    """Turn an async callable into a blocking one.

    Args:
        func: The coroutine function to convert.

    Returns:
        A callable that runs `func` to completion and returns its result: on the background
            loop of the sync client that the first argument (`self`, for a method) belongs to,
            otherwise in an event loop of its own. When it is called from inside a coroutine
            that a blocking call is already driving, the coroutine is handed back untouched
            instead, so that internal `await self.public_method(...)` calls keep working on a
            converted class.
    """

    @wraps(func)
    def wrapper(*args: P.args, **kwargs: P.kwargs) -> T:
        if _in_blocking_call.get():
            # The coroutine itself, for the coroutine a blocking call drives to await.
            return func(*args, **kwargs)  # type: ignore[return-value]  # ty: ignore[invalid-explicit-return]
        background_loop = _background_loop_of(args[0]) if args else None
        coroutine = func(*args, **kwargs)
        if background_loop is None:
            return _run_blocking(coroutine)
        return background_loop.run(coroutine)

    setattr(wrapper, SYNC_WRAPPER_MARKER, True)
    return wrapper


def iscoroutine_func(
    callable: Callable[..., object],  # noqa: A002 - public parameter; renaming breaks keyword callers
) -> TypeGuard[Callable[..., Awaitable[object]]]:
    """Whether calling `callable` produces an awaitable.

    `inspect.iscoroutinefunction` on its own is not enough: a decorator may wrap an `async def`
    in a plain function that returns the inner coroutine, so the chain of `functools.wraps`
    targets and `functools.partial` objects has to be walked. The walk stops at wrappers
    produced by `async_to_sync`, which consume the coroutine they wrap and therefore are not
    async themselves.

    Args:
        callable: The callable to inspect.

    Returns:
        True if calling it returns an awaitable.
    """
    candidate: object | None = callable
    seen: set[int] = set()
    while candidate is not None and id(candidate) not in seen:
        seen.add(id(candidate))
        if getattr(candidate, SYNC_WRAPPER_MARKER, False):
            return False
        if inspect.iscoroutinefunction(candidate):
            return True
        if isinstance(candidate, functools.partial):
            candidate = candidate.func
            continue
        candidate = getattr(candidate, "__wrapped__", None)
    return False


class SyncClass(type):
    """Metaclass that turns every public async method of a class into a blocking one.

    Conversion is idempotent: each generated wrapper carries `SYNC_WRAPPER_MARKER`,
    so a class whose base was already converted leaves the inherited methods alone
    instead of wrapping them a second time. Marking is used rather than converting
    only the attributes in the class body, because the SDK's sync classes have empty
    bodies - every method they expose is inherited from their async counterpart.
    """

    def __new__(cls, name: str, bases: tuple[type, ...], class_dict: dict[str, Any]) -> "SyncClass":
        """Create the class, then replace each public coroutine method with a blocking wrapper."""
        class_obj = super().__new__(cls, name, bases, class_dict)

        for attr_name in dir(class_obj):
            if attr_name.startswith("_"):
                # do not monkey-patch protected or private methods
                continue

            attr = getattr(class_obj, attr_name, None)
            if not callable(attr) or not iscoroutine_func(attr):
                continue

            # monkey-patch public async method using the async_to_sync decorator
            coroutine_function = cast("Callable[..., Coroutine[Any, Any, Any]]", attr)
            setattr(class_obj, attr_name, async_to_sync(coroutine_function))

        return class_obj
