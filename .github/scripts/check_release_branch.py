"""Check that a release's tagged commit is on the branch its major version is released from.

The branch-check job of python-sdk-publish.yml runs this before the build. A release tag
can name any commit, and a release from a commit its branch never merged would ship code
that no pull request into that branch reviewed, so this fails such a release before
anything is built or uploaded.

Each major version is released from one branch: every major from MAIN_MAJOR on from
`main`, and each older major listed in MAINTENANCE_BRANCHES from its own branch (3.x,
which gets security fixes for 12 months after 4.0.0, from `release/3.x`). A tag of any
other major fails. The tag is `vX.Y.Z`, optionally followed by `aN`, `bN` or `rcN`, then
`.postN`, then `.devN`, with no leading zero in any number: a version as PEP 440 normalizes
it, such as `v4.0.0rc1` or `v4.0.0.post1`, and the form check_release_version.py accepts.
Any other tag fails.

The check fetches that branch from `origin` into `refs/remotes/origin/BRANCH`, by its full
name: git reads a short name such as `origin/main` as a tag of that name first, and the
release's checkout fetches every tag. It fails when `origin` has no such branch.

The newest release from `main` keeps the repository's Latest label, so a release from a
maintenance branch must not take it. For such a release the check asks GitHub, with
`gh api graphql`, whether this release is Latest, and fails when it is. `gh` reads its
token from GH_TOKEN; the release's read-only token is enough.

When GITHUB_OUTPUT is set and the release passes, it writes `branch=BRANCH`, the branch
the release is from, to the file GITHUB_OUTPUT names: the publish workflow's release
announcement says whether the release is from `main` or a maintenance branch.

With --docs, it decides instead whether a run of docs-deploy.yml on REF deploys the API
reference site, which documents the newest release from `main`. A run on `main` deploys
it, and so does a run on the tag of a release this check passes from `main`. A run on the
tag of a major version a maintenance branch releases deploys nothing and passes, whatever
its commit. Any other ref fails, as does a tag this check fails. It writes `deploy=true`
or `deploy=false` to the file GITHUB_OUTPUT names, which the workflow reads.

Usage:
    python check_release_branch.py TAG SHA REPOSITORY
    python check_release_branch.py --docs REF SHA REPOSITORY

SHA is the tagged commit's full hash, or REF's with --docs, and REPOSITORY is
`owner/name`. Run it in a clone whose `origin` is that repository.

Exit status: 0 when SHA is on TAG's branch and a maintenance release is not Latest, or,
with --docs, when the run deploys or skips the site; 1 when TAG is not a release tag or
names a major version no branch releases, when `origin` has no such branch, when SHA is
not on it, when a maintenance release is Latest, or, with --docs, when REF is neither
`main` nor a tag; 2 on a wrong number of arguments, a SHA or REPOSITORY not in its form,
GITHUB_OUTPUT unset with --docs, GITHUB_OUTPUT not writable, or a git or gh command that
failed or answered something else.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

MAIN = "main"
# The first major version released from main. When main moves to a new major, the old
# one gets a branch here if it still gets releases; docs-deploy.yml, which runs this
# with --docs, then skips its tags.
MAIN_MAJOR = 4
MAINTENANCE_BRANCHES: dict[int, str] = {3: "release/3.x"}

# A number with no leading zero, which would name another version than the text says
# (int("03") is 3). [0-9] rather than \d, which also matches the digits of other scripts.
NUMBER = r"(?:0|[1-9][0-9]*)"
# The release tag's form, as check_release_version.py and the build job read it, matched
# against the whole string: a version as PEP 440 normalizes it, so the tag is the version
# PyPI publishes. A fourth number, as in v4.0.0.1, would publish a final release, 4.0.0.1,
# from a commit that declares 4.0.0.
TAG = re.compile(
    rf"v(?P<major>{NUMBER})\.{NUMBER}\.{NUMBER}"
    rf"(?:(?:a|b|rc){NUMBER})?(?:\.post{NUMBER})?(?:\.dev{NUMBER})?"
)
MAIN_REF = f"refs/heads/{MAIN}"
TAG_REF = "refs/tags/"
SHA = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
REPOSITORY = re.compile(
    r"(?P<owner>[A-Za-z0-9][A-Za-z0-9-]*)/(?P<name>[A-Za-z0-9._][A-Za-z0-9._-]*)"
)
# Asks whether a release is the repository's Latest. The tag goes in as a variable, never
# into the query text.
IS_LATEST_QUERY = (
    "query($owner: String!, $name: String!, $tag: String!) "
    "{ repository(owner: $owner, name: $name) { release(tagName: $tag) { isLatest } } }"
)
# git ls-remote --exit-code exits 2 when the remote has no matching ref.
NO_MATCHING_REF = 2


# Why a release fails the check: the error annotation's title and its message.
Failure = tuple[str, str]


class CommandError(Exception):
    """A git or gh command failed or answered something this check cannot read."""


def annotation_text(text: str) -> str:
    """Escapes text for a workflow command, so a newline in it cannot start another command."""
    return text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def error(title: str, message: str) -> None:
    """Prints an error annotation, which GitHub shows on the run and the job."""
    print(f"::error title={title}::{annotation_text(message)}")


def release_branch(major: int) -> str | None:
    """The branch releases of this major version come from, or None when none does."""
    if major >= MAIN_MAJOR:
        return MAIN
    return MAINTENANCE_BRANCHES.get(major)


def run(*command: str) -> subprocess.CompletedProcess[str]:
    """Runs a command in the current directory and returns its exit status and output.

    Raises:
        CommandError: The command is not on PATH.
    """
    executable = shutil.which(command[0])
    if executable is None:
        msg = f"{command[0]} is not on PATH"
        raise CommandError(msg)
    return subprocess.run(  # noqa: S603 - git and gh, with arguments this script checked
        [executable, *command[1:]], capture_output=True, text=True, check=False
    )


def failure(completed: subprocess.CompletedProcess[str], what: str) -> CommandError:
    """A CommandError that says what failed, with the command's exit status and stderr."""
    detail = completed.stderr.strip() or completed.stdout.strip() or "no output"
    return CommandError(f"{what} exited {completed.returncode}: {detail}")


