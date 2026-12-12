"""Offline tests for the removed ``log.log_as_json`` setting (PER-16688).

permit 4.0 removes ``log.log_as_json``, passed as ``json``, which the SDK never applied: its
records take the format of the application's loguru sinks. The log settings ignore a field
they do not define, so ``json`` is now ignored as any unknown setting is: the settings hold
nothing for it, and creating a client with it passed issues no warning, on the async and the
blocking client.
"""

import asyncio
import os
import subprocess
import sys
import warnings
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

import permit
from permit import Permit, PermitConfig
from permit.config import LoggerConfig
from permit.sync import Permit as SyncPermit
from permit.utils.pydantic_version import PYDANTIC_VERSION

TOKEN = "permit_key_log_as_json_0123456789abcdef"

CLIENT_CLASSES = [pytest.param(Permit, id="async"), pytest.param(SyncPermit, id="sync")]

ON_PYDANTIC_1 = PYDANTIC_VERSION < (2, 0)

# The directory that holds the permit package this process imported, so that the fresh
# interpreter imports the same copy whether or not permit is installed.
PERMIT_PARENT = Path(permit.__file__).resolve().parents[1]


def close(client: Permit) -> None:
    if isinstance(client, SyncPermit):
        client.close()
    else:
        asyncio.run(client.close())


@pytest.mark.parametrize(
    "log",
    [
        pytest.param({"json": True}, id="json"),
        pytest.param({"log_as_json": True}, id="log_as_json"),
        pytest.param({"no_such_setting": True}, id="unknown"),
    ],
)
def test_the_log_settings_ignore_the_setting_as_any_unknown_one(log: dict[str, Any]) -> None:
    settings = LoggerConfig(**log)

    assert settings == LoggerConfig()
    assert settings.__fields_set__ == set()
    assert not hasattr(settings, "log_as_json")
    assert "log_as_json" not in LoggerConfig.__fields__


# Type checkers reject LoggerConfig(json=True), a field the settings do not define, so these
# pass it the way pydantic reads it from a dict.
CONFIGS_WITH_THE_SETTING: dict[str, Callable[[], PermitConfig]] = {
    "dict": lambda: PermitConfig.parse_obj({"token": TOKEN, "log": {"json": False}}),
    "logger-config": lambda: PermitConfig(token=TOKEN, log=LoggerConfig.parse_obj({"json": True})),
    "parsed": lambda: PermitConfig.parse_raw(f'{{"token": "{TOKEN}", "log": {{"json": true}}}}'),
    "copied": lambda: PermitConfig.parse_obj({"token": TOKEN, "log": {"json": True}}).copy(),
}


@pytest.mark.parametrize("client_class", CLIENT_CLASSES)
@pytest.mark.parametrize(
    "make_config", CONFIGS_WITH_THE_SETTING.values(), ids=list(CONFIGS_WITH_THE_SETTING)
)
def test_a_client_created_with_the_setting_does_not_warn(
    client_class: type[Permit], make_config: Callable[[], PermitConfig]
) -> None:
    config = make_config()

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        close(client_class(config))

    assert caught == []
    assert config.log == LoggerConfig()


@pytest.mark.parametrize("client_class", CLIENT_CLASSES)
def test_the_setting_passed_as_a_client_option_does_not_warn(client_class: type[Permit]) -> None:
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        client = client_class(token=TOKEN, log={"enable": True, "json": True})
    close(client)

    assert caught == []


# An application script, run as __main__ with warnings as errors.
SCRIPT = """\
from permit import Permit
from permit.sync import Permit as SyncPermit

log = {"enable": True, "json": True}
Permit(token="permit_key_log_as_json_0123456789abcdef", log=log)
SyncPermit(token="permit_key_log_as_json_0123456789abcdef", log=log).close()
"""


def test_a_script_that_passes_the_setting_runs_with_warnings_as_errors(tmp_path: Path) -> None:
    script = tmp_path / "app.py"
    script.write_text(SCRIPT)
    options = ["-W", "error"]
    if ON_PYDANTIC_1:
        # importing permit warns on pydantic 1 on purpose; a later -W option takes precedence.
        options += ["-W", "ignore:Support for pydantic 1 is deprecated:DeprecationWarning"]

    result = subprocess.run(
        [sys.executable, *options, str(script)],
        # Python's default filters and the -W options only: none from PYTHONWARNINGS.
        env={
            **{name: value for name, value in os.environ.items() if name != "PYTHONWARNINGS"},
            "PYTHONPATH": str(PERMIT_PARENT),
        },
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert result.stderr == ""
