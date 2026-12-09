import contextlib
import re
import threading
from collections import Counter
from collections.abc import Callable, Generator
from typing import Literal, TypeAlias
from urllib.parse import urlsplit, urlunsplit

from loguru import logger
from yarl import URL

REDACTED = "[REDACTED]"
# The settings whose URL the SDK's requests go to.
UrlSetting: TypeAlias = Literal["api_url", "pdp"]
# The default of each setting, which the error for a URL that does not parse gives as an example.
_EXAMPLE_URLS: dict[UrlSetting, str] = {
    "api_url": "https://api.permit.io",
    "pdp": "http://localhost:7766",
}
# What the client's start-up line, and the warning a client may issue as it is created, show
# in place of an `api_url` or `pdp` that every request refuses (see `url_refusal`).
CREDENTIALS_HIDDEN = "<url with credentials hidden>"
# A secret shorter than this is not redacted: replacing a short value such as "token" in
# every message would mangle the SDK's own text. Permit API keys are far longer.
MIN_SECRET_LENGTH = 12
# The user name and password of a URL in a text: from the "//" that starts the URL's
# authority, after a ":" ("https://") or at the start of a word ("//host" after whitespace,
# a quote, "(", "<", "[", "=" or ","), to the last "@" before its host. The search stops
# only where a host can end ("/", "?", "#"), at whitespace and at a double quote, so a
# password that holds any other character, unescaped, is replaced whole: brackets, a
# backslash, or "[REDACTED]" where the API key was the user name or the password and was
# replaced first. A "/" ends every search, so no two overlap, and the time grows linearly
# with the length of the text. A password holding "/", "?" or "#" unescaped is not found.
_URL_USERINFO = re.compile(r"""(?:(?<=:)|(?<![^\s"'(<=\[,]))//[^\s/?#"]*@""")
# The package whose records loguru's logger.enable() and logger.disable() switch on and off.
PACKAGE = "permit"

# A message, or a function that builds it, for a message costly to build: it is called
# only for a record that some sink will receive.
Message: TypeAlias = str | Callable[[], str]


