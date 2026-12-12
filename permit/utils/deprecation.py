import sys
from collections.abc import Callable
from functools import wraps
from inspect import iscoroutinefunction
from typing import TYPE_CHECKING, Any, TypeVar, cast
from warnings import warn

from permit.utils.sync import _blocking_call_site

if TYPE_CHECKING:
    from types import FrameType

_F = TypeVar("_F", bound=Callable[..., Any])


def _warn_deprecated(message: str) -> None:
    """Issue a `DeprecationWarning` attributed to the line that called the caller's caller.

    Call it from a coroutine function's body, so the warning names the line that awaited
    that coroutine function, or the line that made the blocking call that runs it.

    Args:
        message: The warning text, typically naming the replacement.
    """
    call_site = _blocking_call_site.get()
    if call_site is None:
        warn(message, DeprecationWarning, stacklevel=_past_pydantic(3))
    else:
        # The blocking client runs the coroutine under asyncio, so stacklevel would
        # blame asyncio's frames rather than the line that called the blocking method.
        call_site.warn(message, DeprecationWarning)


def _past_pydantic(stacklevel: int) -> int:
    """``stacklevel`` for a ``warn()`` in this function's caller, moved past pydantic's frames.

    ``validate_call`` runs an ``async def`` method it validates inside a coroutine of its own,
    so the line that awaited the method is that many frames further out.

    Args:
        stacklevel: The ``stacklevel`` that names the line, without pydantic's frames.

    Returns:
        The ``stacklevel`` that names it.
    """
    # Frame 0 is this function's, so frame `stacklevel` is the one the caller's warn() names.
    frame: FrameType | None = sys._getframe(stacklevel)  # noqa: SLF001 - reads a caller's frame
    while frame is not None and str(frame.f_globals.get("__name__", "")).startswith("pydantic."):
        frame = frame.f_back
        stacklevel += 1
    return stacklevel


def deprecated(message: str) -> Callable[[_F], _F]:
    """Mark a function or coroutine function as deprecated.

    Every call emits a `DeprecationWarning` attributed to the caller.

    Args:
        message: The warning text, typically naming the replacement.

    Returns:
        A decorator that keeps the decorated function's signature.
    """

    def decorator(func: _F) -> _F:
        @wraps(func)
        def wrapper(*args: Any, **kwargs: Any) -> object:
            warn(message, DeprecationWarning, stacklevel=2)
            return func(*args, **kwargs)

        @wraps(func)
        async def async_wrapper(*args: Any, **kwargs: Any) -> object:
            _warn_deprecated(message)
            return await func(*args, **kwargs)

        # Either wrapper takes and returns what func does, so callers keep func's type.
        if iscoroutinefunction(func):
            return cast("_F", async_wrapper)
        return cast("_F", wrapper)

    return decorator
