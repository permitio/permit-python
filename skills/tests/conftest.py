"""Fixtures of the migration skills' tests."""

import os

import pytest


@pytest.fixture(scope="session")
def httpserver_listen_address() -> tuple[str, int]:
    """Where the `httpserver` fixture listens: 127.0.0.1, which its URLs then name too.

    By default it listens on 127.0.0.1 but names "localhost" in its URLs, which resolves to
    ::1 first, where nothing listens. Now and then the OS gives the client's ::1 socket the
    server's port as its own, and the socket connects to itself and reads back its own
    request.
    """
    return "127.0.0.1", int(os.environ.get("PYTEST_HTTPSERVER_PORT") or 0)
