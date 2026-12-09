import contextlib
import contextvars
import threading
import warnings

from loguru import logger

from permit.config import PermitConfig
from permit.utils.sdk_logger import PACKAGE, sdk_logger
from permit.utils.sync import _CallSite

PERMIT_MODULE = PACKAGE

# The names Python's logging module also accepts, and the ones the Node SDK's logger uses.
_LEVEL_ALIASES = {"WARN": "WARNING", "FATAL": "CRITICAL"}

# Set while a client derives another from itself (`Permit.wait_for_sync`): the derived
# client keeps the process's log settings instead of applying its own again.
keep_log_settings: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "permit_keep_log_settings", default=False
)

# The unknown level names already warned about, so a process that creates a client per
# request warns once per name.
_warned_levels: set[str] = set()
_warned_levels_lock = threading.Lock()

LOG_AS_JSON_DEPRECATED = (
    "log.log_as_json (json) is deprecated and will be removed in permit 4.0. It has no effect: "
    "remove it from the log settings. For JSON logs, replace loguru's default sink with a "
    "serialized one: logger.remove(), then logger.add(sys.stderr, serialize=True)."
)


def configure_logger(config: PermitConfig, *, created_at: _CallSite | None = None) -> None:
    """Apply the `log` settings of `config` to the SDK's log records.

    The settings are process-wide, as loguru's logger is: the client created last decides
    whether the SDK logs, and the last one created with `log.enable` True decides the level
    and the label, for every client. The SDK adds no sink and leaves the application's sinks
    and levels alone, so its records are written wherever loguru writes the application's,
    in the format of those sinks.

    - `log.enable` False calls `logger.disable("permit")`, so nothing is logged. True
      undoes that call with `logger.enable("permit")` if an earlier client made it, and
      otherwise leaves loguru's switches alone, so a `logger.disable` the application made
      for the package or one of its modules still applies. Undoing it also drops every
      `logger.disable` set for the package or one of its modules, before or since, and
      overrides an application-wide `logger.disable("")` for the SDK's records.
    - `log.level` drops the SDK's records below that severity before they reach any sink.
    - `log.label` is put in brackets before each message.
    - `log.log_as_json` (`json`) is deprecated, not applied, and removed in permit 4.0:
      loguru serializes per sink. When the configuration sets it, to True or False, a
      `DeprecationWarning` that says so is issued at `created_at`. For JSON output, the
      application replaces loguru's default sink with a serialized one: `logger.remove()`,
      then `logger.add(sys.stderr, serialize=True)`.

    Whatever the settings, the API key in `config.token` is replaced with `[REDACTED]` in
    every message the SDK logs, in the messages and error bodies of the exceptions it
    raises, and in the aiohttp objects those exceptions carry. So are the user name and
    password of a URL in a message the SDK logs, except in the forms the README lists.

    `log.level` is a level name, in any case, or a loguru severity number. An unknown one
    does not fail client creation: the SDK logs a warning that names the value, once per
    process, and uses INFO.

    While `keep_log_settings` is set (`Permit.wait_for_sync` deriving a client), only the
    key is registered for redaction: the process's log settings stay as they are, and
    `log.log_as_json` issues no warning.

    Args:
        config: The SDK configuration.
        created_at: The line a deprecation warning is attributed to: the line that created
            the client, from `permit.utils.sync.creation_site`. None attributes it to the
            line that called this function.

    Warns:
        DeprecationWarning: When `config.log` sets `log_as_json`, which permit 4.0 removes.
    """
    sdk_logger.redact(config.token)
    if keep_log_settings.get():
        return
    if "log_as_json" in config.log.__fields_set__:
        if created_at is None:
            warnings.warn(LOG_AS_JSON_DEPRECATED, DeprecationWarning, stacklevel=2)
        else:
            created_at.warn(LOG_AS_JSON_DEPRECATED, DeprecationWarning)
    if not config.log.enable:
        sdk_logger.disable()
        return
    level_no = _level_no(config.log.level)
    if level_no is None:
        sdk_logger.enable(min_level_no=logger.level("INFO").no, label=config.log.label)
        with _warned_levels_lock:
            if config.log.level in _warned_levels:
                return
            _warned_levels.add(config.log.level)
        sdk_logger.warning(
            f"Unknown log level {config.log.level!r} in the Permit SDK config (log.level), "
            "so the SDK logs at INFO. Use trace, debug, info, success, warning, error or "
            "critical, or a level added with loguru's logger.level()."
        )
        return
    sdk_logger.enable(min_level_no=level_no, label=config.log.label)


def _level_no(level: str) -> int | None:
    level = level.strip()
    # A severity number, as loguru accepts it (pydantic turns `10` into "10"). isdecimal,
    # not isdigit: it is true for exactly the digits int() reads, and "²" is not one.
    if level.isdecimal():
        return int(level)
    upper = level.upper()
    # loguru's level names are case-sensitive: try the name as given first, so a level the
    # application added in lower case is found, then the upper-case name of a built-in one.
    for name in (level, _LEVEL_ALIASES.get(upper, upper)):
        with contextlib.suppress(ValueError):
            return logger.level(name).no
    return None
