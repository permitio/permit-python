"""A local HTTP/1.1 server that keeps its connections open and counts them.

pytest-httpserver answers in HTTP/1.0 and closes each connection after its response, so it
cannot show whether a client reuses connections. This server keeps every connection open
until the client closes it, as the Permit API and the PDP do. It counts the connections it
accepted and those that were closed, and records the requests it read.
"""

import asyncio
import contextlib
import json
import threading
from http import HTTPStatus
from types import TracebackType
from typing import NamedTuple, Self

# How long the server's own startup and shutdown, and a test's wait, may take.
_SERVER_TIMEOUT_SECONDS = 5.0
_HEADER_END = b"\r\n\r\n"


class ServedRequest(NamedTuple):
    """A request the server read: its method, path and headers (names as sent)."""

    method: str
    path: str
    headers: dict[str, str]


class _Response(NamedTuple):
    status: int
    body: bytes
    headers: dict[str, str]
    delay: float
    body_delay: float


_ALLOW = _Response(HTTPStatus.OK, b'{"allow": true}', {}, 0.0, 0.0)


class KeepAliveServer:
    """Answers JSON on 127.0.0.1, from an event loop in a thread of its own.

    Every path answers ``{"allow": true}`` unless ``respond()`` set another answer for it, or
    ``respond_to_all()`` another answer for every path.
    Use it as a context manager, or call ``start()`` and ``stop()``.

    Args:
        idle_timeout: Close a connection that sends no request for this many seconds, as
            uvicorn, gunicorn and Node close an idle keep-alive connection. None, the
            default, keeps it open until the client closes it.
        answers_per_connection: Answer this many requests on a connection, then close it
            when the next request arrives, without answering that one: as a server whose
            idle timer fires just as a request arrives does. The connection is closed after
            the delay ``respond()`` set for the request's path, and the request counts in
            ``requests``. None, the default, answers every request.
    """

    def __init__(
        self, *, idle_timeout: float | None = None, answers_per_connection: int | None = None
    ) -> None:
        self._idle_timeout = idle_timeout
        self._answers_per_connection = answers_per_connection
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(
            target=self._loop.run_forever, name="keepalive-server", daemon=True
        )
        self._changed = threading.Condition()
        self._opened = 0
        self._closed = 0
        self._requests: list[ServedRequest] = []
        self._responses: dict[str, _Response] = {}
        self._default = _ALLOW
        self._server: asyncio.Server | None = None
        # Read and written on the server's loop only.
        self._handlers: set[asyncio.Task[None]] = set()
        self._writers: set[asyncio.StreamWriter] = set()

    def start(self) -> None:
        """Start serving on a free port."""
        self._thread.start()
        self._server = asyncio.run_coroutine_threadsafe(
            asyncio.start_server(self._serve, "127.0.0.1", 0), self._loop
        ).result(_SERVER_TIMEOUT_SECONDS)

    def stop(self) -> None:
        """Close every connection, stop serving and stop the server's thread."""
        asyncio.run_coroutine_threadsafe(self._shut_down(), self._loop).result(
            _SERVER_TIMEOUT_SECONDS
        )
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(_SERVER_TIMEOUT_SECONDS)
        self._loop.close()

    def __enter__(self) -> Self:
        self.start()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.stop()

    @property
    def url(self) -> str:
        """The server's base URL."""
        assert self._server is not None
        host, port = self._server.sockets[0].getsockname()[:2]
        return f"http://{host}:{port}"

    @property
    def opened(self) -> int:
        """How many connections the server accepted."""
        with self._changed:
            return self._opened

    @property
    def closed(self) -> int:
        """How many of those connections were closed, by the client or by a failed write."""
        with self._changed:
            return self._closed

    @property
    def requests(self) -> list[ServedRequest]:
        """The requests the server read, in the order it read them."""
        with self._changed:
            return list(self._requests)

    def respond(
        self,
        path: str,
        body: object,
        *,
        status: int = HTTPStatus.OK,
        headers: dict[str, str] | None = None,
        delay: float = 0.0,
        body_delay: float = 0.0,
    ) -> None:
        """Answer requests to ``path``: ``status``, and ``body`` as JSON, after ``delay`` seconds.

        The body follows the status line and headers ``body_delay`` seconds after them, so a
        client reads the answer's status before its body has arrived. A client that closes
        the connection during either delay gets no more of the answer, and the connection
        counts as closed then. No status makes the server close the connection, or send
        ``Connection: close``.
        """
        self._responses[path] = _Response(
            status, json.dumps(body).encode(), headers or {}, delay, body_delay
        )

    def respond_to_all(self, body: object, *, status: int = HTTPStatus.OK) -> None:
        """Answer every path ``respond()`` set no answer for: ``status``, and ``body`` as JSON."""
        self._default = _Response(status, json.dumps(body).encode(), {}, 0.0, 0.0)

    def wait_until_closed(self, count: int, timeout: float = _SERVER_TIMEOUT_SECONDS) -> int:
        """Wait until ``count`` connections were closed, and return how many were.

        It returns once they are, or once ``timeout`` seconds have passed.
        """
        with self._changed:
            self._changed.wait_for(lambda: self._closed >= count, timeout)
            return self._closed

    def wait_for_requests(self, count: int, timeout: float = _SERVER_TIMEOUT_SECONDS) -> bool:
        """Wait until the server has read ``count`` requests; False if ``timeout`` passes first."""
        with self._changed:
            return self._changed.wait_for(lambda: len(self._requests) >= count, timeout)

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        handler = asyncio.current_task()
        if handler is not None:
            self._handlers.add(handler)
        self._writers.add(writer)
        with self._changed:
            self._opened += 1
            self._changed.notify_all()
        try:
            answered = 0
            while await self._answer_one(reader, writer, answered):
                answered += 1
        except (asyncio.IncompleteReadError, ConnectionError):
            pass  # The client closed the connection mid-request, which ends it.
        finally:
            self._writers.discard(writer)
            writer.close()
            with contextlib.suppress(ConnectionError):
                await writer.wait_closed()
            with self._changed:
                self._closed += 1
                self._changed.notify_all()
            if handler is not None:
                self._handlers.discard(handler)

    async def _answer_one(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, answered: int
    ) -> bool:
        """Answer the connection's next request; False once the connection is to be closed.

        Args:
            reader: The connection's reader.
            writer: The connection's writer.
            answered: How many requests the connection was answered before this one.
        """
        try:
            head = await asyncio.wait_for(reader.readuntil(_HEADER_END), self._idle_timeout)
        except (TimeoutError, asyncio.IncompleteReadError):
            return False
        request_line, *header_lines = head.decode("latin-1").rstrip("\r\n").split("\r\n")
        method, target, _ = request_line.split(" ")
        headers = dict(line.split(": ", 1) for line in header_lines)
        length = next((v for k, v in headers.items() if k.lower() == "content-length"), "0")
        await reader.readexactly(int(length))
        path = target.split("?", 1)[0]
        with self._changed:
            self._requests.append(ServedRequest(method, path, headers))
            self._changed.notify_all()

        response = self._responses.get(path, self._default)
        if response.delay and await _closed_within(reader, response.delay):
            return False
        if self._answers_per_connection is not None and answered >= self._answers_per_connection:
            return False
        extra_headers = "".join(f"{name}: {value}\r\n" for name, value in response.headers.items())
        status = HTTPStatus(response.status)
        head = (
            f"HTTP/1.1 {status.value} {status.phrase}\r\nContent-Type: application/json\r\n"
            f"Content-Length: {len(response.body)}\r\n{extra_headers}\r\n".encode("latin-1")
        )
        if response.body_delay:
            writer.write(head)
            await writer.drain()
            if await _closed_within(reader, response.body_delay):
                return False
            writer.write(response.body)
        else:
            # In one write, so the client reads the head and the body at once.
            writer.write(head + response.body)
        await writer.drain()
        return True

    async def _shut_down(self) -> None:
        assert self._server is not None
        self._server.close()
        for writer in list(self._writers):
            writer.close()
        await asyncio.gather(*self._handlers, return_exceptions=True)
        await self._server.wait_closed()


async def _closed_within(reader: asyncio.StreamReader, seconds: float) -> bool:
    """Whether the client closes the connection within ``seconds``, sending nothing meanwhile.

    A client waiting for its response sends nothing, so this reads nothing it needs later.
    """
    try:
        return await asyncio.wait_for(reader.read(1), seconds) == b""
    except TimeoutError:
        return False
