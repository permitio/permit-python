"""Tests for check_release_branch.py and what else lets 3.x be released from release/3.x.

The script fails a release whose tagged commit is not on the branch the tag's major
version is released from: main for 4.x and later, release/3.x for 3.x. It also fails a
release from release/3.x that is marked Latest. These tests run it against a planted
origin, a bare repository standing in for GitHub with a clone of it as the release's
checkout, and with a stand-in for gh that answers whether the release is Latest. The
later tests read the workflows with yq (mikefarah v4): they check that no job of the
publish workflow runs after a job it needs failed, and they run its step that calls the
script, the step of Deploy Docs that runs it with --docs, and the step of security.yml that
starts the weekly scan of release/3.x, against the planted origin and the stand-in gh, and
check that the release tag checks of the publish workflow accept the same tags. They need
bash, git and yq on PATH.

The tests and parameters marked release_3x need 3.x to be released from release/3.x;
main drops them when 3.x support ends (CONTRIBUTING.md, "Releasing a 3.x security fix").

Run with:
uv run --only-dev pytest -c .github/scripts/pytest.ini .github/scripts/test_check_release_branch.py
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

SCRIPT = Path(__file__).parent / "check_release_branch.py"
REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = REPO_ROOT / ".github" / "workflows"
CHECK_STEP = "Check that the tagged commit is on its release branch"
REPOSITORY = "permitio/permit-python"

sys.path.insert(0, str(Path(__file__).parent))

import check_release_branch  # noqa: E402 - importable only once sys.path has its directory

NOT_ON_BRANCH = "::error title=Release not from {branch}::"
INVALID_TAG = "::error title=Invalid release tag::"
NO_BRANCH = "::error title=No release branch::"
NOT_A_RELEASE = "::error title=Not a release from main::"
MISSING_BRANCH = "::error title=Release branch missing::"
LATEST = "::error title=Maintenance release is Latest::"
DID_NOT_RUN = "::error title=Release branch check did not run::"
# Ends the message of every check that did not run, after the command's error.
DECIDED_NOTHING = (
    "The check decided nothing about this release. Re-run this job on the same tag once the "
    "cause above is fixed or has passed; for a token error, check the step's GH_TOKEN."
)
USAGE = "::error title=Usage::"

# Records each call's arguments, one JSON list a line, in GH_ARGS, prints GH_STDOUT and
# exits GH_EXIT.
GH_STAND_IN = """\
import json
import os
import sys

with open(os.environ["GH_ARGS"], "a", encoding="utf-8") as log:
    log.write(json.dumps(sys.argv[1:]) + "\\n")
sys.stdout.write(os.environ.get("GH_STDOUT", ""))
sys.exit(int(os.environ.get("GH_EXIT", "0")))
"""


def tool(name: str) -> str:
    path = shutil.which(name)
    if path is None:
        pytest.fail(f"{name} is not on PATH; these tests need it")
    return path


def stand_in(bin_dir: Path, name: str, source: str) -> None:
    bin_dir.mkdir(exist_ok=True)
    path = bin_dir / name
    path.write_text(f"#!{sys.executable}\n{source}", encoding="utf-8")
    path.chmod(0o755)


class Origin:
    """A bare repository standing in for GitHub, and a clone of it as the release's checkout.

    `work` builds the history and pushes it; `check` clones the bare repository as the
    release's checkout does and runs the script there, with a stand-in gh on PATH.
    """

    def __init__(self, tmp_path: Path) -> None:
        self.tmp_path = tmp_path
        self.bin = tmp_path / "bin"
        stand_in(self.bin, "gh", GH_STAND_IN)
        self.gh_args = tmp_path / "gh-args.jsonl"
        self.env = {
            "PATH": f"{self.bin}{os.pathsep}{os.environ['PATH']}",
            "HOME": str(tmp_path),
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@example.com",
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@example.com",
            "GH_ARGS": str(self.gh_args),
        }
        self.bare = tmp_path / "origin.git"
        self.work = tmp_path / "work"
        self.checkout = tmp_path / "checkout"
        self.git(tmp_path, "init", "-q", "--bare", "-b", "main", str(self.bare))
        self.git(tmp_path, "clone", "-q", str(self.bare), str(self.work))
        # A clone of an empty repository starts on the branch git's config names.
        self.git(self.work, "symbolic-ref", "HEAD", "refs/heads/main")

    def git(self, cwd: Path, *args: str) -> str:
        completed = subprocess.run(  # noqa: S603 - git builds the planted repositories
            [tool("git"), *args], cwd=cwd, env=self.env, capture_output=True, text=True, check=True
        )
        return completed.stdout.strip()

    def commit(self, message: str) -> str:
        self.git(self.work, "commit", "-q", "--allow-empty", "-m", message)
        return self.git(self.work, "rev-parse", "HEAD")

    def branch(self, name: str) -> None:
        """Starts `name` at the work clone's HEAD and checks it out."""
        self.git(self.work, "checkout", "-q", "-b", name)

    def publish(self, *refspecs: str) -> None:
        self.git(self.work, "push", "-q", "origin", *refspecs)

    def clone(self, tagged: str) -> None:
        """Clones as the release's checkout does, with no remote-tracking branch left."""
        self.git(self.tmp_path, "clone", "-q", "--no-checkout", str(self.bare), str(self.checkout))
        self.git(self.checkout, "checkout", "-q", "--detach", tagged)
        # actions/checkout, with fetch-depth: 0, fetches every branch; the check must not
        # rely on that, so the clone's own remote-tracking branches are removed first.
        refs = self.git(self.checkout, "for-each-ref", "--format=%(refname)", "refs/remotes/")
        for ref in refs.split():
            self.git(self.checkout, "update-ref", "--no-deref", "-d", ref)

    def check(
        self,
        tag: str,
        tagged: str,
        *,
        gh_stdout: str = "false\n",
        gh_exit: int = 0,
        github_output: Path | None = None,
    ) -> subprocess.CompletedProcess[str]:
        """Runs the script in a fresh checkout for the release of `tagged` with `tag`.

        GITHUB_OUTPUT is set to `github_output`, or unset when it is None.
        """
        self.clone(tagged)
        env = {**self.env, "GH_STDOUT": gh_stdout, "GH_EXIT": str(gh_exit)}
        if github_output is not None:
            env["GITHUB_OUTPUT"] = str(github_output)
        return subprocess.run(  # noqa: S603 - runs the script under test with this Python
            [sys.executable, str(SCRIPT), tag, tagged, REPOSITORY],
            env=env,
            cwd=self.checkout,
            capture_output=True,
            text=True,
            check=False,
        )

    def gh_calls(self) -> list[list[str]]:
        if not self.gh_args.exists():
            return []
        lines = self.gh_args.read_text(encoding="utf-8").splitlines()
        return [json.loads(line) for line in lines]