class SdkLogger:
    """Logs the SDK's own records to loguru's logger, applying the SDK's `log` settings.

    Each record reaches loguru from the SDK module that logged it, so
    `logger.disable("permit")`, `logger.enable("permit")` and the application's sinks treat
    it as a record of that module. On the way, this drops records below the minimum
    severity. For a record loguru passes on, the message is then built, prefixed with the
    label and has every registered API key, and the user name and password of each URL in
    it that `redact_url_userinfo` recognises, replaced with `[REDACTED]`; for one it drops,
    while the package is disabled or below every sink's level, none of that is done.

    Its settings are process-wide, like loguru's logger. Until `enable` is called, it
    keeps every record and adds no label.
    """

    def __init__(self) -> None:
        self._min_level_no = 0
        self._label = ""
        # Whether `disable` called logger.disable("permit") after the last `enable`.
        self._disabled_package = False
        # Held while the loguru switch and `_disabled_package` change together, so two
        # clients created at once in different threads leave them consistent.
        self._switch_lock = threading.Lock()
        self._secrets_lock = threading.Lock()
        # The secret attributes below are replaced, never mutated: a thread that logs while
        # another registers a secret reads either the old value or the new one, and a copy
        # of `vars()` taken before a change still holds the state from before it.
        # The secrets `redact` registered, for the life of the process.
        self._lasting: frozenset[str] = frozenset()
        # The secrets of the `redacting` blocks running now, each with how many of them
        # registered it.
        self._scoped: Counter[str] = Counter()
        # Both of the above, longest first: where one secret contains another, such as a
        # key and a prefix of it, the whole of the longer one is replaced, not just the
        # shorter part.
        self._secrets: tuple[str, ...] = ()

    def disable(self) -> None:
        """Stop loguru from passing on any record of the package: `logger.disable("permit")`."""
        with self._switch_lock:
            logger.disable(PACKAGE)
            self._disabled_package = True

    def enable(self, *, min_level_no: int, label: str) -> None:
        """Keep the records from `min_level_no` up, with `label` before each message.

        If `disable` was called since the last `enable`, this undoes it with
        `logger.enable("permit")`, which also drops every `logger.disable` set for a module
        of the package and overrides an application-wide `logger.disable("")` for its
        records. Otherwise it leaves loguru's switches alone, so those still apply.

        Args:
            min_level_no: The loguru severity number below which records are dropped.
            label: The text put in brackets before each message; an empty string adds none.
        """
        with self._switch_lock:
            self._min_level_no = min_level_no
            self._label = label
            if self._disabled_package:
                logger.enable(PACKAGE)
                self._disabled_package = False

    def redact(self, secret: str) -> None:
        """Replace `secret` with `[REDACTED]` in every record logged from now on.

        The secret without its leading and trailing whitespace is replaced too: a key read
        from a file or an environment variable may end with a space, which an HTTP server
        that echoes the key back has stripped. So is each in lower case: aiohttp lower-cases
        some of the server text it puts in its error messages, such as a Content-Type.

        Args:
            secret: A credential, such as an API key. A secret shorter than
                `MIN_SECRET_LENGTH` without its surrounding whitespace is ignored.
        """
        forms = _secret_forms(secret)
        with self._secrets_lock:
            if not forms.issubset(self._lasting):
                self._lasting = self._lasting.union(forms)
                self._rebuild_secrets()

    @contextlib.contextmanager
    def redacting(self, secret: str) -> Generator[None, None, None]:
        """Replace `secret` with `[REDACTED]`, as `redact` does, while the block runs.

        For a credential the SDK holds for one call only, such as the end user's Elements
        token: everything the SDK logs, and every exception it builds, during the call has
        it replaced, and once the call ends the secret is dropped, so the registered secrets
        do not grow with each call. Blocks may run at once, in threads or tasks, with the
        same secret: it stays registered until the last of them ends. A secret `redact`
        registered stays registered.

        Args:
            secret: The credential. A secret shorter than `MIN_SECRET_LENGTH` without its
                surrounding whitespace is ignored.

        Yields:
            None, once the secret is registered; the block runs with it registered.
        """
        forms = _secret_forms(secret)
        with self._secrets_lock:
            self._scoped = self._scoped + Counter(forms)
            self._rebuild_secrets()
        try:
            yield
        finally:
            with self._secrets_lock:
                # Counter subtraction keeps only the secrets still counted above zero.
                self._scoped = self._scoped - Counter(forms)
                self._rebuild_secrets()

    def _rebuild_secrets(self) -> None:
        """Work out `_secrets` again. The caller holds `_secrets_lock`."""
        self._secrets = tuple(sorted(self._lasting.union(self._scoped), key=len, reverse=True))

    def scrub(self, text: str) -> str:
        """Return `text` with every registered secret replaced with `[REDACTED]`.

        Args:
            text: Any text the SDK logs or puts in an exception.

        Returns:
            The text without any registered secret.
        """
        for secret in self._secrets:
            text = text.replace(secret, REDACTED)
        return text

    def scrub_bytes(self, data: bytes) -> bytes:
        """Return `data` with every registered secret, UTF-8 encoded, replaced.

        Args:
            data: Bytes a server sent, such as an HTTP line an aiohttp error keeps.

        Returns:
            The bytes without any registered secret.
        """
        for secret in self._secrets:
            data = data.replace(secret.encode(), REDACTED.encode())
        return data

    def debug(self, message: Message) -> None:
        """Log `message` with severity DEBUG."""
        self._log("DEBUG", message)

    def warning(self, message: Message) -> None:
        """Log `message` with severity WARNING."""
        self._log("WARNING", message)

    def error(self, message: Message) -> None:
        """Log `message` with severity ERROR."""
        self._log("ERROR", message)

    def _log(self, level: str, message: Message) -> None:
        if logger.level(level).no < self._min_level_no:
            return
        label = self._label
        # depth=2 skips this method and the one that called it, so loguru attributes the
        # record to the SDK module that logged it. lazy=True: loguru calls the function
        # only once its enabled and level checks pass, so a record it drops is never built
        # or scrubbed. The message is the argument of "{}", so braces in it are kept.
        logger.opt(depth=2, lazy=True).log(level, "{}", lambda: self._render(message, label))

    def _render(self, message: Message, label: str) -> str:
        text = message if isinstance(message, str) else message()
        if label:
            text = f"[{label}] {text}"
        # After the label goes on, so a key in the label is replaced too.
        return redact_url_userinfo(self.scrub(text))


def _secret_forms(secret: str) -> set[str]:
    """The forms of `secret` the SDK replaces, as `SdkLogger.redact` says; none if too short."""
    trimmed = secret.strip()
    if len(trimmed) < MIN_SECRET_LENGTH:
        return set()
    return {secret, trimmed, secret.lower(), trimmed.lower()}


