"""Check the wheel and the sdist that a build wrote to a directory.

Type checkers read permit's annotations only when py.typed is in the installed
package, and see the blocking client as blocking only through _sync_types.pyi.
Neither is a .py file, so a packaging change can drop them without any import
failing. Both artifacts must hold them: the wheel, and the sdist, since a wheel
built from the sdist (pip install --no-binary, a distribution's packager) holds
only what the sdist does.

Nor may either one ship a package other than permit: permit 2.8.3's wheel
installed a top-level `tests` package, which shadowed the consumer's own `tests`
module. [tool.uv.build-backend] in pyproject.toml keeps it out now. The wheel's
top level, which is what lands in site-packages, may hold only permit/ and its
permit-<version>.dist-info. Every sdist entry must sit under the permit-<version>/
directory the sdist is named after; below it, the files are metadata and docs,
and the only directory is permit/.

The release build in python-sdk-publish.yml runs this on the files it publishes,
and the compatibility job in test.yml on each pull request's build.

Usage:
    python check_dist_contents.py DIST

Exit status: 0 when both artifacts pass; 1 when DIST does not hold exactly one
wheel and one sdist, or either one fails a check or cannot be read; 2 on a wrong
number of arguments.
"""

from __future__ import annotations

import sys
import tarfile
import zipfile
from pathlib import Path

REQUIRED = ("permit/py.typed", "permit/_sync_types.pyi")
TITLE = "Wrong distribution contents"


def annotation_text(text: str) -> str:
    """Escapes text for a workflow command, so a newline in it cannot start another command."""
    return text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def error(title: str, message: str) -> None:
    """Prints an error annotation, which GitHub shows on the run and the job."""
    print(f"::error title={title}::{annotation_text(message)}")


def contents_problems(
    artifact: Path, names: set[str], top_level: set[str], allowed: set[str]
) -> list[str]:
    """What is wrong with an artifact whose paths, relative to its root, are `names`.

    Args:
        artifact: The wheel or sdist, named in each problem.
        names: Every path in the artifact, relative to its root.
        top_level: The directories (and, for a wheel, files) at that root.
        allowed: The entries of `top_level` the artifact may hold.

    Returns:
        One line for the required files it lacks and one for what it may not hold.
    """
    problems = []
    missing = [path for path in REQUIRED if path not in names]
    if missing:
        problems.append(f"{artifact.name} is missing {missing}")
    unexpected = sorted(top_level - allowed)
    if unexpected:
        problems.append(f"{artifact.name} holds {unexpected}; only {sorted(allowed)} may ship")
    return problems


def wheel_problems(wheel: Path) -> list[str]:
    """What is wrong with the wheel: its top level may hold only permit/ and its .dist-info."""
    with zipfile.ZipFile(wheel) as wheel_file:
        names = set(wheel_file.namelist())
    # permit-<version>-<tags>.whl installs permit-<version>.dist-info.
    dist_info = "-".join(wheel.name.split("-")[:2]) + ".dist-info"
    top_level = {name.split("/")[0] for name in names}
    return contents_problems(wheel, names, top_level, {"permit", dist_info})


def sdist_problems(sdist: Path) -> list[str]:
    """What is wrong with the sdist: all of it under its root, and no directory but permit/."""
    root = sdist.name.removesuffix(".tar.gz")
    with tarfile.open(sdist) as sdist_file:
        entries = sdist_file.getnames()
    outside = sorted(name for name in entries if name.split("/")[0] != root)
    if outside:
        return [f"{sdist.name} holds {outside} outside its {root}/ directory"]
    names = {name.partition("/")[2] for name in entries}
    top_level = {name.split("/")[0] for name in names if "/" in name}
    return contents_problems(sdist, names, top_level, {"permit"})


def check(dist: Path) -> int:
    """Checks the one wheel and the one sdist in `dist` and prints the outcome.

    Returns:
        The exit status described in the module docstring.
    """
    wheels = sorted(dist.glob("*.whl"))
    sdists = sorted(dist.glob("*.tar.gz"))
    if len(wheels) != 1 or len(sdists) != 1:
        found = [path.name for path in wheels + sdists]
        error(TITLE, f"expected one wheel and one sdist in {dist}, found {found}")
        return 1
    status = 0
    for artifact, problems_of in ((wheels[0], wheel_problems), (sdists[0], sdist_problems)):
        try:
            problems = problems_of(artifact)
        except (OSError, zipfile.BadZipFile, tarfile.TarError) as err:
            problems = [f"cannot read {artifact.name}: {err}"]
        for problem in problems:
            error(TITLE, problem)
        if problems:
            status = 1
        else:
            print(f"{artifact.name} ships {' and '.join(REQUIRED)} and no package beside permit")
    return status


def main(argv: list[str]) -> int:
    """Runs the check on the command line's DIST; returns the exit status."""
    if len(argv) != 1:
        error("Usage", "check_dist_contents.py DIST")
        return 2
    return check(Path(argv[0]))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
