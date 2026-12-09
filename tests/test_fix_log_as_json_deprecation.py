"""Offline tests for the deprecation of the ``log.log_as_json`` setting (PER-16688).

permit 4.0 removes ``log.log_as_json``, which is passed as ``json`` and which the SDK does not
apply: its records take the format of the application's loguru sinks. Until then, creating a
client with the setting passed, True or False, issues one DeprecationWarning that names 4.0
and the serialized-sink recipe, attributed to the line that created the client, on the async
and the blocking client. A client created without it, the client ``wait_for_sync()`` derives
and ``import permit`` issue none.
"""

import asyncio
import gc
import os
import subprocess
import sys
import warnings
import weakref
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal

import pytest

import permit
from permit import Permit, PermitConfig
from permit.config import LoggerConfig
from permit.logger import configure_logger
from permit.sync import Permit as SyncPermit
from permit.utils.pydantic_version import PYDANTIC_VERSION

TOKEN = "permit_key_log_as_json_0123456789abcdef"

MESSAGE = (
    "log.log_as_json (json) is deprecated and will be removed in permit 4.0. It has no effect: "
    "remove it from the log settings. For JSON logs, replace loguru's default sink with a "
    "serialized one: logger.remove(), then logger.add(sys.stderr, serialize=True)."
)

# The filter the README's Deprecations list gives, in the -W form.
README_FILTER = "ignore:log.log_as_json:DeprecationWarning"

CLIENT_CLASSES = [pytest.param(Permit, id="async"), pytest.param(SyncPermit, id="sync")]

ON_PYDANTIC_1 = PYDANTIC_VERSION < (2, 0)

# The directory that holds the permit package this process imported, so that the fresh
# interpreter imports the same copy whether or not permit is installed.
PERMIT_PARENT = Path(permit.__file__).resolve().parents[1]
README = Path(__file__).resolve().parents[1] / "README.md"


def close(client: Permit) -> None:
    if isinstance(client, SyncPermit):
        client.close()
    else:
        asyncio.run(client.close())


def recorded(caught: list[warnings.WarningMessage]) -> list[tuple[type[Warning], str, str, int]]:
    return [(w.category, str(w.message), w.filename, w.lineno) for w in caught]


@pytest.mark.parametrize("client_class", CLIENT_CLASSES)
@pytest.mark.parametrize(
    "log",
    [
        pytest.param({"json": True}, id="true"),
        pytest.param({"json": False}, id="false"),
        pytest.param({"enable": True, "level": "debug", "json": True}, id="enabled"),
        pytest.param({"enable": False, "json": True}, id="disabled"),
    ],
)
def test_a_client_created_with_the_setting_warns_once_at_the_line_that_created_it(
    client_class: type[Permit], log: dict[str, Any]
) -> None:
    config = PermitConfig(token=TOKEN, log=LoggerConfig(**log))

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        line = sys._getframe().f_lineno + 1
        client = client_class(config)
    close(client)

    assert recorded(caught) == [(DeprecationWarning, MESSAGE, __file__, line)]


CONFIGS_WITH_THE_SETTING: dict[str, Callable[[], PermitConfig]] = {
    # The log settings as a dict. parse_obj makes the call
    # PermitConfig(token=TOKEN, log={"json": False}) makes, which type checkers reject.
    "dict": lambda: PermitConfig.parse_obj({"token": TOKEN, "log": {"json": False}}),
    "logger-config": lambda: PermitConfig(token=TOKEN, log=LoggerConfig(json=True)),
    "parsed": lambda: PermitConfig.parse_raw(f'{{"token": "{TOKEN}", "log": {{"json": false}}}}'),
    "copied": lambda: PermitConfig(token=TOKEN, log=LoggerConfig(json=True)).copy(),
}


@pytest.mark.parametrize("client_class", CLIENT_CLASSES)
@pytest.mark.parametrize(
    "make_config", CONFIGS_WITH_THE_SETTING.values(), ids=list(CONFIGS_WITH_THE_SETTING)
)
def test_each_way_to_pass_the_setting_warns(
    client_class: type[Permit], make_config: Callable[[], PermitConfig]
) -> None:
    config = make_config()

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        close(client_class(config))

    assert [(w.category, str(w.message)) for w in caught] == [(DeprecationWarning, MESSAGE)]


@pytest.mark.parametrize("client_class", CLIENT_CLASSES)
def test_the_setting_passed_as_a_client_option_warns_at_the_line_that_created_it(
    client_class: type[Permit],
) -> None:
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        line = sys._getframe().f_lineno + 1
        client = client_class(token=TOKEN, log={"enable": True, "json": True})
    close(client)

    assert recorded(caught) == [(DeprecationWarning, MESSAGE, __file__, line)]


@pytest.mark.parametrize("client_class", CLIENT_CLASSES)
@pytest.mark.parametrize(
    "log",
    [
        pytest.param(None, id="no-log-settings"),
        pytest.param({}, id="empty"),
        pytest.param({"enable": True, "level": "debug", "label": "x"}, id="enabled"),
        pytest.param({"enable": False}, id="disabled"),
    ],
)
def test_a_client_created_without_the_setting_does_not_warn(
    client_class: type[Permit], log: dict[str, Any] | None
) -> None:
    config = (
        PermitConfig(token=TOKEN)
        if log is None
        else PermitConfig(token=TOKEN, log=LoggerConfig(**log))
    )

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        close(client_class(config))

    assert caught == []


