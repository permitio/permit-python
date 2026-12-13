"""Check that a release tag names the version pyproject.toml declares.

The build job of python-sdk-publish.yml runs this before it builds, so a tag on
a commit that does not declare that version, such as a v3.1.0 tag put on main
before the release pull request merged, fails the release before anything is
built or uploaded. PyPI accepts each version once.

The tag is `vX.Y.Z`, optionally followed by `aN`, `bN` or `rcN`, then `.postN`, then
`.devN`, with no leading zero in any number: a version as PEP 440 normalizes it, such as
`v3.1.0rc1` or `v3.1.0.post1`, and the form the workflow's next step accepts and writes
into pyproject.toml.
A tag without the `v` fails: the pypi environment deploys only from tags matching
`v[0-9]*`, so such a release would build and then fail to publish. The tag's `X.Y.Z`
must equal, as text, the `X.Y.Z` that begins `[project].version`. The suffix is not
compared.

Usage:
    python check_release_version.py TAG PYPROJECT

Exit status: 0 when they agree; 1 when the tag is not in that form or names
another version; 2 on a wrong number of arguments, or when PYPROJECT cannot be
read or its `[project].version` does not begin with `X.Y.Z`.
"""

from __future__ import annotations

import re
import sys
import tomllib
from pathlib import Path

# A number with no leading zero, which would name another version than the text says.
# [0-9] rather than \d, which also matches the digits of other scripts.
NUMBER = r"(?:0|[1-9][0-9]*)"
# The same pattern as the publish workflow's own check of the tag, matched against the
# whole string: a version as PEP 440 normalizes it, so the tag is the version PyPI
# publishes. A fourth number, as in v3.1.0.1, would publish a final release, 3.1.0.1,
# from a commit that declares 3.1.0.
TAG_VERSION = re.compile(
    rf"{NUMBER}\.{NUMBER}\.{NUMBER}"
    rf"(?:(?:a|b|rc){NUMBER})?(?:\.post{NUMBER})?(?:\.dev{NUMBER})?"
)
RELEASE = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+")


class UnreadableProjectError(Exception):
    """PYPROJECT cannot be read, or declares no version this check can compare."""


def annotation_text(text: str) -> str:
    """Escapes text for a workflow command, so a newline in it cannot start another command."""
    return text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def error(title: str, message: str) -> None:
    """Prints an error annotation, which GitHub shows on the run and the job."""
    print(f"::error title={title}::{annotation_text(message)}")


def declared_release(pyproject: Path) -> tuple[str, str]:
    """The `[project].version` of PYPROJECT and the `X.Y.Z` it begins with.

    Raises:
        UnreadableProjectError: The file cannot be read or parsed, or its version is
            missing, not a string, or does not begin with `X.Y.Z`.
    """
    try:
        data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as err:
        msg = f"cannot read {pyproject}: {err}"
        raise UnreadableProjectError(msg) from err
    project = data.get("project")
    version = project.get("version") if isinstance(project, dict) else None
    if isinstance(version, str):
        release = RELEASE.match(version)
        if release is not None:
            return version, release.group()
    msg = f"{pyproject} declares no [project].version that begins with X.Y.Z (found {version!r})"
    raise UnreadableProjectError(msg)


def check(tag: str, pyproject: Path) -> int:
    """Compares the release tag with PYPROJECT's version and prints the outcome.

    Returns:
        The exit status described in the module docstring.
    """
    try:
        declared, release = declared_release(pyproject)
    except UnreadableProjectError as err:
        error("Unreadable project version", str(err))
        return 2
    if TAG_VERSION.fullmatch(tag) is not None:
        error(
            "Invalid release tag",
            f"{tag!r} has no v prefix. The pypi environment deploys only from tags matching "
            f"v[0-9]*, so this release would build and then fail to publish. Use v{tag}.",
        )
        return 1
    tagged = tag.removeprefix("v")
    tagged_release = RELEASE.match(tagged)
    if TAG_VERSION.fullmatch(tagged) is None or tagged_release is None:
        error(
            "Invalid release tag",
            f"{tag!r} is not a release tag: use vX.Y.Z, optionally with a PEP 440 suffix "
            "such as rc1 or .post1.",
        )
        return 1
    if tagged_release.group() != release:
        error(
            "Release tag does not match pyproject.toml",
            f"The release tag {tag!r} names version {tagged_release.group()}, but "
            f"{pyproject} at this commit declares {declared}. Bump the version in a pull "
            f"request (uv version --no-sync {tagged_release.group()}), merge it, and create "
            "the release with its tag on that commit.",
        )
        return 1
    print(f"The release tag {tag!r} matches version {declared} in {pyproject}.")
    return 0


def main(argv: list[str]) -> int:
    """Runs the check on the command line's TAG and PYPROJECT; returns the exit status."""
    if len(argv) != 2:  # noqa: PLR2004 - TAG and PYPROJECT
        error("Usage", "check_release_version.py TAG PYPROJECT")
        return 2
    tag, pyproject = argv
    return check(tag, Path(pyproject))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
