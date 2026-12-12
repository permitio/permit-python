"""Offline tests for the removed ``log.log_as_json`` setting (PER-16688).

permit 4.0 removes ``log.log_as_json``, passed as ``json``, which the SDK never applied: its
records take the format of the application's loguru sinks. The log settings ignore a field
they do not define, so ``json`` is now ignored as any unknown setting is: the settings hold
nothing for it, and creating a client with it passed issues no warning and logs nothing, on
the async and the blocking client.
"""

import warnings
from collections.abc import Callable
from typing import Any

import pytest

from permit import Permit, PermitConfig
from permit.config import LoggerConfig
from permit.sync import Permit as SyncPermit
from tests.utils import SdkRecord, close_client

TOKEN = "permit_key_log_as_json_0123456789abcdef"

CLIENT_CLASSES = [pytest.param(Permit, id="async"), pytest.param(SyncPermit, id="sync")]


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
    assert settings.model_fields_set == set()
    assert not hasattr(settings, "log_as_json")
    assert "log_as_json" not in LoggerConfig.model_fields


# Type checkers reject LoggerConfig(json=True), a field the settings do not define, so these
# pass it the way pydantic reads it from a dict.
CONFIGS_WITH_THE_SETTING: dict[str, Callable[[], PermitConfig]] = {
    "dict": lambda: PermitConfig.model_validate({"token": TOKEN, "log": {"json": False}}),
    "logger-config": lambda: PermitConfig(
        token=TOKEN, log=LoggerConfig.model_validate({"json": True})
    ),
    "parsed": lambda: PermitConfig.model_validate_json(
        f'{{"token": "{TOKEN}", "log": {{"json": true}}}}'
    ),
    "copied": lambda: PermitConfig.model_validate(
        {"token": TOKEN, "log": {"json": True}}
    ).model_copy(),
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
        close_client(client_class(config))

    assert caught == []
    assert config.log == LoggerConfig()


@pytest.mark.parametrize("client_class", CLIENT_CLASSES)
def test_the_setting_passed_as_a_client_option_neither_warns_nor_logs(
    client_class: type[Permit], sdk_records: list[SdkRecord]
) -> None:
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        close_client(client_class(token=TOKEN, log={"enable": True, "json": True}))

    assert caught == []
    assert sdk_records == []