def check_on_branch(tag: str, sha: str, branch: str) -> Failure | None:
    """Why the release fails when `origin` has no `branch` or `sha` is not on it, else None.

    Raises:
        CommandError: A git command failed.
    """
    head = f"refs/heads/{branch}"
    remote = f"refs/remotes/origin/{branch}"
    listed = run("git", "ls-remote", "--exit-code", "origin", head)
    if listed.returncode == NO_MATCHING_REF:
        message = (
            f"The release tag {tag!r} is released from {branch}, which this repository "
            f"does not have. Create {branch} and release from a commit on it."
        )
        return "Release branch missing", message
    if listed.returncode != 0:
        raise failure(listed, f"git ls-remote origin {head}")
    fetched = run("git", "fetch", "--no-tags", "origin", f"+{head}:{remote}")
    if fetched.returncode != 0:
        raise failure(fetched, f"git fetch origin {head}")
    ancestor = run("git", "merge-base", "--is-ancestor", sha, remote)
    if ancestor.returncode == 1:
        message = (
            f"The release tag {tag!r} names {sha}, which is not on {branch}. Tag a commit "
            f"on {branch}: releases of this major version come from there."
        )
        return f"Release not from {branch}", message
    if ancestor.returncode != 0:
        raise failure(ancestor, f"git merge-base --is-ancestor {sha} {remote}")
    return None


def check_not_latest(tag: str, branch: str, repository: re.Match[str]) -> Failure | None:
    """Why the release of `tag`, from maintenance branch `branch`, fails when it is Latest.

    Returns:
        The failure, or None when the release is not the repository's Latest release.

    Raises:
        CommandError: gh failed, or did not answer true or false.
    """
    answer = run(
        "gh",
        "api",
        "graphql",
        "-f",
        f"query={IS_LATEST_QUERY}",
        "-f",
        f"owner={repository['owner']}",
        "-f",
        f"name={repository['name']}",
        "-f",
        f"tag={tag}",
        "--jq",
        ".data.repository.release.isLatest",
    )
    if answer.returncode != 0:
        raise failure(answer, "gh api graphql (is the release Latest)")
    is_latest = answer.stdout.strip()
    if is_latest == "true":
        message = (
            f"The release {tag!r}, from {branch}, is marked Latest, which the newest "
            f"release from {MAIN} keeps. Mark that release Latest (gh release edit "
            "<its tag> --latest), then re-run this job."
        )
        return "Maintenance release is Latest", message
    if is_latest != "false":
        msg = (
            f"gh api graphql answered {is_latest!r}, not true or false, when asked "
            f"whether the release {tag!r} is Latest"
        )
        raise CommandError(msg)
    return None


