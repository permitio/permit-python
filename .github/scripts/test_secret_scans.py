"""Tests for the secret scans: their scripts and the workflow steps that run them.

The `Secret Scan` job of test.yml installs gitleaks with install-release-binary.sh, which
checks the release archive against a pinned SHA-256, and scans the commits a pull request
or a push adds with gitleaks-scan.sh. security.yml scans the whole history weekly with
gitleaks, whose findings go to code scanning, and with trufflehog-verified.sh, which fails
on a secret TruffleHog verified still works. These tests run the scripts: the installer on
archives they build and serve as file:// URLs, the scans in planted git repositories and
directories with stand-ins for gitleaks and TruffleHog that record how they were called
and write planted reports. They read the workflows with yq (mikefarah v4) and run the
install steps, the weekly gitleaks step, the step that summarises the audit for the weekly
Slack message and dependabot-queue.sh, with stand-ins for gitleaks, the audit's formatter
and gh. They check what the Slack posts get from the workflow; permitio/actions/slack-notify
words the posts. They need bash, git, jq, tar and curl on PATH.

Run with:
uv run --only-dev pytest -c .github/scripts/pytest.ini .github/scripts/test_secret_scans.py
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

SCRIPTS = Path(__file__).parent
REPO_ROOT = SCRIPTS.parents[1]
WORKFLOWS = REPO_ROOT / ".github" / "workflows"
INSTALL = SCRIPTS / "install-release-binary.sh"
SCAN = SCRIPTS / "gitleaks-scan.sh"
NO_COMMIT = "0" * 40
DID_NOT_RUN = "::error title=Secret scan did not run::"


def tool(name: str) -> str:
    path = shutil.which(name)
    if path is None:
        pytest.fail(f"{name} is not on PATH; these tests need it")
    return path


def bash(
    script: Path | str, args: list[str], env: dict[str, str], cwd: Path
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 - bash runs the script under test
        [tool("bash"), "--noprofile", "--norc", str(script), *args],
        env=env,
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
    )


def stand_in(bin_dir: Path, name: str, source: str) -> None:
    bin_dir.mkdir(exist_ok=True)
    path = bin_dir / name
    path.write_text(f"#!{sys.executable}\n{source}", encoding="utf-8")
    path.chmod(0o755)


# --- install-release-binary.sh ----------------------------------------------------


def archive(tmp_path: Path, members: dict[str, str]) -> tuple[str, str]:
    """A .tar.gz holding the members, as a file:// URL, and its SHA-256."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        for name, text in members.items():
            data = text.encode()
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = 0o644
            tar.addfile(info, io.BytesIO(data))
    path = tmp_path / "release.tar.gz"
    path.write_bytes(buffer.getvalue())
    return path.as_uri(), hashlib.sha256(buffer.getvalue()).hexdigest()


