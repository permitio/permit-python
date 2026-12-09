"""Tests for the secret scans: gitleaks-scan.sh, install-release-binary.sh and their steps.

The `Secret Scan` job of test.yml installs gitleaks with install-release-binary.sh, which
checks the release archive against a pinned SHA-256, and scans the commits a pull request
or a push adds with gitleaks-scan.sh. These tests run both scripts: the installer on
archives they build and serve as file:// URLs, the scan in planted git repositories with a
stand-in for gitleaks that records how it was called and writes a planted report. The last
tests read the workflows with yq (mikefarah v4) and run the install step's bash with a
stand-in curl. They need bash, git, jq, tar and curl on PATH.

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
    assert ".gitleaksignore" in result.stdout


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


def gitleaks_installs() -> list[tuple[str, dict[str, Any]]]:
    installs: list[tuple[str, dict[str, Any]]] = []
    for path in sorted(WORKFLOWS.glob("*.yml")):
        for job_id, job in read_workflow(path)["jobs"].items():
            steps = job.get("steps", [])
            where = f"{path.name}: {job_id}"
            installs.extend((where, s) for s in steps if "GITLEAKS_VERSION" in s.get("env", {}))
    return installs


def test_every_workflow_installs_the_same_pinned_gitleaks() -> None:
    installs = gitleaks_installs()
    assert [where for where, _ in installs] == ["test.yml: gitleaks"]
    pins = {
        (step["env"]["GITLEAKS_VERSION"], step["env"]["GITLEAKS_SHA256"]) for _, step in installs
    }
    assert len(pins) == 1, pins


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


@pytest.mark.parametrize(("where", "step"), gitleaks_installs())
def test_the_install_step_downloads_the_pinned_release_and_checks_it(
    where: str, step: dict[str, Any], tmp_path: Path
) -> None:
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
    version = step["env"]["GITLEAKS_VERSION"]
    release = f"https://github.com/gitleaks/gitleaks/releases/download/v{version}"
    assert curl_log.read_text(encoding="utf-8").splitlines() == [
        f"{release}/gitleaks_{version}_linux_x64.tar.gz"
    ]
    assert not (tmp_path / "bin").exists()