@pytest.mark.parametrize("client_class", CLIENT_CLASSES)
@pytest.mark.parametrize("proxy_facts_via_pdp", [True, False], ids=["derived", "itself"])
def test_the_client_wait_for_sync_yields_does_not_warn_again(
    client_class: type[Permit], *, proxy_facts_via_pdp: bool
) -> None:
    config = PermitConfig(
        token=TOKEN, log=LoggerConfig(json=True), proxy_facts_via_pdp=proxy_facts_via_pdp
    )
    with pytest.deprecated_call(match=r"^log\.log_as_json"):
        client = client_class(config)

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        with client.wait_for_sync(timeout=1.0) as waiting:
            assert (waiting is not client) == proxy_facts_via_pdp
    close(client)

    assert caught == []


@pytest.mark.parametrize("client_class", CLIENT_CLASSES)
@pytest.mark.parametrize(("action", "shown"), [("always", 2), ("default", 1)])
def test_each_creation_warns_and_the_default_filter_shows_it_once_per_line(
    client_class: type[Permit], action: Literal["always", "default"], shown: int
) -> None:
    config = PermitConfig(token=TOKEN, log=LoggerConfig(json=True))

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter(action)
        for _ in range(2):
            close(client_class(config))

    assert len(caught) == shown


@pytest.mark.parametrize("client_class", CLIENT_CLASSES)
def test_a_subclass_warns_at_the_line_that_created_it(client_class: type[Permit]) -> None:
    # Type checkers take only a class they can name as a base, not the parameter's class.
    class Subclass(client_class):  # type: ignore[valid-type, misc]  # ty: ignore[unsupported-base]
        def __init__(self, config: PermitConfig) -> None:
            super().__init__(config)

    config = PermitConfig(token=TOKEN, log=LoggerConfig(json=True))

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        line = sys._getframe().f_lineno + 1
        client = Subclass(config)
    close(client)

    assert recorded(caught) == [(DeprecationWarning, MESSAGE, __file__, line)]


@pytest.mark.parametrize("client_class", CLIENT_CLASSES)
@pytest.mark.parametrize("log", [{"json": True}, {}], ids=["with-the-setting", "without"])
def test_finding_the_line_that_created_a_client_leaves_nothing_that_holds_it(
    client_class: type[Permit], log: dict[str, Any]
) -> None:
    """Reference counting alone frees a new client: no frame is left in a reference cycle."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        client = client_class(PermitConfig(token=TOKEN, log=LoggerConfig(**log)))
    freed = weakref.ref(client)

    gc.disable()
    try:
        del client
        assert freed() is None
    finally:
        gc.enable()


def test_configure_logger_called_on_its_own_warns_at_the_line_that_called_it() -> None:
    config = PermitConfig(token=TOKEN, log=LoggerConfig(json=True))

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        line = sys._getframe().f_lineno + 1
        configure_logger(config)

    assert recorded(caught) == [(DeprecationWarning, MESSAGE, __file__, line)]


# An application script, run as __main__ with Python's default warning filters, which show a
# DeprecationWarning attributed to __main__.
SCRIPT = """\
from permit import Permit
from permit.sync import Permit as SyncPermit

log = {log}
Permit(token="permit_key_log_as_json_0123456789abcdef", log=log)
SyncPermit(token="permit_key_log_as_json_0123456789abcdef", log=log).close()
"""

ASYNC_LINENO = 5
SYNC_LINENO = 6


def run_script(
    tmp_path: Path, log: dict[str, Any], *options: str
) -> subprocess.CompletedProcess[str]:
    script = tmp_path / "app.py"
    script.write_text(SCRIPT.format(log=log))
    if ON_PYDANTIC_1:
        # importing permit warns on pydantic 1 on purpose; a later -W option takes precedence.
        options = (*options, "-W", "ignore:Support for pydantic 1 is deprecated:DeprecationWarning")
    return subprocess.run(
        [sys.executable, *options, str(script)],
        # Python's default filters only: none from PYTHONWARNINGS.
        env={
            **{name: value for name, value in os.environ.items() if name != "PYTHONWARNINGS"},
            "PYTHONPATH": str(PERMIT_PARENT),
        },
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def test_python_shows_the_warning_at_each_line_of_a_script_that_creates_a_client(
    tmp_path: Path,
) -> None:
    result = run_script(tmp_path, {"json": True})

    assert result.returncode == 0, result.stderr
    script = tmp_path / "app.py"
    lines = [line for line in result.stderr.splitlines() if "DeprecationWarning" in line]
    assert lines == [
        f"{script}:{ASYNC_LINENO}: DeprecationWarning: {MESSAGE}",
        f"{script}:{SYNC_LINENO}: DeprecationWarning: {MESSAGE}",
    ]


def test_a_script_that_does_not_pass_the_setting_runs_with_warnings_as_errors(
    tmp_path: Path,
) -> None:
    result = run_script(tmp_path, {"enable": False, "level": "debug"}, "-W", "error")

    assert result.returncode == 0, result.stderr
    assert result.stderr == ""


def test_the_readme_filter_silences_the_warning(tmp_path: Path) -> None:
    assert f"`{README_FILTER}`" in README.read_text(encoding="utf-8")

    result = run_script(tmp_path, {"json": True}, "-W", "error", "-W", README_FILTER)

    assert result.returncode == 0, result.stderr
    assert result.stderr == ""