def check(tag: str, sha: str, repository: str) -> int:
    """Checks the release and prints the outcome.

    Returns:
        The exit status described in the module docstring.
    """
    tagged = TAG.fullmatch(tag)
    if tagged is None:
        error(
            "Invalid release tag",
            f"{tag!r} is not a release tag: use vX.Y.Z, optionally with a PEP 440 suffix "
            "such as rc1 or .post1.",
        )
        return 1
    major = int(tagged["major"])
    branch = release_branch(major)
    if branch is None:
        releases = [f"{MAIN} releases {MAIN_MAJOR}.x and later"]
        releases += [f"{b} releases {m}.x" for m, b in sorted(MAINTENANCE_BRANCHES.items())]
        error(
            "No release branch",
            f"The release tag {tag!r} names major version {major}, which no branch "
            f"releases: {', and '.join(releases)}.",
        )
        return 1
    named = REPOSITORY.fullmatch(repository)
    if SHA.fullmatch(sha) is None or named is None:
        error(
            "Usage",
            f"SHA must be a full commit hash and REPOSITORY owner/name; got {sha!r} "
            f"and {repository!r}",
        )
        return 2
    try:
        failed = check_on_branch(tag, sha, branch)
        if failed is None and branch != MAIN:
            failed = check_not_latest(tag, branch, named)
    except CommandError as err:
        error(
            "Release branch check did not run",
            f"{err}\nThe check decided nothing about this release. Re-run this job on the same "
            "tag once the cause above is fixed or has passed; for a token error, check the "
            "step's GH_TOKEN.",
        )
        return 2
    if failed is not None:
        error(*failed)
        return 1
    if branch == MAIN:
        print(f"{sha} is on {branch}, which releases {tag!r}.")
    else:
        print(f"{sha} is on {branch}, which releases {tag!r}, and the release is not Latest.")
    return 0


def check_docs(ref: str, sha: str, repository: str) -> tuple[int, bool]:
    """Checks whether a docs-deploy.yml run on REF deploys the site, and prints the outcome.

    Returns:
        The exit status described in the module docstring, and whether the run deploys.
    """
    if ref == MAIN_REF:
        print(f"A run on {MAIN} deploys the site.")
        return 0, True
    if not ref.startswith(TAG_REF):
        error(
            "Not a release from main",
            f"Deploy Docs deploys the site from {MAIN} or from the tag of a release from "
            f"{MAIN}, and {ref!r} is neither.",
        )
        return 1, False
    tag = ref.removeprefix(TAG_REF)
    tagged = TAG.fullmatch(tag)
    branch = None if tagged is None else MAINTENANCE_BRANCHES.get(int(tagged["major"]))
    if branch is not None:
        print(
            f"{tag!r} is released from {branch}, and the site documents the newest release "
            f"from {MAIN}, so this run does not deploy it."
        )
        return 0, False
    status = check(tag, sha, repository)
    return status, status == 0


def main_docs(argv: list[str]) -> int:
    """Runs check_docs on REF, SHA and REPOSITORY, writes its outcome to GITHUB_OUTPUT.

    Returns:
        The exit status described in the module docstring.
    """
    output = os.environ.get("GITHUB_OUTPUT", "")
    if len(argv) != 3 or not output:  # noqa: PLR2004 - REF, SHA and REPOSITORY
        error("Usage", "check_release_branch.py --docs REF SHA REPOSITORY, with GITHUB_OUTPUT set")
        return 2
    ref, sha, repository = argv
    status, deploys = check_docs(ref, sha, repository)
    try:
        with Path(output).open("a", encoding="utf-8") as outputs:
            outputs.write(f"deploy={str(deploys).lower()}\n")
    except OSError as err:
        error("Outcome not written", f"cannot write GITHUB_OUTPUT: {err}")
        return 2
    return status


def main(argv: list[str]) -> int:
    """Runs the check on the command line's TAG, SHA and REPOSITORY; returns the exit status."""
    if argv[:1] == ["--docs"]:
        return main_docs(argv[1:])
    if len(argv) != 3:  # noqa: PLR2004 - TAG, SHA and REPOSITORY
        error("Usage", "check_release_branch.py TAG SHA REPOSITORY")
        return 2
    tag, sha, repository = argv
    status = check(tag, sha, repository)
    output = os.environ.get("GITHUB_OUTPUT", "")
    tagged = TAG.fullmatch(tag)
    if status != 0 or not output or tagged is None:
        return status
    try:
        with Path(output).open("a", encoding="utf-8") as outputs:
            outputs.write(f"branch={release_branch(int(tagged['major']))}\n")
    except OSError as err:
        error("Outcome not written", f"cannot write GITHUB_OUTPUT: {err}")
        return 2
    return status


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
