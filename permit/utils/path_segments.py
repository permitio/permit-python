"""Encode a key or id as one segment of a request's URL path."""

from urllib.parse import quote
from uuid import UUID

# Values that no percent-encoding keeps as one path segment of their own. URL parsers drop
# or resolve an empty, "." or ".." segment. The API decodes "%2F" back to "/" before it
# routes a request. With proxy_facts_via_pdp on, the PDP's facts proxy decodes the path
# once more and forwards what it decoded:
# - an encoded "?", "#" or "%" turns back into a character that cuts or splits the path;
# - a tab, LF or CR is dropped, so ".\t." becomes ".." and reaches another facts route, and
#   "alice\n" reaches the user "alice";
# - another control character fails the forwarded request or is dropped as well;
# - a backslash is forwarded raw, which a server may read as "/".
# No Permit key or id has any of these characters.
_UNSENDABLE_SEGMENTS = frozenset({"", ".", ".."})
_UNSENDABLE_CHARACTERS = frozenset("/?#%\\" + "".join(map(chr, range(0x20))) + "\x7f")
# What RFC 3986 allows in a path segment besides letters, digits and "-._~", which
# quote() never encodes. Left as they are, keys such as "document:doc-1" and
# "user@example.com" go on the wire byte for byte as the caller passed them.
_SEGMENT_SAFE = "!$&'()*+,;=:@"


def path_segment(value: str | UUID, *, name: str) -> str:
    """Percent-encode ``value``, a key or id, as one segment of a request's URL path.

    Every character RFC 3986 does not allow in a path segment is percent-encoded, such as
    a space, a ``|`` or an ``é``. The characters it allows are kept, so a valid key, an
    email or a ``"<type>:<key>"`` instance id is sent as it is.

    Args:
        value: The key or id, as the caller passed it. A UUID is sent in its standard form.
        name: The name of the argument ``value`` came from, for the error message.

    Returns:
        The path segment, to put between two ``/`` of the request's path.

    Raises:
        ValueError: If ``value`` is not a string or a UUID, is empty, ``"."`` or ``".."``,
            or has a ``/``, ``?``, ``#``, ``%``, backslash or control character (U+0000 to
            U+001F, or U+007F), or a lone surrogate (U+D800 to U+DFFF), which UTF-8 cannot
            encode.
    """
    if isinstance(value, UUID):
        return str(value)
    if not isinstance(value, str):
        # Reachable despite the annotation: users.sync() passes the "key" of a dict as is.
        # A ValueError, as for every other value that cannot be sent: one error to catch.
        kind = type(value).__name__  # type: ignore[unreachable]
        msg = f"{name} must be a key or id string, got {kind} {value!r}."
        raise ValueError(msg)  # noqa: TRY004
    if value in _UNSENDABLE_SEGMENTS or not _UNSENDABLE_CHARACTERS.isdisjoint(value):
        msg = (
            f"{name} must not be empty, '.' or '..', nor have a '/', '?', '#', '%', backslash "
            f"or control character, got {value!r}: it cannot be sent as one segment of the "
            f"request's URL path. Pass the key or id as the API returns it, not "
            f"percent-encoded."
        )
        raise ValueError(msg)
    try:
        return quote(value, safe=_SEGMENT_SAFE)
    except UnicodeEncodeError as error:
        # A ValueError already, but one that names neither the argument nor the value.
        msg = (
            f"{name} must not have a lone surrogate, got {value!r}: UTF-8 cannot encode "
            f"{value[error.start : error.end]!r}, so it cannot be sent in the request's URL path."
        )
        raise ValueError(msg) from error