@pytest.fixture
def origin(tmp_path: Path) -> Origin:
    return Origin(tmp_path)


def with_release_branch(origin: Origin) -> tuple[str, str]:
    """Plants main with a commit after release/3.x was cut from it, and one on release/3.x.

    Returns:
        The commit on main only and the commit on release/3.x only.
    """
    origin.commit("release 3.2.0")
    origin.branch("release/3.x")
    on_release_branch = origin.commit("a security fix for 3.x")
    origin.git(origin.work, "checkout", "-q", "main")
    on_main = origin.commit("4.0.0")
    origin.publish("main", "release/3.x")
    return on_main, on_release_branch


# --- which branch releases which major -------------------------------------------------


@pytest.mark.parametrize(
    ("major", "branch"),
    [
        (4, "main"),
        (5, "main"),
        (40, "main"),
        pytest.param(3, "release/3.x", marks=pytest.mark.release_3x),
        (2, None),
        (1, None),
        (0, None),
    ],
)
def test_each_major_is_released_from_one_branch(major: int, branch: str | None) -> None:
    assert check_release_branch.release_branch(major) == branch


# --- the check against a planted origin --------------------------------------------------


def test_a_main_release_on_main_passes_without_asking_whether_it_is_latest(
    origin: Origin,
) -> None:
    tagged = origin.commit("release 4.0.0")
    origin.commit("a later commit on main")
    origin.publish("HEAD:main")

    result = origin.check("v4.0.0", tagged, gh_exit=1)

    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout == f"{tagged} is on main, which releases 'v4.0.0'.\n"
    assert origin.gh_calls() == []


@pytest.mark.release_3x
def test_a_3x_release_on_release_3x_that_is_not_latest_passes(origin: Origin) -> None:
    _, on_release_branch = with_release_branch(origin)

    result = origin.check("v3.2.1", on_release_branch)

    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout == (
        f"{on_release_branch} is on release/3.x, which releases 'v3.2.1', "
        "and the release is not Latest.\n"
    )
    (call,) = origin.gh_calls()
    assert call == [
        "api",
        "graphql",
        "-f",
        f"query={check_release_branch.IS_LATEST_QUERY}",
        "-f",
        "owner=permitio",
        "-f",
        "name=permit-python",
        "-f",
        "tag=v3.2.1",
        "--jq",
        ".data.repository.release.isLatest",
    ]