def _may_hold_credentials(url: str) -> bool:
    """Whether `url` holds an `@`, which marks a user name or password, or does not parse.

    The `@` is looked for in the whole text, because a parser does not always find the
    credentials it marks: `http://user:12345/x@host` parses as host `user`, port 12345, and
    `user:password@host:7766`, without `//`, as a relative URL. A URL that does not parse
    counts too, rather than going to aiohttp, whose error for it shows the URL. The parse
    error, whose text may hold part of the URL, is not kept.
    """
    if "@" in url:
        return True
    try:
        URL(url)
    except ValueError:
        return True
    return False


def url_refusal(setting: UrlSetting, url: str) -> str | None:
    """The message of the `ValueError` every request to `url`, the SDK's `setting`, raises.

    The SDK authenticates with the API key, which it sends in its `Authorization` header,
    and cannot send a user name or password in a URL as well. A URL that holds an `@`
    anywhere, or that does not parse as a URL, is refused, so no form of credentials
    reaches aiohttp, whose errors would show them.

    A client works the message out once, when it is created, and raises it first thing in
    each request. No frame of a refused request then holds the URL in a local variable, for
    a traceback that shows each frame's values to print.

    Args:
        setting: The setting `url` comes from. The message names it.
        url: The setting's value. The message never shows it, nor any part of it.

    Returns:
        The message, or None for a URL the requests may go to.
    """
    if not _may_hold_credentials(url):
        return None
    if "@" in url:
        return (
            f"{setting} holds an '@', which in a URL marks a user name or password, so the SDK "
            f"sent no request. The SDK authenticates with the API key and cannot send "
            f"credentials in a URL. Set {setting} to the server's URL with no user name or "
            f"password in it."
        )
    return (
        f"{setting} does not parse as a URL, so the SDK sent no request. Set {setting} to a "
        f"URL such as {_EXAMPLE_URLS[setting]}: check its host and port, and the brackets "
        f"around an IPv6 host."
    )


def shown_url(url: str) -> str:
    """`url`, the SDK's `api_url` or `pdp`, as the SDK shows it before any request.

    A URL that the requests refuse (see `url_refusal`) is shown as
    `<url with credentials hidden>`, and any other as it is.
    """
    return CREDENTIALS_HIDDEN if _may_hold_credentials(url) else url


def without_userinfo(url: str) -> str:
    """`url` without a user name or password.

    For a URL of a `SimpleHttpClient` built without a `url_setting`, which may carry
    credentials for aiohttp to send, in a log line or an exception message. It never
    raises, and a URL it can't parse comes back as `<invalid URL>`. A URL whose password
    holds `/`, `?` or `#` unescaped, where the parser ends the host, as in
    `http://user:pass/word@host`, comes back unchanged, and so does one without `//`, as in
    `user:password@host:7766`.
    """
    try:
        parts = urlsplit(url)
    except ValueError:
        return "<invalid URL>"
    if "@" not in parts.netloc:
        return url
    return urlunsplit(parts._replace(netloc=parts.netloc.rpartition("@")[2]))


def redact_url_userinfo(text: str) -> str:
    """`text` with the user name and password of its URLs replaced with `[REDACTED]`.

    `https://user:password@host/path` becomes `https://[REDACTED]@host/path`, and so does a
    URL without a scheme, `//user:password@host`, at the start of a word. The user name and
    password are taken to be the text between `//` and the last `@` before the next `/`,
    `?`, `#` (where a URL's host ends), whitespace or double quote. The SDK applies it to
    every message it logs: aiohttp's error text and a response's body may each hold a URL
    with credentials, such as a redirect's `Location`, and so may the request URL of a
    `SimpleHttpClient` built without a `url_setting`. The SDK's own requests never carry
    any: they refuse an `api_url` or `pdp` that may hold them (see `url_refusal`).

    Two forms are not recognised and stay as written: a password that holds `/`, `?` or
    `#` unescaped, as in `http://user:pass/word@host`, which cannot be told from a host
    followed by a path that holds an email address; and a URL without `//`, as in
    `user:password@host:7766`.

    Args:
        text: Any text.

    Returns:
        The text without the user name and password of any URL in it that it recognises.
    """
    return _URL_USERINFO.sub(f"//{REDACTED}@", text)


sdk_logger = SdkLogger()