def install(tmp_path: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return bash(INSTALL, list(args), {"PATH": os.environ["PATH"]}, tmp_path)


GOOD_TOOL = "#!/bin/sh\necho scanner 1.2.3\n"


def test_install_puts_the_binary_in_the_directory_when_the_checksum_matches(
    tmp_path: Path,
) -> None:
    url, sha256 = archive(tmp_path, {"scanner": GOOD_TOOL, "LICENSE": "MIT"})
    bin_dir = tmp_path / "bin"

    result = install(tmp_path, url, sha256, "scanner", str(bin_dir))

    assert result.returncode == 0, result.stdout + result.stderr
    assert sorted(path.name for path in bin_dir.iterdir()) == ["scanner"]
    ran = subprocess.run(  # noqa: S603 - runs the binary the script installed
        [str(bin_dir / "scanner")], capture_output=True, text=True, check=True
    )
    assert ran.stdout == "scanner 1.2.3\n"


def test_install_refuses_an_archive_whose_checksum_differs(tmp_path: Path) -> None:
    url, sha256 = archive(tmp_path, {"scanner": GOOD_TOOL})
    other = hashlib.sha256(b"the archive the pin was taken from").hexdigest()
    bin_dir = tmp_path / "bin"

    result = install(tmp_path, url, other, "scanner", str(bin_dir))

    assert result.returncode == 1
    assert result.stdout == (
        f"::error title=Checksum mismatch::{url} has SHA-256 {sha256}, not the pinned {other}.\n"
    )
    assert not bin_dir.exists()


def test_install_fails_when_the_archive_holds_no_such_binary(tmp_path: Path) -> None:
    url, sha256 = archive(tmp_path, {"other": GOOD_TOOL})

    result = install(tmp_path, url, sha256, "scanner", str(tmp_path / "bin"))

    assert result.returncode == 1
    assert f"::error title=Install failed::{url} holds no scanner." in result.stdout
    assert not (tmp_path / "bin").exists()


def test_install_fails_when_the_download_fails(tmp_path: Path) -> None:
    url = (tmp_path / "missing.tar.gz").as_uri()

    result = install(tmp_path, url, "0" * 64, "scanner", str(tmp_path / "bin"))

    assert result.returncode == 1
    assert f"::error title=Install failed::Could not download {url}." in result.stdout


@pytest.mark.parametrize(
    "sha256", ["", "abc", "A" * 64, "g" * 64, "0" * 63, "0" * 65, f"{'0' * 64} "]
)
def test_install_exits_2_on_a_pin_that_is_not_a_sha256(tmp_path: Path, sha256: str) -> None:
    url, _ = archive(tmp_path, {"scanner": GOOD_TOOL})

    result = install(tmp_path, url, sha256, "scanner", str(tmp_path / "bin"))

    assert result.returncode == 2
    assert "is not a SHA-256" in result.stdout


@pytest.mark.parametrize("binary", ["", "dir/scanner", "../scanner"])
def test_install_exits_2_on_a_binary_that_is_not_a_file_name(tmp_path: Path, binary: str) -> None:
    url, sha256 = archive(tmp_path, {"scanner": GOOD_TOOL})

    result = install(tmp_path, url, sha256, binary, str(tmp_path / "bin"))

    assert result.returncode == 2
    assert "is not a file name" in result.stdout


def test_install_exits_2_on_the_wrong_number_of_arguments(tmp_path: Path) -> None:
    result = install(tmp_path, "https://example.invalid/a.tar.gz", "0" * 64, "scanner")

    assert result.returncode == 2
    assert result.stderr.startswith("usage: install-release-binary.sh")


# --- gitleaks-scan.sh ---------------------------------------------------------------

# Records its arguments in GITLEAKS_ARGS, copies FAKE_REPORT to --report-path, and exits
# with FAKE_EXIT.
FAKE_GITLEAKS = """\
import json
import os
import shutil
import sys

args = sys.argv[1:]
with open(os.environ["GITLEAKS_ARGS"], "w", encoding="utf-8") as log:
    json.dump(args, log)
report = args[args.index("--report-path") + 1]
shutil.copy(os.environ.get("FAKE_REPORT") or os.devnull, report)
sys.exit(int(os.environ.get("FAKE_EXIT", "0")))
"""


class Repo:
    """A git repository with a .gitleaks.toml and a stand-in gitleaks on PATH."""

    def __init__(self, tmp_path: Path) -> None:
        self.path = tmp_path / "repo"
        self.path.mkdir()
        self.bin_dir = tmp_path / "bin"
        stand_in(self.bin_dir, "gitleaks", FAKE_GITLEAKS)
        self.args_log = tmp_path / "gitleaks-args.json"
        self.git_env = {
            "PATH": os.environ["PATH"],
            "HOME": str(tmp_path),
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@example.com",
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@example.com",
        }
        self.git("init", "-q", "-b", "main")
        self.root = self.commit("root", {"README.md": "readme\n"})
        self.base = self.commit("config", {".gitleaks.toml": "[extend]\nuseDefault = true\n"})

    def git(self, *args: str) -> str:
        completed = subprocess.run(  # noqa: S603 - git builds the planted repository
            [tool("git"), *args],
            cwd=self.path,
            env=self.git_env,
            capture_output=True,
            text=True,
            check=True,
        )
        return completed.stdout.strip()

    def commit(self, message: str, files: dict[str, str]) -> str:
        for name, text in files.items():
            (self.path / name).write_text(text, encoding="utf-8")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", message)
        return self.git("rev-parse", "HEAD")

    def scan(
        self, events: dict[str, str], report: list[dict[str, Any]] | None = None, exit_code: int = 0
    ) -> subprocess.CompletedProcess[str]:
        env = {
            **self.git_env,
            "PATH": f"{self.bin_dir}{os.pathsep}{os.environ['PATH']}",
            "GITLEAKS_ARGS": str(self.args_log),
            "FAKE_EXIT": str(exit_code),
            **events,
        }
        if report is not None:
            planted = self.path.parent / "report.json"
            planted.write_text(json.dumps(report), encoding="utf-8")
            env["FAKE_REPORT"] = str(planted)
        return bash(SCAN, [], env, self.path)

    def gitleaks_args(self) -> list[str] | None:
        if not self.args_log.exists():
            return None
        args: list[str] = json.loads(self.args_log.read_text(encoding="utf-8"))
        return args


@pytest.fixture
def repo(tmp_path: Path) -> Repo:
    return Repo(tmp_path)


def log_opts(args: list[str] | None) -> str:
    assert args is not None, "gitleaks did not run"
    (value,) = [arg.removeprefix("--log-opts=") for arg in args if arg.startswith("--log-opts=")]
    return value


def test_a_pull_request_scans_its_base_to_its_head_with_the_repository_config(
    repo: Repo,
) -> None:
    head = repo.commit("change", {"app.py": "x = 1\n"})

    result = repo.scan({"BASE_SHA": repo.base, "HEAD_SHA": head, "BEFORE_SHA": ""})

    assert result.returncode == 0, result.stdout + result.stderr
    assert f"Scanning 1 commit(s): {repo.base}..{head}" in result.stdout
    args = repo.gitleaks_args()
    assert args is not None
    assert args == [
        "git",
        "--config",
        ".gitleaks.toml",
        "--redact",
        "--no-banner",
        f"--log-opts={repo.base}..{head}",
        "--exit-code",
        "99",
        "--report-format",
        "json",
        "--report-path",
        args[-1],
    ]


def test_a_push_scans_the_commits_it_adds(repo: Repo) -> None:
    first = repo.commit("one", {"a.py": "a = 1\n"})
    second = repo.commit("two", {"b.py": "b = 1\n"})

    result = repo.scan({"BEFORE_SHA": repo.base, "GITHUB_SHA": second})

    assert result.returncode == 0, result.stdout + result.stderr
    assert log_opts(repo.gitleaks_args()) == f"{repo.base}..{second}"
    assert f"Scanning 2 commit(s): {repo.base}..{second}" in result.stdout
    assert first != second


@pytest.mark.parametrize("before", ["", NO_COMMIT])
def test_with_no_pull_request_or_earlier_commit_it_scans_the_commit_alone(
    repo: Repo, before: str
) -> None:
    head = repo.commit("change", {"app.py": "x = 1\n"})

    result = repo.scan({"BASE_SHA": "", "BEFORE_SHA": before, "GITHUB_SHA": head})

    assert result.returncode == 0, result.stdout + result.stderr
    assert log_opts(repo.gitleaks_args()) == f"{head}^!"
    assert "Scanning 1 commit(s)" in result.stdout


def test_a_pull_request_range_wins_over_the_push_range(repo: Repo) -> None:
    head = repo.commit("change", {"app.py": "x = 1\n"})

    result = repo.scan(
        {"BASE_SHA": repo.root, "HEAD_SHA": head, "BEFORE_SHA": repo.base, "GITHUB_SHA": head}
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert log_opts(repo.gitleaks_args()) == f"{repo.root}..{head}"


def test_it_does_not_scan_without_the_config(repo: Repo) -> None:
    repo.git("rm", "-q", ".gitleaks.toml")
    head = repo.commit("drop the config", {})

    result = repo.scan({"BASE_SHA": repo.base, "HEAD_SHA": head})

    assert result.returncode == 2
    assert result.stdout.startswith(f"{DID_NOT_RUN}.gitleaks.toml is missing")
    assert repo.gitleaks_args() is None


def test_it_does_not_scan_a_range_git_cannot_read(repo: Repo) -> None:
    # gitleaks itself would scan nothing and pass.
    unknown = "a" * 40

    result = repo.scan({"BASE_SHA": unknown, "HEAD_SHA": repo.base})

    assert result.returncode == 2
    assert result.stdout.startswith(f"{DID_NOT_RUN}git cannot read the range {unknown}..")
    assert repo.gitleaks_args() is None


def test_it_does_not_scan_a_range_with_no_commit(repo: Repo) -> None:
    result = repo.scan({"BASE_SHA": repo.base, "HEAD_SHA": repo.base})

    assert result.returncode == 2
    assert f"{DID_NOT_RUN}The range {repo.base}..{repo.base} holds no commit." in result.stdout
    assert repo.gitleaks_args() is None


@pytest.mark.parametrize(
    ("events", "name"),
    [
        ({"BASE_SHA": "--output=/tmp/x", "HEAD_SHA": "HEAD"}, "BASE_SHA"),
        ({"BASE_SHA": "a" * 40, "HEAD_SHA": ""}, "HEAD_SHA"),
        ({"BEFORE_SHA": "main", "GITHUB_SHA": "a" * 40}, "BEFORE_SHA"),
        ({"BEFORE_SHA": "a" * 40, "GITHUB_SHA": "HEAD~1"}, "GITHUB_SHA"),
        ({}, "GITHUB_SHA"),
    ],
)
def test_it_takes_only_commit_ids_from_the_event(
    repo: Repo, events: dict[str, str], name: str
) -> None:
    result = repo.scan(events)

    assert result.returncode == 2
    assert result.stdout.startswith(f"{DID_NOT_RUN}{name} is ")
    assert repo.gitleaks_args() is None


def finding(**fields: object) -> dict[str, object]:
    base: dict[str, object] = {
        "RuleID": "github-pat",
        "Description": "A GitHub token",
        "File": "config.py",
        "StartLine": 3,
        "Commit": "0123456789abcdef0123456789abcdef01234567",
        "Fingerprint": "0123456789abcdef0123456789abcdef01234567:config.py:github-pat:3",
        "Secret": "REDACTED",
        "Match": "REDACTED",
    }
    return {**base, **fields}


PLANTED_SECRET = "ghp_" + "TheSecretItself"


def test_it_fails_on_a_finding_and_prints_where_it_is_without_the_secret(repo: Repo) -> None:
    head = repo.commit("change", {"app.py": "x = 1\n"})
    # Were the report not redacted, the secret still must not be printed.
    report = [
        finding(Secret=PLANTED_SECRET, Match=f"token = {PLANTED_SECRET}"),
        finding(
            RuleID="generic-api-key",
            Description="Line one\n100% sure",
            File="dir, with: odd%name.py",
            StartLine=12,
        ),
    ]

    result = repo.scan({"BASE_SHA": repo.base, "HEAD_SHA": head}, report, exit_code=99)

    assert result.returncode == 1
    assert PLANTED_SECRET not in result.stdout + result.stderr
    errors = [line for line in result.stdout.splitlines() if line.startswith("::error")]
    fingerprint = "0123456789abcdef0123456789abcdef01234567:config.py:github-pat:3"
    assert errors == [
        (
            "::error file=config.py,line=3,title=gitleaks github-pat::Commit 0123456789ab,"
            f" fingerprint {fingerprint}: A GitHub token"
        ),
        (
            "::error file=dir%2C with%3A odd%25name.py,line=12,title=gitleaks generic-api-key::"
            f"Commit 0123456789ab, fingerprint {fingerprint}: Line one%0A100%25 sure"
        ),
    ]
    assert "gitleaks found 2 secret(s)." in result.stdout
    # A fingerprint names the pull request's commit, which a squash merge replaces.
    advice = " ".join(result.stdout.split())
    assert "allowlist its exact value or its path in .gitleaks.toml" in advice
    assert "gitleaks:allow" in advice
    assert ".gitleaksignore is only for findings in commits already on main." in advice


@pytest.mark.parametrize("exit_code", [1, 2, 126])
def test_it_reports_a_gitleaks_failure_as_a_scan_that_did_not_run(
    repo: Repo, exit_code: int
) -> None:
    head = repo.commit("change", {"app.py": "x = 1\n"})

    result = repo.scan({"BASE_SHA": repo.base, "HEAD_SHA": head}, exit_code=exit_code)

    assert result.returncode == 2
    assert f"{DID_NOT_RUN}gitleaks exited {exit_code}." in result.stdout


# --- the workflows ------------------------------------------------------------------


def read_workflow(path: Path) -> dict[str, Any]:
    completed = subprocess.run(  # noqa: S603 - yq reads the workflow file under test
        [tool("yq"), "-o=json", ".", str(path)], capture_output=True, text=True, check=True
    )
    workflow: dict[str, Any] = json.loads(completed.stdout)
    return workflow


def steps_named(workflow: dict[str, Any], job: str, name: str) -> dict[str, Any]:
    (step,) = [s for s in workflow["jobs"][job]["steps"] if s.get("name") == name]
    found: dict[str, Any] = step
    return found


@pytest.fixture(scope="module")
def test_workflow() -> dict[str, Any]:
    return read_workflow(WORKFLOWS / "test.yml")


def test_the_secret_scan_job_scans_the_event_range_in_a_full_clone(
    test_workflow: dict[str, Any],
) -> None:
    job = test_workflow["jobs"]["gitleaks"]
    assert "if" not in job
    assert "continue-on-error" not in job
    assert "gitleaks" in test_workflow["jobs"]["ci"]["needs"]
    checkout = steps_named(test_workflow, "gitleaks", "Checkout")
    assert checkout["with"] == {"fetch-depth": 0, "persist-credentials": False}
    scan = steps_named(test_workflow, "gitleaks", "Scan the new commits")
    assert scan["run"] == ".github/scripts/gitleaks-scan.sh"
    assert scan["env"] == {
        "BASE_SHA": "${{ github.event.pull_request.base.sha }}",
        "HEAD_SHA": "${{ github.event.pull_request.head.sha }}",
        "BEFORE_SHA": "${{ github.event.before }}",
    }
    assert "if" not in scan
    assert "continue-on-error" not in scan
    steps = job["steps"]
    install = steps_named(test_workflow, "gitleaks", "Install gitleaks")
    assert steps.index(checkout) < steps.index(install) < steps.index(scan)


# The release archive each pinned scanner is installed from, by its version variable.
GITLEAKS = "GITLEAKS_VERSION"
TRUFFLEHOG_PIN = "TRUFFLEHOG_VERSION"
RELEASES = {
    GITLEAKS: (
        "https://github.com/gitleaks/gitleaks/releases/download/v{v}/gitleaks_{v}_linux_x64.tar.gz"
    ),
    TRUFFLEHOG_PIN: (
        "https://github.com/trufflesecurity/trufflehog/releases/download/v{v}/"
        "trufflehog_{v}_linux_amd64.tar.gz"
    ),
}


def installs() -> list[tuple[str, str, dict[str, Any]]]:
    """Each step that installs a pinned scanner: where, its version variable, the step."""
    found: list[tuple[str, str, dict[str, Any]]] = []
    for path in sorted(WORKFLOWS.glob("*.yml")):
        for job_id, job in read_workflow(path)["jobs"].items():
            for step in job.get("steps", []):
                found.extend(
                    (f"{path.name}: {job_id}", variable, step)
                    for variable in RELEASES
                    if variable in step.get("env", {})
                )
    return found


def test_every_workflow_installs_the_same_pinned_gitleaks() -> None:
    gitleaks = [(where, step) for where, variable, step in installs() if variable == GITLEAKS]
    assert [where for where, _ in gitleaks] == ["security.yml: gitleaks", "test.yml: gitleaks"]
    pins = {
        (step["env"]["GITLEAKS_VERSION"], step["env"]["GITLEAKS_SHA256"]) for _, step in gitleaks
    }
    assert len(pins) == 1, pins


def test_trufflehog_is_installed_by_the_weekly_scan_only() -> None:
    trufflehog = [where for where, variable, _ in installs() if variable == TRUFFLEHOG_PIN]
    assert trufflehog == ["security.yml: trufflehog"]


# Records the URL it was asked for and writes a file that is not the release archive.
FAKE_CURL = """\
import os
import sys

args = sys.argv[1:]
with open(os.environ["CURL_LOG"], "a", encoding="utf-8") as log:
    log.write(args[-1] + "\\n")
with open(args[args.index("-o") + 1], "w", encoding="utf-8") as out:
    out.write("not the release archive")
"""


@pytest.mark.parametrize(
    ("where", "variable", "step"), installs(), ids=[f"{w} {v}" for w, v, _ in installs()]
)
def test_the_install_step_downloads_the_pinned_release_and_checks_it(
    where: str, variable: str, step: dict[str, Any], tmp_path: Path
) -> None:
    assert set(step["env"]) == {variable, variable.replace("_VERSION", "_SHA256")}, where
    bin_dir = tmp_path / "fake-bin"
    stand_in(bin_dir, "curl", FAKE_CURL)
    curl_log = tmp_path / "curl.log"
    script = tmp_path / "step.sh"
    script.write_text(step["run"], encoding="utf-8")
    env = {
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "RUNNER_TEMP": str(tmp_path),
        "GITHUB_PATH": str(tmp_path / "github_path"),
        "CURL_LOG": str(curl_log),
        **{key: str(value) for key, value in step["env"].items()},
    }

    result = bash(script, [], env, REPO_ROOT)

    # The stand-in's file is not the archive the pin was taken from.
    assert result.returncode == 1, where
    assert "::error title=Checksum mismatch::" in result.stdout
    url = RELEASES[variable].format(v=step["env"][variable])
    assert curl_log.read_text(encoding="utf-8").splitlines() == [url]
    assert not (tmp_path / "bin").exists()


# --- trufflehog-verified.sh ---------------------------------------------------------

TRUFFLEHOG = SCRIPTS / "trufflehog-verified.sh"
TRUFFLEHOG_DID_NOT_COMPLETE = "::error title=TruffleHog scan did not complete::"
FINISHED = {"level": "info-0", "msg": "finished scanning", "chunks": 20440, "bytes": 16763617}

# Records its arguments in TRUFFLEHOG_ARGS, prints FAKE_RESULTS on stdout and FAKE_LOG on
# stderr, and exits with FAKE_EXIT.
FAKE_TRUFFLEHOG = """\
import json
import os
import sys

with open(os.environ["TRUFFLEHOG_ARGS"], "w", encoding="utf-8") as log:
    json.dump(sys.argv[1:], log)
sys.stdout.write(os.environ.get("FAKE_RESULTS", ""))
sys.stderr.write(os.environ.get("FAKE_LOG", ""))
sys.exit(int(os.environ.get("FAKE_EXIT", "0")))
"""


class TruffleHogRun:
    """Runs trufflehog-verified.sh against the stand-in TruffleHog."""

    def __init__(self, tmp_path: Path) -> None:
        self.bin_dir = tmp_path / "bin"
        stand_in(self.bin_dir, "trufflehog", FAKE_TRUFFLEHOG)
        self.args_log = tmp_path / "trufflehog-args.json"
        self.locations = tmp_path / "locations.txt"
        self.output = tmp_path / "github_output"
        self.repo = tmp_path / "repo"
        self.repo.mkdir()

    def run(
        self,
        results: list[dict[str, object]] | str,
        log: list[object],
        exit_code: int,
        *,
        locations: bool = True,
    ) -> subprocess.CompletedProcess[str]:
        lines = [entry if isinstance(entry, str) else json.dumps(entry) for entry in log]
        if not isinstance(results, str):
            results = "".join(json.dumps(result) + "\n" for result in results)
        env = {
            "PATH": f"{self.bin_dir}{os.pathsep}{os.environ['PATH']}",
            "TRUFFLEHOG_ARGS": str(self.args_log),
            "FAKE_RESULTS": results,
            "FAKE_LOG": "".join(line + "\n" for line in lines),
            "FAKE_EXIT": str(exit_code),
            "GITHUB_OUTPUT": str(self.output),
        }
        if locations:
            env["LOCATIONS_FILE"] = str(self.locations)
        return bash(TRUFFLEHOG, [], env, self.repo)

    def outputs(self) -> str:
        """What the script wrote to GITHUB_OUTPUT; empty when it wrote nothing."""
        return self.output.read_text(encoding="utf-8") if self.output.exists() else ""

    def located(self) -> list[str]:
        return self.locations.read_text(encoding="utf-8").splitlines()

    def args(self) -> list[str]:
        args: list[str] = json.loads(self.args_log.read_text(encoding="utf-8"))
        return args


@pytest.fixture
def trufflehog(tmp_path: Path) -> TruffleHogRun:
    return TruffleHogRun(tmp_path)


def verified(**fields: object) -> dict[str, object]:
    base: dict[str, object] = {
        "SourceMetadata": {
            "Data": {
                "Git": {
                    "commit": "fedcba9876543210fedcba9876543210fedcba98",
                    "file": "tests/conftest.py",
                    "line": 7,
                    "email": "someone <someone@example.com>",
                }
            }
        },
        "DetectorName": "Github",
        "Verified": True,
        "Raw": PLANTED_SECRET,
        "RawV2": f"{PLANTED_SECRET}:extra",
        "Redacted": "",
        "SecretParts": {"key": PLANTED_SECRET},
    }
    return {**base, **fields}


def test_trufflehog_scans_the_history_for_verified_secrets_only(
    trufflehog: TruffleHogRun,
) -> None:
    trufflehog.locations.write_text("left by an earlier run\n", encoding="utf-8")

    result = trufflehog.run([], [FINISHED], exit_code=0)

    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout == "TruffleHog found no verified secret in 20440 chunks, 16763617 bytes.\n"
    assert trufflehog.located() == []
    assert trufflehog.outputs() == "verified=0\n"
    assert trufflehog.args() == [
        "git",
        f"file://{trufflehog.repo.resolve()}",
        "--results=verified",
        "--json",
        "--no-update",
        "--fail",
        "--fail-on-scan-errors",
    ]


VERIFIED = [
    verified(),
    verified(
        DetectorName="Stripe",
        Redacted="rk_live_REDACTED",
        SourceMetadata={"Data": {"Git": {"commit": "0" * 40, "file": "a <b> & c.py", "line": 2}}},
    ),
    verified(),
]
# Where VERIFIED's secrets are, as written: the Slack action escapes them.
VERIFIED_LOCATIONS = [
    "• Github: tests/conftest.py, line 7, commit fedcba987654",
    "• Stripe (rk_live_REDACTED): a <b> & c.py, line 2, commit 000000000000",
    "• Github: tests/conftest.py, line 7, commit fedcba987654",
]
VERIFIED_ANNOTATION = (
    "::error title=TruffleHog verified secrets::TruffleHog verified 3 secret(s) that still"
    " work, found by Github, Stripe. Where each one is goes to Slack, not to this public log."
    " Revoke each one where it was issued: removing it from the code does not, as it stays in"
    " the history."
)


def test_trufflehog_fails_on_a_verified_secret_and_logs_only_its_count_and_detector(
    trufflehog: TruffleHogRun,
) -> None:
    result = trufflehog.run(VERIFIED, [FINISHED], exit_code=183)

    assert result.returncode == 1
    assert result.stdout.splitlines() == [VERIFIED_ANNOTATION]
    assert result.stderr == ""
    assert trufflehog.located() == VERIFIED_LOCATIONS
    assert trufflehog.outputs() == "verified=3\n"
    located = "\n".join(trufflehog.located())
    assert PLANTED_SECRET not in located
    assert "someone@example.com" not in located


@pytest.mark.parametrize("exit_code", [0, 1, 137])
def test_trufflehog_reports_verified_secrets_whatever_it_exits_with(
    trufflehog: TruffleHogRun, exit_code: int
) -> None:
    result = trufflehog.run(VERIFIED[:1], [FINISHED], exit_code=exit_code)

    lines = result.stdout.splitlines()
    assert lines[0].startswith("::error title=TruffleHog verified secrets::TruffleHog verified 1")
    assert trufflehog.located() == VERIFIED_LOCATIONS[:1]
    if exit_code == 0:
        assert result.returncode == 1
        assert len(lines) == 1
    else:
        assert result.returncode == 2
        assert lines[1:] == [f"{TRUFFLEHOG_DID_NOT_COMPLETE}TruffleHog exited {exit_code}."]


def test_trufflehog_that_exits_183_with_no_result_did_not_complete(
    trufflehog: TruffleHogRun,
) -> None:
    result = trufflehog.run([], [FINISHED], exit_code=183)

    assert result.returncode == 2
    assert result.stdout == (
        f"{TRUFFLEHOG_DID_NOT_COMPLETE}TruffleHog exited 183, as it does on a verified secret,"
        " but printed no result.\n"
    )


def test_trufflehog_results_that_are_not_json_lines_did_not_complete(
    trufflehog: TruffleHogRun,
) -> None:
    result = trufflehog.run("not json\n", [FINISHED], exit_code=183)

    assert result.returncode == 2
    assert result.stdout == (
        f"{TRUFFLEHOG_DID_NOT_COMPLETE}TruffleHog exited 183, and its results are not JSON lines.\n"
    )
    assert trufflehog.located() == []
    # No count: the weekly message says the scan did not complete.
    assert trufflehog.outputs() == ""


def test_trufflehog_does_not_scan_without_a_locations_file(trufflehog: TruffleHogRun) -> None:
    result = trufflehog.run(VERIFIED, [FINISHED], exit_code=183, locations=False)

    assert result.returncode == 2
    assert result.stdout.startswith(f"{TRUFFLEHOG_DID_NOT_COMPLETE}LOCATIONS_FILE is not set.")
    assert not trufflehog.args_log.exists()


def test_trufflehog_that_did_not_log_a_finished_scan_did_not_complete(
    trufflehog: TruffleHogRun,
) -> None:
    result = trufflehog.run([], [{"level": "info-0", "msg": "running source"}], exit_code=0)

    assert result.returncode == 2
    assert result.stdout.startswith(TRUFFLEHOG_DID_NOT_COMPLETE)


@pytest.mark.parametrize("exit_code", [1, 2, 137])
def test_trufflehog_failing_is_a_scan_that_did_not_complete(
    trufflehog: TruffleHogRun, exit_code: int
) -> None:
    log: list[object] = [
        "panic: not a JSON line",
        {"level": "error", "msg": "error running scan", "error": "failed to clone"},
    ]

    result = trufflehog.run([], log, exit_code=exit_code)

    assert result.returncode == 2
    assert result.stdout.splitlines() == [
        "TruffleHog: error running scan: failed to clone",
        f"{TRUFFLEHOG_DID_NOT_COMPLETE}TruffleHog exited {exit_code}.",
    ]


# --- the weekly scans in security.yml -------------------------------------------------


@pytest.fixture(scope="module")
def security_workflow() -> dict[str, Any]:
    return read_workflow(WORKFLOWS / "security.yml")


def test_the_weekly_scans_read_the_whole_history(security_workflow: dict[str, Any]) -> None:
    for job in ("gitleaks", "trufflehog"):
        checkout = steps_named(security_workflow, job, "Checkout")
        assert checkout["with"] == {"fetch-depth": 0, "persist-credentials": False}, job
    gitleaks = security_workflow["jobs"]["gitleaks"]
    assert gitleaks["permissions"] == {"contents": "read", "security-events": "write"}
    assert security_workflow["jobs"]["trufflehog"]["permissions"] == {"contents": "read"}
    upload = steps_named(security_workflow, "gitleaks", "Upload the findings to code scanning")
    assert upload["uses"].startswith("github/codeql-action/upload-sarif@")
    assert upload["with"] == {
        "sarif_file": "${{ runner.temp }}/gitleaks.sarif",
        "category": "gitleaks",
    }
    scan = steps_named(security_workflow, "trufflehog", "Scan the history for verified secrets")
    assert scan["run"] == ".github/scripts/trufflehog-verified.sh"
    post = steps_named(security_workflow, "trufflehog", POST_LOCATIONS)
    assert security_workflow["jobs"]["trufflehog"]["outputs"] == {
        "verified": f"${{{{ steps.{scan['id']}.outputs.verified }}}}",
        # The weekly message says when where the secrets are was not posted.
        "locations_post": f"${{{{ steps.{post['id']}.outcome }}}}",
    }
    assert security_workflow["jobs"]["notify"]["needs"] == [
        "audit",
        "gitleaks",
        "trufflehog",
        "release-3x",
    ]


# --- the Slack posts ---------------------------------------------------------------
# permitio/actions/slack-notify words and posts both messages. These check what the
# workflow gives it; test_ci_checks.py checks what every Slack post has in common.

POST_LOCATIONS = "Post where the verified secrets are to Slack"
POST_RESULTS = "Post the results to Slack"
SECURITY_WEBHOOK = "${{ secrets.PERMITIO_SECURITY_ALERTS_SLACK_WEBHOOK_URL }}"


def post_config(post: dict[str, Any]) -> dict[str, Any]:
    config: dict[str, Any] = json.loads(post["with"]["config"])
    return config


def test_where_the_verified_secrets_are_goes_to_the_security_webhook(
    security_workflow: dict[str, Any],
) -> None:
    scan = steps_named(security_workflow, "trufflehog", "Scan the history for verified secrets")
    post = steps_named(security_workflow, "trufflehog", POST_LOCATIONS)

    # The scan fails when it verified a secret. A scan that broke before it counted them
    # wrote no `verified`, which GitHub reads as '' and as equal to '0'.
    count = f"steps.{scan['id']}.outputs.verified"
    assert post["if"] == f"${{{{ failure() && {count} != '' && {count} != '0' }}}}"
    assert post["with"]["message"] == "verified-secrets"
    assert post["with"]["webhook-url"] == SECURITY_WEBHOOK
    config = post_config(post)
    assert config["count"] == f"{{{count}}}"
    # RUNNER_TEMP is `runner.temp`, in the environment of every step.
    assert scan["env"] == {"LOCATIONS_FILE": "${{ runner.temp }}/trufflehog-locations.txt"}
    assert config["file"] == "{env.RUNNER_TEMP}/trufflehog-locations.txt"


SARIF = {"runs": [{"results": [{"ruleId": "generic-api-key"}, {"ruleId": "github-pat"}]}]}

# Records its arguments and writes FAKE_SARIF to --report-path.
FAKE_GITLEAKS_SARIF = """\
import json
import os
import sys

args = sys.argv[1:]
with open(os.environ["GITLEAKS_ARGS"], "w", encoding="utf-8") as log:
    json.dump(args, log)
with open(args[args.index("--report-path") + 1], "w", encoding="utf-8") as out:
    out.write(os.environ["FAKE_SARIF"])
"""


def run_history_scan(
    workflow: dict[str, Any], tmp_path: Path, *, config: bool
) -> tuple[subprocess.CompletedProcess[str], Path, Path]:
    step = steps_named(workflow, "gitleaks", "Scan the history")
    bin_dir = tmp_path / "bin"
    stand_in(bin_dir, "gitleaks", FAKE_GITLEAKS_SARIF)
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    if config:
        (checkout / ".gitleaks.toml").write_text("[extend]\nuseDefault = true\n", encoding="utf-8")
    script = tmp_path / "step.sh"
    script.write_text(step["run"], encoding="utf-8")
    output = tmp_path / "github_output"
    args_log = tmp_path / "gitleaks-args.json"
    env = {
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "RUNNER_TEMP": str(tmp_path),
        "GITHUB_OUTPUT": str(output),
        "GITLEAKS_ARGS": str(args_log),
        "FAKE_SARIF": json.dumps(SARIF),
    }
    return bash(script, [], env, checkout), output, args_log


def test_the_history_scan_writes_redacted_sarif_and_counts_the_findings(
    security_workflow: dict[str, Any], tmp_path: Path
) -> None:
    result, output, args_log = run_history_scan(security_workflow, tmp_path, config=True)

    assert result.returncode == 0, result.stdout + result.stderr
    assert output.read_text(encoding="utf-8") == "findings=2\n"
    assert json.loads(args_log.read_text(encoding="utf-8")) == [
        "git",
        "--config",
        ".gitleaks.toml",
        "--redact",
        "--no-banner",
        "--exit-code",
        "0",
        "--report-format",
        "sarif",
        "--report-path",
        f"{tmp_path}/gitleaks.sarif",
    ]


def test_the_history_scan_does_not_run_without_the_config(
    security_workflow: dict[str, Any], tmp_path: Path
) -> None:
    result, output, args_log = run_history_scan(security_workflow, tmp_path, config=False)

    assert result.returncode == 2
    assert result.stdout.startswith(f"{DID_NOT_RUN}.gitleaks.toml is missing")
    assert not args_log.exists()
    assert not output.exists()


# --- the weekly Slack message ----------------------------------------------------------


def test_the_weekly_message_runs_whatever_happened_to_the_jobs_it_needs(
    security_workflow: dict[str, Any],
) -> None:
    # !cancelled() would skip it when the run is cancelled, and the default success()
    # whenever a scan failed: both are weeks with no scan, which must not be silent.
    job = security_workflow["jobs"]["notify"]
    assert job["if"] == (
        "${{ always() && (github.event_name == 'schedule' || "
        "github.event_name == 'workflow_dispatch') }}"
    )
    assert "continue-on-error" not in job
    # No job needs it, so it cannot hold up or fail a scan.
    for name, other in security_workflow["jobs"].items():
        assert "notify" not in other.get("needs", []), name


def test_the_weekly_message_gets_every_result_and_only_its_post_the_webhook(
    security_workflow: dict[str, Any],
) -> None:
    job = security_workflow["jobs"]["notify"]
    assert job["permissions"] == {"contents": "read", "pull-requests": "read"}
    assert "env" not in job
    assert [step["name"] for step in job["steps"]] == [
        "Checkout",
        "Set up Python",
        "Download audit artifacts",
        "Summarise the audit",
        "Count the Dependabot queue",
        POST_RESULTS,
        "Post that the message was not posted",
    ]
    # The steps that can fail without stopping the post: each failure reaches the message
    # through its outcome or its missing output, and the post still runs.
    python = steps_named(security_workflow, "notify", "Set up Python")
    assert python["continue-on-error"] is True
    download = steps_named(security_workflow, "notify", "Download audit artifacts")
    summarise = steps_named(security_workflow, "notify", "Summarise the audit")
    assert download["continue-on-error"] is True
    assert summarise["if"] == (
        f"${{{{ always() && steps.{download['id']}.outcome == 'success' }}}}"
    )
    assert summarise["continue-on-error"] is True
    queue = steps_named(security_workflow, "notify", "Count the Dependabot queue")
    assert queue["continue-on-error"] is True
    assert queue["env"] == {"GH_TOKEN": "${{ github.token }}"}
    assert queue["run"] == ".github/scripts/dependabot-queue.sh"
    # A checkout that fails fails the job. The steps after it still run, and the message
    # says what it has no result for.
    checkout = steps_named(security_workflow, "notify", "Checkout")
    assert checkout["if"] == "${{ always() }}"
    assert "continue-on-error" not in checkout
    post = steps_named(security_workflow, "notify", POST_RESULTS)
    assert post["if"] == "${{ always() }}"
    assert post["with"]["message"] == "security-scan"
    assert post["with"]["webhook-url"] == SECURITY_WEBHOOK


def test_the_weekly_message_has_a_part_for_each_scan(security_workflow: dict[str, Any]) -> None:
    # Each part reads the result of its job and the outcome of its steps, so that a scan
    # that failed, was cancelled or did not run is an alert.
    download, summarise, queue = (
        steps_named(security_workflow, "notify", name)["id"]
        for name in (
            "Download audit artifacts",
            "Summarise the audit",
            "Count the Dependabot queue",
        )
    )
    parts = post_config(steps_named(security_workflow, "notify", POST_RESULTS))["parts"]
    read = {"type", "job", "step", "file", "count", "locations", "open", "oldest-days"}
    assert [{key: part[key] for key in part if key in read} for part in parts] == [
        {
            "type": "report",
            "job": "audit",
            "step": [download, summarise],
            "file": "{env.RUNNER_TEMP}/audit-findings.json",
        },
        {
            "type": "waivers",
            "step": summarise,
            "file": "{env.RUNNER_TEMP}/audit-waivers.json",
        },
        {
            "type": "trufflehog",
            "job": "trufflehog",
            "count": "{needs.trufflehog.outputs.verified}",
            "locations": "{needs.trufflehog.outputs.locations_post}",
        },
        {
            "type": "gitleaks",
            "job": "gitleaks",
            "count": "{needs.gitleaks.outputs.findings}",
        },
        {
            "type": "dependabot-queue",
            "step": queue,
            "open": f"{{steps.{queue}.outputs.open}}",
            "oldest-days": f"{{steps.{queue}.outputs.oldest_days}}",
        },
        {"type": "job", "job": "release-3x"},
    ]


def run_summarise(
    workflow: dict[str, Any], tmp_path: Path, python: str
) -> subprocess.CompletedProcess[str]:
    """Runs the step that summarises the audit, with `python` as the formatter's stand-in."""
    step = steps_named(workflow, "notify", "Summarise the audit")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    stand_in_python = bin_dir / "python"
    stand_in_python.write_text(f"#!/bin/sh\n{python}\n", encoding="utf-8")
    stand_in_python.chmod(0o755)
    script = tmp_path / "step.sh"
    script.write_text(step["run"], encoding="utf-8")
    env = {"PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "RUNNER_TEMP": str(tmp_path)}
    return bash(script, [], env, REPO_ROOT)


def test_the_audit_reports_are_written_where_the_weekly_message_reads_them(
    security_workflow: dict[str, Any], tmp_path: Path
) -> None:
    # The committed formatter. It has no reports to read here, which it writes as well.
    result = run_summarise(security_workflow, tmp_path, f'exec "{sys.executable}" "$@"')

    assert result.returncode == 0, result.stdout + result.stderr
    post = steps_named(security_workflow, "notify", POST_RESULTS)
    files = [part["file"] for part in post_config(post)["parts"] if "file" in part]
    assert len(files) == 2
    for file in files:
        json.loads(Path(file.replace("{env.RUNNER_TEMP}", str(tmp_path))).read_text("utf-8"))


def test_a_formatter_that_fails_fails_the_step_that_summarises_the_audit(
    security_workflow: dict[str, Any], tmp_path: Path
) -> None:
    # The message reads the step's outcome, and says that there is no result.
    assert run_summarise(security_workflow, tmp_path, "exit 1").returncode == 1


# --- dependabot-queue.sh ----------------------------------------------------------------

QUEUE = SCRIPTS / "dependabot-queue.sh"
# Records its arguments in GH_ARGS, prints FAKE_PRS and exits FAKE_EXIT.
FAKE_GH = """\
import json
import os
import sys

with open(os.environ["GH_ARGS"], "w", encoding="utf-8") as log:
    json.dump(sys.argv[1:], log)
sys.stdout.write(os.environ.get("FAKE_PRS", ""))
sys.exit(int(os.environ.get("FAKE_EXIT", "0")))
"""


def run_queue(
    tmp_path: Path, prs: list[dict[str, str]] | str, exit_code: int = 0
) -> tuple[subprocess.CompletedProcess[str], Path, Path]:
    bin_dir = tmp_path / "bin"
    stand_in(bin_dir, "gh", FAKE_GH)
    output = tmp_path / "github_output"
    args = tmp_path / "gh-args.json"
    env = {
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "GITHUB_REPOSITORY": "permitio/permit-python",
        "GITHUB_OUTPUT": str(output),
        "GH_ARGS": str(args),
        "FAKE_PRS": prs if isinstance(prs, str) else json.dumps(prs),
        "FAKE_EXIT": str(exit_code),
    }
    return bash(QUEUE, [], env, tmp_path), output, args


def days_ago(days: int) -> str:
    created = datetime.now(UTC) - timedelta(days=days, hours=1)
    return created.strftime("%Y-%m-%dT%H:%M:%SZ")


def test_the_queue_counts_the_open_dependabot_pull_requests_and_the_oldest_age(
    tmp_path: Path,
) -> None:
    prs = [{"createdAt": days_ago(3)}, {"createdAt": days_ago(10)}]

    result, output, args = run_queue(tmp_path, prs)

    assert result.returncode == 0, result.stdout + result.stderr
    assert output.read_text(encoding="utf-8") == "open=2\noldest_days=10\n"
    assert json.loads(args.read_text(encoding="utf-8")) == [
        "pr",
        "list",
        "--repo",
        "permitio/permit-python",
        "--app",
        "dependabot",
        "--state",
        "open",
        "--limit",
        "200",
        "--json",
        "createdAt",
    ]


def test_an_empty_queue_has_no_oldest_age(tmp_path: Path) -> None:
    result, output, _ = run_queue(tmp_path, [])

    assert result.returncode == 0, result.stdout + result.stderr
    assert output.read_text(encoding="utf-8") == "open=0\noldest_days=\n"


def test_a_queue_gh_cannot_list_is_not_counted(tmp_path: Path) -> None:
    result, output, _ = run_queue(tmp_path, "", exit_code=1)

    assert result.returncode == 1
    assert result.stdout == "::warning title=Dependabot queue not counted::gh pr list failed.\n"
    assert not output.exists()