@pytest.mark.parametrize(
    ("tag", "branch"),
    [("v4.0.1", "main"), pytest.param("v3.2.1", "release/3.x", marks=pytest.mark.release_3x)],
)
def test_a_release_that_passes_writes_the_branch_it_is_from(
    origin: Origin, tmp_path: Path, tag: str, branch: str
) -> None:
    on_main, on_release_branch = with_release_branch(origin)
    output = tmp_path / "github_output"

    result = origin.check(
        tag, on_main if branch == "main" else on_release_branch, github_output=output
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert output.read_text(encoding="utf-8") == f"branch={branch}\n"


def test_a_release_that_fails_writes_no_branch(origin: Origin, tmp_path: Path) -> None:
    _, on_release_branch = with_release_branch(origin)
    output = tmp_path / "github_output"

    result = origin.check("v4.0.1", on_release_branch, github_output=output)

    assert result.returncode == 1, result.stdout + result.stderr
    assert not output.exists()


def test_a_release_that_passes_exits_2_when_it_cannot_write_github_output(
    origin: Origin, tmp_path: Path
) -> None:
    tagged = origin.commit("release 4.0.0")
    origin.publish("HEAD:main")

    result = origin.check("v4.0.0", tagged, github_output=tmp_path)

    assert result.returncode == 2
    assert result.stdout.splitlines()[-1].startswith(
        "::error title=Outcome not written::cannot write GITHUB_OUTPUT: "
    )


@pytest.mark.release_3x
def test_the_commit_release_3x_was_cut_from_can_release_either_major(origin: Origin) -> None:
    cut_from = origin.commit("release 3.2.0")
    origin.branch("release/3.x")
    origin.commit("a security fix for 3.x")
    origin.git(origin.work, "checkout", "-q", "main")
    origin.commit("4.0.0")
    origin.publish("main", "release/3.x")

    # Both branches have it. The build job's version check then fails a tag that does not
    # name the version this commit declares.
    assert origin.check("v3.2.0", cut_from).returncode == 0
    shutil.rmtree(origin.checkout)
    assert origin.check("v4.0.0", cut_from).returncode == 0


@pytest.mark.parametrize("tag", ["v4.0.0", "v4.1.0rc1", "v5.0.0"])
def test_a_main_release_from_release_3x_fails(origin: Origin, tag: str) -> None:
    _, on_release_branch = with_release_branch(origin)

    result = origin.check(tag, on_release_branch)

    assert result.returncode == 1, result.stdout + result.stderr
    assert result.stdout == (
        f"{NOT_ON_BRANCH.format(branch='main')}The release tag {tag!r} names "
        f"{on_release_branch}, which is not on main. Tag a commit on main: releases of this "
        "major version come from there.\n"
    )


@pytest.mark.release_3x
@pytest.mark.parametrize("tag", ["v3.2.1", "v3.3.0.post1"])
def test_a_3x_release_from_main_fails(origin: Origin, tag: str) -> None:
    on_main, _ = with_release_branch(origin)

    result = origin.check(tag, on_main)

    assert result.returncode == 1, result.stdout + result.stderr
    assert result.stdout.startswith(
        f"{NOT_ON_BRANCH.format(branch='release/3.x')}The release tag {tag!r} names {on_main}, "
        "which is not on release/3.x."
    )
    assert origin.gh_calls() == []


def test_a_release_from_a_feature_branch_fails(origin: Origin) -> None:
    with_release_branch(origin)
    origin.branch("feature")
    tagged = origin.commit("only on a feature branch")
    origin.publish("feature")

    result = origin.check("v4.0.1", tagged)

    assert result.returncode == 1, result.stdout + result.stderr
    assert result.stdout.startswith(NOT_ON_BRANCH.format(branch="main"))


@pytest.mark.parametrize(
    ("tag", "branch"),
    [("v4.0.1", "main"), pytest.param("v3.2.1", "release/3.x", marks=pytest.mark.release_3x)],
)
def test_a_tag_named_after_the_remote_branch_does_not_stand_in_for_it(
    origin: Origin, tag: str, branch: str
) -> None:
    # git resolves the short name origin/main to refs/tags/origin/main before
    # refs/remotes/origin/main, and the checkout fetches every tag.
    with_release_branch(origin)
    origin.branch("feature")
    tagged = origin.commit("only on a feature branch")
    origin.publish("feature", f"{tagged}:refs/tags/origin/{branch}")

    result = origin.check(tag, tagged)

    assert result.returncode == 1, result.stdout + result.stderr
    assert result.stdout.startswith(NOT_ON_BRANCH.format(branch=branch))


@pytest.mark.release_3x
def test_a_3x_release_fails_when_release_3x_does_not_exist(origin: Origin) -> None:
    tagged = origin.commit("release 3.2.0")
    origin.publish("HEAD:main")

    result = origin.check("v3.2.1", tagged)

    assert result.returncode == 1, result.stdout + result.stderr
    assert result.stdout == (
        f"{MISSING_BRANCH}The release tag 'v3.2.1' is released from release/3.x, which this "
        "repository does not have. Create release/3.x and release from a commit on it.\n"
    )


@pytest.mark.release_3x
def test_a_3x_release_that_is_latest_fails(origin: Origin) -> None:
    _, on_release_branch = with_release_branch(origin)

    result = origin.check("v3.2.1", on_release_branch, gh_stdout="true\n")

    assert result.returncode == 1, result.stdout + result.stderr
    assert result.stdout == (
        f"{LATEST}The release 'v3.2.1', from release/3.x, is marked Latest, which the newest "
        "release from main keeps. Mark that release Latest (gh release edit <its tag> "
        "--latest), then re-run this job.\n"
    )


@pytest.mark.release_3x
@pytest.mark.parametrize(
    ("gh_stdout", "gh_exit", "detail"),
    [
        ("", 1, "gh api graphql (is the release Latest) exited 1: no output"),
        ("\n", 0, "gh api graphql answered '', not true or false"),
        ("null\n", 0, "gh api graphql answered 'null', not true or false"),
        ("True\n", 0, "gh api graphql answered 'True', not true or false"),
    ],
)
def test_a_3x_release_exits_2_when_gh_does_not_say_whether_it_is_latest(
    origin: Origin, gh_stdout: str, gh_exit: int, detail: str
) -> None:
    _, on_release_branch = with_release_branch(origin)

    result = origin.check("v3.2.1", on_release_branch, gh_stdout=gh_stdout, gh_exit=gh_exit)

    assert result.returncode == 2, result.stdout + result.stderr
    assert result.stdout.startswith(f"{DID_NOT_RUN}{detail}")
    assert result.stdout.endswith(f"%0A{DECIDED_NOTHING}\n")


def test_a_commit_the_checkout_does_not_have_exits_2(origin: Origin) -> None:
    tagged = origin.commit("release 4.0.0")
    origin.publish("HEAD:main")
    origin.clone(tagged)

    result = subprocess.run(  # noqa: S603 - runs the script under test with this Python
        [sys.executable, str(SCRIPT), "v4.0.0", "f" * 40, REPOSITORY],
        env=origin.env,
        cwd=origin.checkout,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 2, result.stdout + result.stderr
    assert result.stdout.startswith(
        f"{DID_NOT_RUN}git merge-base --is-ancestor {'f' * 40} refs/remotes/origin/main exited"
    )


def test_an_origin_git_cannot_read_exits_2(origin: Origin) -> None:
    tagged = origin.commit("release 4.0.0")
    origin.publish("HEAD:main")
    origin.clone(tagged)
    origin.git(origin.checkout, "remote", "set-url", "origin", str(origin.tmp_path / "gone.git"))

    result = subprocess.run(  # noqa: S603 - runs the script under test with this Python
        [sys.executable, str(SCRIPT), "v4.0.0", tagged, REPOSITORY],
        env=origin.env,
        cwd=origin.checkout,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 2, result.stdout + result.stderr
    assert result.stdout.startswith(f"{DID_NOT_RUN}git ls-remote origin refs/heads/main exited")
    assert result.stdout.endswith(f"%0A{DECIDED_NOTHING}\n")


# --- what the check refuses before it runs git -------------------------------------------


def run_script(
    tmp_path: Path, *args: str, github_output: str | None = None
) -> subprocess.CompletedProcess[str]:
    """Runs the script outside any repository, so a git command it should not run fails.

    GITHUB_OUTPUT is set to `github_output`, or unset when it is None, as it is set in CI.
    """
    env = {name: value for name, value in os.environ.items() if name != "GITHUB_OUTPUT"}
    if github_output is not None:
        env["GITHUB_OUTPUT"] = github_output
    return subprocess.run(  # noqa: S603 - runs the script under test with this Python
        [sys.executable, str(SCRIPT), *args],
        env=env,
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.parametrize(
    "tag",
    [
        "",
        "v",
        "4.0.0",
        "v4",
        "v4.0",
        "V4.0.0",
        "vv4.0.0",
        "release-4.0.0",
        "v4.0.0-rc.1",
        "v4.0.0+local",
        " v4.0.0",
        "v4.0.0 ",
        "v4.0.0\n",
        "v4.0.0\n::warning::a second command",
        "v٤.0.0",
        # A leading zero: int("03") is 3, so v03.2.1 would read as a 3.x release.
        "v03.2.1",
        "v04.0.0",
        "v00.1.0",
        "v4.01.0",
        "v4.0.01",
        # Not a version as PEP 440 normalizes it. A fourth number would publish a final
        # release, 4.0.0.1, from a commit that declares 4.0.0.
        "v4.0.0.1",
        "v4.0.0.0",
        "v4.0.0foo",
        "v4.0.0.",
        "v4.0.0rc",
        "v4.0.0c1",
        "v4.0.0rc01",
        "v4.0.0post1",
        "v4.0.0.post1rc1",
    ],
    ids=repr,
)
def test_a_tag_not_in_the_release_form_fails(tmp_path: Path, tag: str) -> None:
    result = run_script(tmp_path, tag, "0" * 40, REPOSITORY)

    assert result.returncode == 1
    assert result.stdout.startswith(INVALID_TAG)
    assert len(result.stdout.splitlines()) == 1, "the message must be one workflow command"


@pytest.mark.parametrize("tag", ["v2.9.9", "v1.0.0", "v0.1.0"])
def test_a_major_no_branch_releases_fails(tmp_path: Path, tag: str) -> None:
    result = run_script(tmp_path, tag, "0" * 40, REPOSITORY)

    major = tag[1]
    assert result.returncode == 1
    assert result.stdout.startswith(
        f"{NO_BRANCH}The release tag {tag!r} names major version {major}, which no branch "
        "releases: main releases 4.x and later"
    )
    assert len(result.stdout.splitlines()) == 1


@pytest.mark.parametrize(
    ("maintenance", "releases"),
    [
        ({}, "main releases 4.x and later"),
        ({3: "release/3.x"}, "main releases 4.x and later, and release/3.x releases 3.x"),
        (
            {3: "release/3.x", 2: "release/2.x"},
            (
                "main releases 4.x and later, and release/2.x releases 2.x, and release/3.x "
                "releases 3.x"
            ),
        ),
    ],
)
def test_the_message_for_a_major_no_branch_releases_names_the_branches_that_do(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    maintenance: dict[int, str],
    releases: str,
) -> None:
    monkeypatch.setattr(check_release_branch, "MAINTENANCE_BRANCHES", maintenance)

    assert check_release_branch.check("v1.0.0", "0" * 40, REPOSITORY) == 1
    assert capsys.readouterr().out == (
        f"{NO_BRANCH}The release tag 'v1.0.0' names major version 1, which no branch "
        f"releases: {releases}.\n"
    )


def test_with_no_maintenance_branch_a_3x_tag_fails_and_deploys_no_docs(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # What the end of 3.x support leaves (CONTRIBUTING.md, "Releasing a 3.x security fix").
    monkeypatch.setattr(check_release_branch, "MAINTENANCE_BRANCHES", {})

    assert check_release_branch.check("v3.2.1", "0" * 40, REPOSITORY) == 1
    assert check_release_branch.check_docs("refs/tags/v3.2.1", "0" * 40, REPOSITORY) == (1, False)

    message = (
        f"{NO_BRANCH}The release tag 'v3.2.1' names major version 3, which no branch "
        "releases: main releases 4.x and later.\n"
    )
    assert capsys.readouterr().out == message * 2


@pytest.mark.parametrize(
    ("sha", "repository"),
    [
        ("0" * 39, REPOSITORY),
        ("0" * 41, REPOSITORY),
        ("A" * 40, REPOSITORY),
        ("--all", REPOSITORY),
        ("0" * 40, "permit-python"),
        ("0" * 40, "permitio/permit-python/extra"),
        ("0" * 40, "-x/permit-python"),
        ("0" * 40, "permitio/-x"),
        ("0" * 40, "permitio/permit python"),
        ("0" * 40, ""),
    ],
)
def test_a_sha_or_repository_not_in_its_form_exits_2(
    tmp_path: Path, sha: str, repository: str
) -> None:
    result = run_script(tmp_path, "v4.0.0", sha, repository)

    assert result.returncode == 2
    assert result.stdout.startswith(USAGE)


@pytest.mark.parametrize("args", [[], ["v4.0.0"], ["v4.0.0", "0" * 40], ["a", "b", "c", "d"]])
def test_a_wrong_number_of_arguments_exits_2(tmp_path: Path, args: list[str]) -> None:
    result = run_script(tmp_path, *args)

    assert result.returncode == 2
    assert result.stdout == f"{USAGE}check_release_branch.py TAG SHA REPOSITORY\n"


@pytest.mark.parametrize(
    ("args", "github_output"),
    [
        (["refs/heads/main", "0" * 40, REPOSITORY], None),
        (["refs/heads/main", "0" * 40, REPOSITORY], ""),
        (["refs/heads/main", "0" * 40], "out"),
        (["refs/heads/main", "0" * 40, REPOSITORY, "extra"], "out"),
    ],
)
def test_docs_without_its_arguments_or_github_output_exits_2(
    tmp_path: Path, args: list[str], github_output: str | None
) -> None:
    output = github_output and str(tmp_path / github_output)
    result = run_script(tmp_path, "--docs", *args, github_output=output)

    assert result.returncode == 2
    assert result.stdout == (
        f"{USAGE}check_release_branch.py --docs REF SHA REPOSITORY, with GITHUB_OUTPUT set\n"
    )
    assert not (tmp_path / "out").exists()


def test_docs_exits_2_when_it_cannot_write_github_output(tmp_path: Path) -> None:
    result = run_script(
        tmp_path, "--docs", "refs/heads/main", "0" * 40, REPOSITORY, github_output=str(tmp_path)
    )

    assert result.returncode == 2
    assert result.stdout.startswith(
        "A run on main deploys the site.\n::error title=Outcome not written::cannot write "
        "GITHUB_OUTPUT: "
    )


def test_a_message_cannot_start_another_workflow_command() -> None:
    assert check_release_branch.annotation_text("50%\r\n::warning::x") == (
        "50%25%0D%0A::warning::x"
    )


# --- the publish workflow -------------------------------------------------------------


def read_workflow(path: Path) -> dict[str, Any]:
    completed = subprocess.run(  # noqa: S603 - yq reads the workflow file under test
        [tool("yq"), "-o=json", ".", str(path)],
        capture_output=True,
        text=True,
        check=True,
    )
    workflow: dict[str, Any] = json.loads(completed.stdout)
    return workflow


@pytest.fixture(scope="module")
def publish() -> dict[str, Any]:
    return read_workflow(WORKFLOWS / "python-sdk-publish.yml")


def branch_check_step(publish: dict[str, Any]) -> dict[str, Any]:
    steps: list[dict[str, Any]] = publish["jobs"]["branch-check"]["steps"]
    (step,) = [s for s in steps if s.get("name") == CHECK_STEP]
    return step


def test_the_branch_check_cannot_be_skipped_and_reads_the_whole_history(
    publish: dict[str, Any],
) -> None:
    job = publish["jobs"]["branch-check"]
    assert not {"if", "continue-on-error"} & job.keys()
    (checkout,) = [s for s in job["steps"] if "actions/checkout@" in s.get("uses", "")]
    assert checkout["with"] == {"fetch-depth": 0, "persist-credentials": False}
    step = branch_check_step(publish)
    assert not {"if", "continue-on-error"} & step.keys()
    # The token reads releases only: the job asks for nothing beyond the workflow's.
    assert "permissions" not in job
    assert publish["permissions"] == {"contents": "read"}
    # The tag reaches the shell through the environment, never as a template expression.
    assert step["env"] == {
        "RELEASE_TAG": "${{ github.event.release.tag_name }}",
        "GH_TOKEN": "${{ github.token }}",
    }
    assert "${{" not in step["run"]


def test_no_release_job_runs_after_a_job_it_needs_failed(publish: dict[str, Any]) -> None:
    # A job's `if:` that calls a status function, such as !cancelled(), replaces GitHub's
    # implicit success(): the build would run after a failed branch check, and the upload
    # after a failed Security Gate. A failed job with continue-on-error counts as passed.
    # The notify job alone runs whatever happened, to post it; no job needs it.
    for name, job in publish["jobs"].items():
        assert "continue-on-error" not in job, name
        assert "notify" not in job.get("needs", []), name
        if name != "notify":
            assert "if" not in job, name


def test_the_release_is_announced_after_pypi_has_it_with_the_branch_it_is_from(
    publish: dict[str, Any],
) -> None:
    job = publish["jobs"]["notify"]
    # It waits for every other job, and runs whatever their results, the run cancelled
    # included: release-slack.ts announces a release that passed and posts that one failed.
    assert job["needs"] == [name for name in publish["jobs"] if name != "notify"]
    assert job["if"] == "${{ always() }}"
    assert "permissions" not in job
    assert publish["jobs"]["branch-check"]["outputs"] == {
        "branch": f"${{{{ steps.{branch_check_step(publish)['id']}.outputs.branch }}}}"
    }
    (latest,) = [s for s in job["steps"] if s.get("name") == "Read the Latest release"]
    (post,) = [s for s in job["steps"] if s.get("name") == "Post the release to Slack"]
    assert post["run"] == "node .github/scripts/release-slack.ts"
    # A post Slack refuses fails this job, after the release is on PyPI.
    assert post["if"] == "${{ always() }}"
    assert "continue-on-error" not in post
    assert post["id"] == "post"
    assert post["env"] == {
        "BRANCH_CHECK_RESULT": "${{ needs.branch-check.result }}",
        "TESTS_RESULT": "${{ needs.test.result }}",
        "BUILD_RESULT": "${{ needs.build.result }}",
        "SCAN_RESULT": "${{ needs.scan.result }}",
        "PUBLISH_RESULT": "${{ needs.publish.result }}",
        "RELEASE_TAG": "${{ github.event.release.tag_name }}",
        "RELEASE_NAME": "${{ github.event.release.name }}",
        "RELEASE_URL": "${{ github.event.release.html_url }}",
        "RELEASE_PRERELEASE": "${{ github.event.release.prerelease }}",
        "RELEASE_BRANCH": "${{ needs.branch-check.outputs.branch }}",
        "LATEST_TAG": f"${{{{ steps.{latest['id']}.outputs.tag }}}}",
        "PERMITIO_RND_SLACK_WEBHOOK_URL": "${{ secrets.PERMITIO_RND_SLACK_WEBHOOK_URL }}",
    }


def test_the_release_alert_names_each_job_as_the_run_does(publish: dict[str, Any]) -> None:
    # release-slack.ts marks each job by the name the run's page shows, from the variable
    # the notify job gives it that job's result.
    source = (Path(__file__).parent / "release-slack.ts").read_text(encoding="utf-8")
    named = re.findall(r'\{ variable: "(\w+)", name: "([^"]+)" \}', source)
    (post,) = [s for s in publish["jobs"]["notify"]["steps"] if s.get("id") == "post"]
    expected = [
        (variable, publish["jobs"][match[1]]["name"])
        for variable, value in post["env"].items()
        if (match := re.fullmatch(r"\$\{\{ needs\.([\w-]+)\.result \}\}", value))
    ]
    assert named == expected
    assert len(named) == len(publish["jobs"]) - 1


@pytest.mark.parametrize(
    ("gh_stdout", "gh_exit", "output"), [("v4.1.0\n", 0, "tag=v4.1.0\n"), ("", 1, "")]
)
def test_the_announcement_reads_the_latest_release_tag(
    publish: dict[str, Any], tmp_path: Path, gh_stdout: str, gh_exit: int, output: str
) -> None:
    (step,) = [
        s for s in publish["jobs"]["notify"]["steps"] if s.get("name") == "Read the Latest release"
    ]
    assert step["continue-on-error"] is True
    origin = Origin(tmp_path)
    script = tmp_path / "step.sh"
    script.write_text(step["run"], encoding="utf-8")
    github_output = tmp_path / "github_output"
    github_output.touch()
    env = {
        **origin.env,
        "GITHUB_REPOSITORY": REPOSITORY,
        "GITHUB_OUTPUT": str(github_output),
        "GH_STDOUT": gh_stdout,
        "GH_EXIT": str(gh_exit),
    }

    result = subprocess.run(  # noqa: S603 - bash runs the workflow's own step script
        [tool("bash"), "--noprofile", "--norc", "-eo", "pipefail", str(script)],
        env=env,
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == gh_exit, result.stdout + result.stderr
    assert github_output.read_text(encoding="utf-8") == output
    assert origin.gh_calls() == [
        ["api", f"repos/{REPOSITORY}/releases/latest", "--jq", ".tag_name"]
    ]


def run_step_in_checkout(
    step: dict[str, Any], origin: Origin, sha: str, env: dict[str, str]
) -> subprocess.CompletedProcess[str]:
    """Runs the step as `shell: bash` does, in a fresh checkout of the planted origin at sha."""
    assert step["shell"] == "bash"
    origin.clone(sha)
    scripts = origin.checkout / ".github" / "scripts"
    scripts.mkdir(parents=True)
    shutil.copy(SCRIPT, scripts / SCRIPT.name)
    python = origin.bin / "python"
    python.write_text(f'#!/bin/sh\nexec "{sys.executable}" "$@"\n', encoding="utf-8")
    python.chmod(0o755)
    script = origin.tmp_path / "step.sh"
    script.write_text(step["run"], encoding="utf-8")
    return subprocess.run(  # noqa: S603 - bash runs the workflow's own step script
        [tool("bash"), "--noprofile", "--norc", "-eo", "pipefail", str(script)],
        env={**origin.env, "GITHUB_SHA": sha, "GITHUB_REPOSITORY": REPOSITORY, **env},
        cwd=origin.checkout,
        capture_output=True,
        text=True,
        check=False,
    )


def run_branch_check_step(
    publish: dict[str, Any], origin: Origin, tag: str, tagged: str
) -> subprocess.CompletedProcess[str]:
    env = {"RELEASE_TAG": tag, "GH_TOKEN": "planted", "GH_STDOUT": "false\n"}
    return run_step_in_checkout(branch_check_step(publish), origin, tagged, env)


@pytest.mark.release_3x
def test_the_step_passes_a_3x_release_from_release_3x(
    publish: dict[str, Any], origin: Origin
) -> None:
    _, on_release_branch = with_release_branch(origin)

    result = run_branch_check_step(publish, origin, "v3.2.1", on_release_branch)

    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.startswith(f"{on_release_branch} is on release/3.x")


@pytest.mark.parametrize("tag", ["v4.0.1", "v4.0.1 && echo injected"])
def test_the_step_fails_a_tag_the_script_rejects(
    publish: dict[str, Any], origin: Origin, tag: str
) -> None:
    _, on_release_branch = with_release_branch(origin)

    result = run_branch_check_step(publish, origin, tag, on_release_branch)

    assert result.returncode == 1, result.stdout + result.stderr
    assert result.stdout.startswith("::error title=")
    assert "injected\n" not in result.stdout


# --- the release tag's form --------------------------------------------------------------

SET_VERSION_STEP = "Set version from release tag"
# Records `uv version --frozen VERSION` and succeeds.
UV_STAND_IN = """\
import sys

sys.exit(0 if sys.argv[1:3] == ["version", "--frozen"] and len(sys.argv) == 4 else 97)
"""


@pytest.mark.parametrize(
    "tag",
    [
        "v4.0.0",
        "v3.2.1",
        "v0.0.0",
        "v10.20.30",
        "v4.0.10",
        "v4.0.0rc1",
        "v4.0.0.post1",
        "v4.0.0.dev0",
        "v4.0.0b2",
        "v4.0.0a1.post2.dev3",
        "v4.0.0.1",
        "v4.0.0foo",
        "v4.0.0.",
        "v4.0.0rc01",
        "v03.2.1",
        "v04.0.0",
        "v4.01.0",
        "v4.0.01",
        "v00.0.0",
        "v4.0",
        "v4.0.0-rc.1",
        "v4.0.0+local",
        "V4.0.0",
        "v4.0.0\nv4.0.0",
        "v٤.0.0",
    ],
    ids=repr,
)
def test_the_publish_workflow_reads_one_release_tag_form(
    publish: dict[str, Any], tmp_path: Path, tag: str
) -> None:
    # The branch check, the build's tag check and its step that writes the version
    # into pyproject.toml each read the tag; they must take and refuse the same ones.
    branch_check = run_script(tmp_path, tag, "0" * 40, REPOSITORY)
    pyproject = tmp_path / "pyproject.toml"
    pyproject.write_text('[project]\nname = "permit"\nversion = "4.0.0"\n', encoding="utf-8")
    version_check = subprocess.run(  # noqa: S603 - runs check_release_version.py
        [sys.executable, str(SCRIPT.with_name("check_release_version.py")), tag, str(pyproject)],
        capture_output=True,
        text=True,
        check=False,
    )
    (step,) = [s for s in publish["jobs"]["build"]["steps"] if s.get("name") == SET_VERSION_STEP]
    bin_dir = tmp_path / "bin"
    stand_in(bin_dir, "uv", UV_STAND_IN)
    script = tmp_path / "set-version.sh"
    script.write_text(step["run"], encoding="utf-8")
    set_version = subprocess.run(  # noqa: S603 - bash runs the workflow's own step script
        [tool("bash"), "--noprofile", "--norc", "-eo", "pipefail", str(script)],
        env={"PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "RELEASE_TAG": tag},
        capture_output=True,
        text=True,
        check=False,
    )

    refused = [
        result.stdout.startswith(INVALID_TAG)
        for result in (branch_check, version_check, set_version)
    ]
    assert refused in ([True] * 3, [False] * 3), (branch_check, version_check, set_version)
    assert set_version.returncode == (1 if refused[0] else 0), set_version.stderr


# --- Deploy Docs ------------------------------------------------------------------------

DOCS_STEP = "Check that this run deploys a release from main"


@pytest.fixture(scope="module")
def deploy_docs() -> dict[str, Any]:
    return read_workflow(WORKFLOWS / "docs-deploy.yml")


def docs_step(deploy_docs: dict[str, Any]) -> dict[str, Any]:
    steps: list[dict[str, Any]] = deploy_docs["jobs"]["release-check"]["steps"]
    (step,) = [s for s in steps if s.get("name") == DOCS_STEP]
    return step


def test_deploy_docs_deploys_only_what_the_release_check_passes(
    deploy_docs: dict[str, Any],
) -> None:
    job = deploy_docs["jobs"]["release-check"]
    assert not {"if", "continue-on-error"} & job.keys()
    (checkout,) = [s for s in job["steps"] if "actions/checkout@" in s.get("uses", "")]
    assert checkout["with"] == {"fetch-depth": 0, "persist-credentials": False}
    # It reads the repository and nothing else: main's history is public.
    assert job["permissions"] == {"contents": "read"}
    assert deploy_docs["permissions"] == {"contents": "read"}
    step = docs_step(deploy_docs)
    assert step["id"] == "check"
    assert not {"if", "continue-on-error", "env"} & step.keys()
    assert "${{" not in step["run"]
    assert job["outputs"] == {"deploy": "${{ steps.check.outputs.deploy }}"}
    build = deploy_docs["jobs"]["build"]
    assert build["needs"] == "release-check"
    assert build["if"] == "needs.release-check.outputs.deploy == 'true'"
    # The site goes out only through the build, so a skipped or failed check deploys nothing.
    deploy = deploy_docs["jobs"]["deploy"]
    assert deploy["needs"] == "build"
    assert "if" not in deploy
    assert set(deploy_docs["jobs"]) == {"release-check", "build", "deploy"}


@pytest.mark.parametrize(
    ("ref", "commit", "status", "deploys", "says"),
    [
        ("refs/heads/main", "main", 0, True, "A run on main deploys the site.\n"),
        ("refs/tags/v4.0.0", "main", 0, True, "{sha} is on main, which releases 'v4.0.0'.\n"),
        ("refs/tags/v40.1.0", "main", 0, True, "{sha} is on main, which releases 'v40.1.0'.\n"),
        pytest.param(
            "refs/tags/v3.2.1",
            "release",
            0,
            False,
            (
                "'v3.2.1' is released from release/3.x, and the site documents the newest "
                "release from main, so this run does not deploy it.\n"
            ),
            marks=pytest.mark.release_3x,
        ),
        # A 3.x tag deploys nothing wherever it is.
        pytest.param(
            "refs/tags/v3.2.1.post1",
            "main",
            0,
            False,
            "'v3.2.1.post1' is released from",
            marks=pytest.mark.release_3x,
        ),
        # The publish workflow fails each of these, so the site must not change either.
        ("refs/tags/v4.0.1", "release", 1, False, NOT_ON_BRANCH.format(branch="main")),
        ("refs/tags/v03.2.1", "release", 1, False, INVALID_TAG),
        ("refs/tags/v04.0.0", "main", 1, False, INVALID_TAG),
        ("refs/tags/v4.01.0", "main", 1, False, INVALID_TAG),
        ("refs/tags/vfoo", "main", 1, False, INVALID_TAG),
        ("refs/tags/v2.9.9", "main", 1, False, NO_BRANCH),
        ("refs/heads/release/3.x", "release", 1, False, NOT_A_RELEASE),
        ("refs/heads/feature", "main", 1, False, NOT_A_RELEASE),
        ("refs/pull/1/merge", "main", 1, False, NOT_A_RELEASE),
    ],
)
def test_deploy_docs_deploys_main_and_the_releases_from_main_only(
    deploy_docs: dict[str, Any],
    origin: Origin,
    ref: str,
    commit: str,
    status: int,
    *,
    deploys: bool,
    says: str,
) -> None:
    on_main, on_release_branch = with_release_branch(origin)
    sha = on_main if commit == "main" else on_release_branch
    output = origin.tmp_path / "github-output"

    result = run_step_in_checkout(
        docs_step(deploy_docs), origin, sha, {"GITHUB_REF": ref, "GITHUB_OUTPUT": str(output)}
    )

    assert result.returncode == status, result.stdout + result.stderr
    assert result.stdout.startswith(says.format(sha=sha)), result.stdout
    assert output.read_text(encoding="utf-8") == f"deploy={str(deploys).lower()}\n"
    assert origin.gh_calls() == []


# --- the weekly scan of release/3.x -----------------------------------------------------

START_STEP = "Start this workflow on release/3.x"


@pytest.fixture(scope="module")
def security() -> dict[str, Any]:
    return read_workflow(WORKFLOWS / "security.yml")


@pytest.mark.release_3x
def test_only_main_starts_the_release_3x_scan_and_runs_no_repository_code(
    security: dict[str, Any],
) -> None:
    job = security["jobs"]["release-3x"]
    # A copy of the job on release/3.x must not start its own workflow again.
    assert job["if"] == "github.ref == 'refs/heads/main'"
    assert job["permissions"] == {"actions": "write"}
    # No checkout and no action: nothing from the repository runs with the write token.
    (step,) = job["steps"]
    assert step["name"] == START_STEP
    assert "uses" not in step
    assert step["env"]["BRANCH"] == check_release_branch.MAINTENANCE_BRANCHES[3]
    assert "workflow_dispatch" in security["on"]
    assert "release-3x" in security["jobs"]["notify"]["needs"]


def run_start_step(
    security: dict[str, Any], origin: Origin, remote: Path, *, gh_exit: int = 0
) -> subprocess.CompletedProcess[str]:
    """Runs the step as `shell: bash` does, with `remote` standing in for GitHub."""
    (step,) = security["jobs"]["release-3x"]["steps"]
    assert step["shell"] == "bash"
    script = origin.tmp_path / "start.sh"
    script.write_text(step["run"], encoding="utf-8")
    env = {
        **origin.env,
        "GH_TOKEN": "planted",
        "REPO": REPOSITORY,
        "REMOTE": str(remote),
        "BRANCH": step["env"]["BRANCH"],
        "GH_EXIT": str(gh_exit),
    }
    return subprocess.run(  # noqa: S603 - bash runs the workflow's own step script
        [tool("bash"), "--noprofile", "--norc", "-eo", "pipefail", str(script)],
        env=env,
        cwd=origin.tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.release_3x
def test_the_release_3x_scan_starts_when_release_3x_exists(
    security: dict[str, Any], origin: Origin
) -> None:
    with_release_branch(origin)

    result = run_start_step(security, origin, origin.bare)

    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout == (
        "Started security.yml on release/3.x. That run posts its own results to Slack.\n"
    )
    assert origin.gh_calls() == [
        [
            "api",
            "--method",
            "POST",
            f"repos/{REPOSITORY}/actions/workflows/security.yml/dispatches",
            "-f",
            "ref=release/3.x",
        ]
    ]


@pytest.mark.release_3x
def test_the_release_3x_scan_fails_when_release_3x_does_not_exist(
    security: dict[str, Any], origin: Origin
) -> None:
    # The job's failure is what puts the release/3.x line in main's Slack message.
    origin.commit("release 3.2.0")
    origin.publish("HEAD:main")

    result = run_start_step(security, origin, origin.bare)

    assert result.returncode == 1, result.stdout + result.stderr
    assert result.stdout == (
        f"::error title=release/3.x not scanned::release/3.x does not exist on {origin.bare}, "
        "so it was not scanned.\n"
    )
    assert origin.gh_calls() == []


@pytest.mark.release_3x
def test_the_release_3x_scan_fails_when_the_remote_cannot_be_read(
    security: dict[str, Any], origin: Origin
) -> None:
    gone = origin.tmp_path / "gone.git"

    result = run_start_step(security, origin, gone)

    assert result.returncode == 1, result.stdout + result.stderr
    assert result.stdout.startswith(
        f"::error title=release/3.x not scanned::git ls-remote could not read {gone} (exit "
    )
    assert origin.gh_calls() == []


@pytest.mark.release_3x
def test_the_release_3x_scan_fails_when_github_does_not_start_it(
    security: dict[str, Any], origin: Origin
) -> None:
    with_release_branch(origin)

    result = run_start_step(security, origin, origin.bare, gh_exit=1)

    assert result.returncode == 1, result.stdout + result.stderr
    assert "Started" not in result.stdout
