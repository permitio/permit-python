# Contributing

The project is managed with [uv](https://docs.astral.sh/uv/). CI runs the uv version pinned
as `uv==…` in the `dev` group of `pyproject.toml` (Dependabot keeps it current); install that
version (`uv self update <version>`) before starting, so `uv.lock` comes out the same as in
CI. `[tool.uv] required-version` is only a floor: a uv older than it refuses to run here.
A uv too old to parse the `[tool.uv]` table warns and ignores it, including that floor and
the 7-day `exclude-newer` cooldown, which produces a different `uv.lock`.

## Setup

```sh
uv sync                      # .venv with the SDK and the dev tools, exactly as locked in uv.lock
uv run prek install          # lint, format, type-check, uv.lock and secret checks on every commit
```

The hooks are defined in `.pre-commit-config.yaml` and run by [prek](https://github.com/j178/prek),
which comes from the `dev` group. If `.git/hooks/pre-commit` was installed by pre-commit, run
`uv run prek install --force` instead: without `--force`, prek keeps that hook as
`pre-commit.legacy` and runs it as well, and it fails because pre-commit is not in `.venv`.

`uv sync` installs the SDK from this checkout in editable mode, so the tests and scripts
import the working tree's `permit`. `.python-version` selects Python 3.14, the version CI's
single-Python jobs run on, the end-to-end tests, lint, type checks and docs build among them.
The SDK itself supports Python 3.11 and later.

The ruff, mypy, ty and typos hooks run through `uv run --locked`, which syncs `.venv` to `uv.lock`
before running the tool, so the versions in `uv.lock` are the only ones in play; the hooks fail
if `uv.lock` is out of date with `pyproject.toml`. To run every hook on every file, as CI does:

```sh
uv run prek run --all-files
```

Five more hooks check for secrets, the workflows and the shell scripts, each from its own
repository at the commit `.pre-commit-config.yaml` pins:

- **gitleaks** scans the staged changes for secrets with `.gitleaks.toml`: gitleaks's default
  rules plus `permit-api-key`, since GitHub's secret scanning does not detect Permit API keys.
  It scans only what is staged, so `prek run --all-files` with nothing staged checks nothing.
  To scan the whole history, run `gitleaks git --redact` (gitleaks 8.30.1 or later). gitleaks
  reads the output of `git log`, so if your git config sets `format.pretty`, run it as
  `GIT_CONFIG_GLOBAL=/dev/null gitleaks git --redact`: otherwise it reads no commit ids and
  the fingerprints in `.gitleaksignore` match nothing. That file lists the reviewed findings in
  old commits, each under a comment saying why. A secret in a new commit is never listed
  there: remove it from the change, and revoke it where it was issued.
- **actionlint** checks the workflows; **zizmor** checks the workflows, the local actions,
  `.github/dependabot.yml` and `.pre-commit-config.yaml`. The hook runs zizmor offline; the
  `Workflow Hardening` job runs its online audits too. actionlint shellchecks each `run:`
  block only when `shellcheck` is on `PATH`, as it is on GitHub's runners.
- **shellcheck** and **shfmt** (`-i 2`, a two-space indent) lint and format the shell scripts.

gitleaks and actionlint build from source with Go, which prek downloads when it is not
installed.

The same checks one tool at a time:

```sh
uv run ruff check              # lint (the rule set is `select = ["ALL"]` minus justified ignores)
uv run ruff format             # format
uv run mypy                    # strict type check of every Python file but the generated models
                               # and the 4.0 skill's scripts/scan.py, which the next line checks
uv run mypy skills/permit-python-4-migration/scripts/scan.py
uv run ty check                # the same files with ty's default rules
uv run typos                   # spelling
```

## Dependencies

- Runtime requirements are `[project].dependencies` in `pyproject.toml`. They are open
  ranges, and the comments there say which older releases fail, and why.
  `tests/test_offline_regressions.py` and `skills/tests` check those floors.
- Every runtime floor follows the version CI locks. When a pull request moves a runtime
  dependency to a newer release in `uv.lock`, it also raises that dependency's floor in
  `[project].dependencies` to the same release, by hand. Dependabot's uv updates move only
  `uv.lock` and the exact pins of the `dev` group: they leave a `>=` floor that already
  allows the new release as it is. `tests/test_offline_regressions.py` fails while a floor
  is below the release `uv.lock` resolves for it, and names each such floor. Dependabot
  groups minor and patch runtime updates in the `runtime` group of `.github/dependabot.yml`,
  apart from the dev pins, so add a new runtime dependency to that group's patterns. Update
  the comment above the floor too. For every runtime dependency but pydantic, a new one
  included, `skills/tests` fails until section V3 of `MIGRATION.md` and of the
  permit-python-4-migration skill's `references/changes.md`, and that skill's
  `scripts/scan.py`, name the new floor. Read the new release's changelog too, and describe in
  both V3 sections any change your users will see. The permit-python-3-migration skill and
  section C3 describe permit 3.2.0's floors, and stay at them. pydantic is the exception:
  Dependabot does not update it, and it has one floor per Python range: the lowest release
  that installs on that Python, has no known advisory and passes the offline suite there,
  for the reasons in the comments above its lines. The `compatibility` job's `floor` legs
  run the suite on those floors.
- Dev tools are exact pins in the `dev` dependency group, which `uv sync` installs by
  default.
- The `uv` pin there is the uv CI runs. Every `astral-sh/setup-uv` step but the publish
  build job's reads its version from `uv.lock`, and each sets `require-checksums`, so it
  installs only a uv whose checksum the pinned setup-uv release bundles. A Dependabot pull
  request that moves the `uv` pin past that release's checksums fails every job that
  installs uv, at that step, until setup-uv moves to a release that bundles the new uv.
  Merge that setup-uv update first, then have Dependabot rebase the uv one.
- After changing either, run `uv lock` and commit `uv.lock` with the change. The `uv-lock`
  hook fails while the two disagree, and CI installs with `uv sync --locked`, which refuses
  a stale lock.
- `uv lock` leaves out releases less than 7 days old (`exclude-newer` in `[tool.uv]`), but
  the dependency audit does not, so it can fail on an advisory whose fix `uv lock` still
  filters out. To take that fix now, add `exclude-newer-package = { <package> = false }`
  under `[tool.uv]`, run `uv lock` and commit both files. Passing
  `--exclude-newer-package` to `uv lock` on the command line is not enough: `uv.lock`
  records the options it was locked with, so `uv lock --check` and `uv sync --locked` then
  reject it. Once the release is 7 days old, remove the entry and run `uv lock` again.
- The dependency audit (`.github/scripts/audit-deps.sh`) resolves seven trees. On Python 3.11
  it resolves the runtime dependencies alone at their current resolution, with
  `--resolution lowest-direct` (each runtime dependency at its floor) and with
  `--resolution lowest` (every package, transitive ones included, at the lowest release the
  ranges allow). On Python 3.14 it resolves them at their current resolution and with
  `--resolution lowest`. The other two trees are the runtime plus
  `dev` dependencies on Python 3.11, and the runtime plus `docs` dependencies on Python 3.14
  at the versions `uv.lock` pins, which build the API reference site. A fixable HIGH or
  CRITICAL advisory in any tree fails the pull request and weekly audits; the release gate
  reads the runtime trees only, so an advisory in a tool of the `dev` or `docs` group does
  not hold up a release.
- The three lowest-version trees are the ones `uv lock` and Dependabot never reach:
  Dependabot's uv updates move `uv.lock` without raising a floor, and the minimum of a
  transitive dependency is set by the package that requires it, not by `pyproject.toml`.
  When one of them has a blocking advisory, the gate's log, its annotation, the report's
  "Floors to raise" list and the weekly Slack message say which floor fixes it: the
  package's floor in `pyproject.toml`, raised to the fixed version (for pydantic, on its line
  for the Python of the tree), or, for a package that is not a direct dependency, a floor of
  its own added to `[project].dependencies`, as `dnspython>=2.9.2` was (PER-20598). They
  name no floor when a tree at the current resolution has the advisory too: its fix does not
  install within the ranges there, so no floor raised to it would resolve. The gate's log then
  says to lift the cap that holds the fix back or, when no fixed version installs on that
  Python, to accept the advisory in `.github/scripts/audit_exceptions.json` (below).
  `FLOOR_TREES` and `RUNTIME_CEILINGS` in `.github/scripts/format_audit.py` list those trees;
  `test_audit_deps.py` keeps them equal to the trees `audit-deps.sh` resolves each way.
- The audit scans the lowest and the newest versions the ranges allow, not the releases
  between them (PER-20598). An advisory confined to a range in the middle, such as
  CVE-2026-104874 in multidict 6.7.0 to 6.9.0 while the floor was 4.5, reaches none of the
  trees. Raise the floor past such a range by hand when its advisory is
  published, with a test like the multidict one in `tests/test_offline_regressions.py`.
- When the fixed version of an advisory cannot be installed on a supported Python,
  `.github/scripts/audit_exceptions.json` can accept that advisory there. An entry has `id`
  (as Trivy prints it, such as `CVE-2026-114605`), `package`, `installed` (the exact
  version), `python` (the Python of the trees it applies to: `3.11` or `3.14`),
  `reason` (why the advisory cannot be fixed there, and why it does not reach permit),
  `ticket` and `expires` (`YYYY-MM-DD`, the last day it applies). It matches a finding only
  when all of `id`, `package`, `installed` and `python` match, so another version, another
  Python or another advisory still blocks. Every report lists the accepted advisories with
  their reason, ticket and expiry.
  - **Add** an entry in the pull request that needs it, with the ticket that records the
    decision and a date by which to decide again.
  - **Renew** an entry before it expires by changing `expires` and, when the reason changed,
    `reason`. From the day after `expires`, the entry accepts nothing: its advisory blocks
    again, and the audit fails until the entry is renewed or removed.
  - **Remove** an entry once the advisory no longer applies: the fix installs everywhere, the
    package left the tree, or the Python was dropped. The audit fails on an entry that matches
    no finding, wherever it scans every tree on that entry's Python (the pull request and
    weekly audits; the release gate scans the runtime trees only). A value with leading or
    trailing whitespace counts as malformed. A list that cannot be read or repeats a key,
    or an entry with a missing, unknown or malformed field, fails the audit with exit code 2.
- The audit's Trivy scan reads no `trivy.yaml`, `.trivyignore` or `TRIVY_*` variable: it
  runs with `--config /dev/null --ignorefile /dev/null`, removes every `TRIVY_*` variable
  (with a warning naming them) and sets its severities, scanners and exit code on the command
  line. Committing such a file changes nothing, and `audit_exceptions.json` is the only way
  to accept an advisory. The scan also fails when Trivy lists a different number of
  packages than a tree pins, since a pin Trivy skipped would read as clean.

## Running the tests

### Offline tests

Every test that needs credentials, the Permit API or a PDP is marked `e2e`. The rest run
against local mock servers and need no PDP, API key or network access:

```sh
uv run pytest -m "not e2e"
```

Any warning fails the test that raised it (`filterwarnings` in `[tool.pytest]`). The
migration skill's and the CI scripts' tests do the same with their own configs.

A test that runs longer than 120 seconds gets the stack of every thread printed
(`faulthandler_timeout` in `[tool.pytest]`); the test goes on running. A test that hangs is
then named in the log before the CI job's timeout cancels the run. `test_ci_checks.py` keeps
the setting below the timeout of every job that runs these tests.

`tests/test_wire_compat_offline.py` compares what each case of `tests/wire_compat.py` sends and
returns with what permit 3.2.0 did, recorded in `tests/fixtures/wire_compat_3_2_0.json`. The record
is 3.2.0's, so a change to what this SDK sends or returns doesn't call for a new one: the requests
must stay the same, and a deliberate change to a result goes in the test's `EXPECTED_CHANGES` and
in MIGRATION.md. Record again after adding a case to `CASES`, since the test fails while a case
has no record, or after changing one, with `scripts/record_wire_compat.py` and permit 3.2.0 from
PyPI, once on pydantic 1 and once on pydantic 2; the two records must be the same file.
`--exclude-newer-package permit=false` exempts permit 3.2.0 from the 7-day cooldown in
`pyproject.toml`, which `uv pip` applies too:

```sh
uv venv --python 3.12 /tmp/p320
uv pip install --python /tmp/p320 --exclude-newer-package permit=false permit==3.2.0
uv venv --python 3.12 /tmp/p320-1
uv pip install --python /tmp/p320-1 --exclude-newer-package permit=false permit==3.2.0 'pydantic<2'
/tmp/p320/bin/python -I scripts/record_wire_compat.py /tmp/record.json
/tmp/p320-1/bin/python -I scripts/record_wire_compat.py /tmp/record-1.json
cmp /tmp/record.json /tmp/record-1.json && cp /tmp/record.json tests/fixtures/wire_compat_3_2_0.json
```

### Skipped tests

A skipped test is a test that did not run, so CI fails a run that skipped one without a
ticket. The `pytest` job and both legs of `e2e-unpinned-pdp` write a JUnit XML report,
and `.github/scripts/check_skipped_tests.py` reads it: each skipped test's reason must
name a ticket (`pytest.skip("... until PER-123 is deployed")`), or an entry of
`.github/scripts/skipped_tests_allowlist.json` must name the test, the reason and a
ticket: the ticket that explains the skip, or that the test waits for. Entries are for
tests that skip by design in some runs, such as the cloud PDP tests wherever a PDP container
runs, and for tests CI cannot run yet. `e2e (cloud PDP)`, and the step of `pytest` that runs
`tests/test_environment_copy_e2e.py` (see [End-to-end tests](#end-to-end-tests)), fail on any
skipped test. The check runs only in those jobs; to
run it on a local run:

```sh
uv run pytest -m "not e2e" --junitxml=junit.xml
uv run python .github/scripts/check_skipped_tests.py junit.xml \
  --allowlist .github/scripts/skipped_tests_allowlist.json
```

### Other Python versions

```sh
uv run --python 3.11 pytest -m "not e2e"
```

`--python` rebuilds `.venv` with that interpreter, and the next `uv run` without it
rebuilds `.venv` with the `.python-version` one.

CI's `compatibility` job runs the offline tests on Python 3.11 to 3.14, both at the lowest
versions the runtime requirements allow (pydantic's floor for that Python included) and at
the newest.

### Type checking

`tests/test_typing_surface.py` runs mypy on `tests/type_check/consumer.py` the way a user's
project sees an installed permit, and fails while `permit/_sync_types.pyi` is out of date
(see [Regenerating the sync stubs](#regenerating-the-sync-stubs)). The `mypy` hook
type-checks the SDK itself, strictly and with the pydantic plugin (see [Setup](#setup)). It
leaves out the permit-python-4-migration skill's `scripts/scan.py`, which mypy would map to
the same module, `scan`, as the 3.x skill's, and the `mypy-4-migration-scanner` hook checks
that file on its own, with the same settings. The two runs by hand:

```sh
uv run mypy
uv run mypy skills/permit-python-4-migration/scripts/scan.py
```

`tests/test_mypy_config.py` plants type errors in a copy of the configuration and checks
that one of the two runs reports each.

The `ty` hook runs [ty](https://docs.astral.sh/ty/) on the files mypy checks, except
`tests/type_check`, with its default rules and the settings in `[tool.ty]` in `pyproject.toml`.
Both type checkers must pass. Warnings fail too, and ty does not read `# type: ignore`, so a
`# type: ignore` written for mypy never hides a ty diagnostic. Fix a diagnostic where the fix
changes no behaviour; otherwise silence it with `# ty: ignore[<rule>]` and the reason, on
the line ty reports. On a line that mypy flags too, put mypy's comment first:
`# type: ignore[override]  # ty: ignore[incompatible-method-override]`. ty reports an ignore
comment that no longer silences anything. `tests/test_ty_config.py` plants type errors in
a copy of the configuration and checks that ty reports them.

### Connection reuse

pytest-httpserver closes each connection after its response, so the tests of how the
clients keep and close their connections (`tests/test_async_session_lifecycle.py` and
`tests/test_sync_lifecycle.py`) use `tests/keepalive_server.py`, a local HTTP/1.1 server
that keeps every connection open and counts the connections it accepted and those that were
closed. A test can have it close idle connections, or close a connection when a request
arrives on it, to check that the clients get past a connection the server closed. The
benchmark runs on it too: it times sequential `check()` calls of the async and
the blocking client, and prints how many connections each opened.

```sh
uv run --locked python -m tests.benchmark_connection_reuse --calls 500
```

### The migration skill's tests

`skills/tests` checks `MIGRATION.md` and the permit-python-3-migration and
permit-python-4-migration skills against each other and against the SDK. It runs apart from
the SDK's suite, with its own pytest config. It also runs both skills' scanners on Python 3.8,
3.9 and 3.10, as projects on those Pythons run them, through `uv run --no-project --python`;
uv downloads each of those Pythons the first time:

```sh
uv run python -m pytest -c skills/tests/pytest.ini skills/tests
```

If uv doesn't have one of those Pythons and can't download it (offline, or with
`UV_PYTHON_DOWNLOADS=never`), its tests fail; `-k "not oldest_pythons"` leaves out the tests on
all three.

See [skills/tests/README.md](skills/tests/README.md).

### Scripts and languages

TypeScript words and posts every Slack message. Each workflow that posts runs a
`.github/scripts/*-slack.ts` script, which builds the message and posts it through
`slack.ts`; `test_ci_checks.py` fails on a workflow step that posts any other way. Python
stays where the work needs Python: the SDK itself, `packaging`'s version rules, `ast`, or
pytest. Such a script computes its result and hands it to the Slack script as JSON:
`format_audit.py --json` for the weekly security message, and the `report=` step output of
`check_schema_drift.py` and `api_coverage.py` for the schema drift and API coverage
messages. `scratch_envs.py sweep` hands the sweep's message its counts as step outputs.
Shell scripts run tools and report what they found (`audit-deps.sh`, the secret
scans, `dependabot-queue.sh`, `coverage_summary.sh`, `pr-author-permission.sh`); none of
them words a Slack message. The one exception is the last step of each Slack notify job,
which posts that the run failed with bash, `jq` and `curl` when the script's post did not
succeed, so that it needs nothing from the checkout.

### The CI scripts' tests

`.github/scripts` holds the dependency audit's report formatter, the schema drift check, the
API coverage report, the docs build gate, the skipped-test check, the secret scans (see
[Secret scanning](#secret-scanning)), the coverage summary (see
[Coverage report](#coverage-report)) and the release tag and branch checks (see
[Releasing](#releasing)), with their tests, and the tests of the `CI` job,
the job-list check and the local actions' shellcheck (see [CI](#ci)). They need only pytest
and the standard library, and run with their own pytest config, which turns every warning
into an error. `test_ci_checks.py` also runs the bash of those three steps, read from
`test.yml`, so it needs bash, jq, [yq](https://github.com/mikefarah/yq) v4 and shellcheck on
`PATH`, as GitHub's runners have them. It also checks that every `astral-sh/setup-uv` step
sets `require-checksums`, so the step fails on a uv whose checksum neither the pinned
setup-uv release bundles nor the step gives. Its last tests check that every Slack post in the
workflows is a Slack script that fails its job when Slack rejects it, and that no other step
reads a Slack webhook; that `outside-prs.yml` runs only the steps they list, on the event
they name, with nothing of the pull request but its number, title and author (see
[CI](#ci)), and they run its step that reads the author's access, with a stand-in for `gh`;
and that the workflows read no secret but those listed under
[Organization secrets](#organization-secrets);
`test_check_docs_build.py` reads both workflows with yq, `test_check_schema_drift.py` and
`test_api_coverage.py` read `schema-drift.yml` and `api-coverage.yml` with yq and check what
their notify jobs hand to the Slack scripts (`test_api_coverage.py` also runs the spec
download step with a stand-in for `curl`), and `test_check_release_version.py` runs the tag
check step of
`python-sdk-publish.yml`, read with yq, with `uv` replaced by a stand-in.
`test_check_release_branch.py` runs the branch check, and the steps of `python-sdk-publish.yml`
and `docs-deploy.yml` that call it, against planted git repositories with a stand-in for `gh`,
checks that the publish workflow's tag checks accept the same tags, and runs the step of
`security.yml` that starts the weekly scan of `release/3.x`, so it needs git.
`test_secret_scans.py` runs the secret scan scripts and steps against planted git
repositories and release archives, with stand-ins for the scanners, and
`dependabot-queue.sh` with a stand-in for `gh`, so it needs git, jq, tar and curl.
`test_coverage_summary.py` runs `coverage_summary.sh` on data the `dev` group's coverage
records in a planted project, and reads `test.yml` with yq.
`test_scratch_envs.py` runs `scratch_envs.py`, which finds the CI project from its key,
deletes the scratch environments and sweeps the ones left behind (see
[Leftover scratch environments](#leftover-scratch-environments)), against a stand-in for the
Permit API that it serves on localhost. `test_scratch_env_steps.py` runs the steps of
`test.yml` that find the CI project and create, read and delete a scratch environment, and
the sweep step of
`scratch-env-sweep.yml`, read with yq, with stand-ins for curl and python3, and checks what
the sweep's notify job hands to its Slack script, so it needs bash, jq and yq.
`test_audit_deps.py` runs `audit-deps.sh` against a real Trivy, with
`uv` replaced by a stand-in that writes fixed trees, and checks that no planted
`trivy.yaml`, `.trivyignore` or `TRIVY_*` variable hides a HIGH advisory from the gate. It
needs trivy, jq and yq on `PATH`, and network access when Trivy's vulnerability database is
missing or out of date. `test_check_docs_build_with_zensical.py` needs the `docs` group, so
the `docs` job runs it instead (see [The API reference site](#the-api-reference-site)). The
command is the one the `Audit Script Tests` job runs:

```sh
uv run --only-dev pytest -c .github/scripts/pytest.ini \
  .github/scripts/test_format_audit.py .github/scripts/test_check_schema_drift.py \
  .github/scripts/test_api_coverage.py .github/scripts/test_ci_checks.py \
  .github/scripts/test_check_docs_build.py .github/scripts/test_audit_deps.py \
  .github/scripts/test_check_release_version.py .github/scripts/test_check_release_branch.py \
  .github/scripts/test_check_dist_contents.py .github/scripts/test_scratch_env_steps.py \
  .github/scripts/test_scratch_envs.py \
  .github/scripts/test_pdp_log_steps.py .github/scripts/test_check_skipped_tests.py \
  .github/scripts/test_secret_scans.py .github/scripts/test_coverage_summary.py
```

The Slack scripts are TypeScript, which Node (the version in `.nvmrc`) runs as it is:
`slack.ts` posts for the others and checks the webhook is a Slack one, `security-slack.ts`
words `security.yml`'s weekly message and the post of where verified secrets are,
`release-slack.ts` the release announcement, `schema-drift-slack.ts` and
`api-coverage-slack.ts` the results of `schema-drift.yml` and `api-coverage.yml`, which
they read with `check-report.ts`, `scratch-env-sweep-slack.ts` the result of
`scratch-env-sweep.yml`, and `outside-prs-slack.ts` a pull request that someone outside the
team opened, in `outside-prs.yml`. Their tests are the `*.test.ts` files beside
them. `security-slack.test.ts` builds its alert and notice from the audit summaries in
`.github/scripts/testdata/security-slack`, and `test_format_audit.py` checks that
`format_audit.py --json` still writes them. In the same way, `schema-drift-slack.test.ts`
and `api-coverage-slack.test.ts` read the results in
`.github/scripts/testdata/schema-drift-slack` and `.github/scripts/testdata/api-coverage-slack`,
and `test_check_schema_drift.py` and `test_api_coverage.py` check that the Python scripts
still write them; `test_scratch_envs.py` checks the counts `scratch_envs.py` writes.

Before each post, `validatePayload` in `slack.ts` checks the message against Slack's Block
Kit rules: the block types and keys, the number of blocks, fields and elements, and that
mrkdwn escapes `&`, `<` and `>`, links only to https and pings no one. A message that breaks
a rule fails the step; a text over Slack's limit is cut, ending with `… (truncated)`.
`node .github/scripts/slack-previews.ts` runs each Slack script over each of its cases (an
alert, a notice, each scan or job that fails or is cancelled, nothing found, each kind of
release and each way a release fails, Slack refusing the post, worst cases with long
lists, long names and special characters, and the `fallback` that a notify job's last step
posts in place of the script's message). It writes what the script posts to
`.github/scripts/testdata/slack-previews/<message>--<case>.json`, with the channel and a
sentence saying when it is posted (`payload` is null when nothing is posted; a refused post
adds Slack's answer and the step's log), and prints a Slack Block Kit Builder link for each
message, to see it rendered. `slack-format.test.ts` checks that each message passes
`validatePayload` with no text cut, says a job's result in words ("the audit job failed",
not "ended failure"), and matches its file, so after a deliberate change to a message, run
the script and review the diff. A new Slack script needs one entry in the
script's `MESSAGES` list. The cases of the schema drift, API coverage and scratch
environment sweep messages live in `check-slack-previews.ts`, which `MESSAGES` takes them
from, and
`check-slack-previews.test.ts` checks that each case posts what its sentence says.
`run-failed-step.ts` runs that last step's bash from its workflow, with a stand-in `curl`
that keeps the payload and the `--config` that gives it the webhook, so it needs bash, jq and
yq v4 on `PATH`, as the GitHub runners have them. It fails when the webhook is on `curl`'s
command line, which every process on the runner can read. `run-failed-step.test.ts` runs it
for each workflow, with a plain run and with tags, branch names and pull request numbers
that try to ping, link, format or run past Slack's limits, and checks that
`validatePayload` takes each payload as it is and that it words a job's result as `ended` in
`slack.ts` does. `test_ci_checks.py` checks that every Slack notify job ends with that step,
the same bash in each, and that each step of those jobs has an `if:` that starts with
`always()`.

The `Slack Script Tests` job type-checks the
scripts with the TypeScript that `.github/scripts/package.json` pins, installed with pnpm
with no install scripts and no release younger than 7 days
(`.github/scripts/pnpm-workspace.yaml`), and runs the tests:

```sh
cd .github/scripts
corepack enable pnpm
pnpm install --frozen-lockfile
pnpm exec tsc -p .
node --test ./*.test.ts
```

### End-to-end tests

The tests marked `e2e` talk to a real Permit environment through a running PDP. `uv run
pytest` with no arguments runs the whole suite (`testpaths` is `tests/`).

`.github/workflows/test.yml` runs the e2e tests in three jobs. Each job creates its own
scratch environment in the CI project and deletes it when the job ends, whether the tests
passed or not (see [Leftover scratch environments](#leftover-scratch-environments)):

- `pytest`, which the `CI` job needs, runs the whole suite against a PDP container. Its image is `PINNED_PDP_IMAGE` at
  the top of the workflow: `permitio/pdp-v2` pinned by version and digest, so a new PDP
  release cannot fail `CI`.
- `e2e (latest PDP image)` does not block a pull request: `CI` does not need it. Once
  `pytest` passes, it runs the whole suite against `permitio/pdp-v2:latest`
  and logs the digest `:latest` resolved to. If it fails while `pytest` passes, the newest
  PDP release behaves differently from the pinned one.
- `e2e (cloud PDP)`, the other leg of that job, does not block a pull request either. Once
  `pytest` passes, it runs `tests/test_cloud_pdp_e2e.py` against the hosted cloud
  PDP, `https://cloudpdp.api.permit.io`, with no container. Its tests create a small RBAC
  policy in the scratch environment, wait for the cloud PDP to apply it, and check the exact
  answers of `check`, `bulk_check`, `get_user_permissions`, `get_user_tenants` and
  `filter_objects`. Four more check that `check_url`, `check_all_tenants`, `permit.pdp_api`
  and the facts methods with `proxy_facts_via_pdp` on, whose routes the cloud PDP does not
  serve, raise the SDK's error for its 404. The module runs only against the cloud PDP and
  skips anywhere else, so this job fails if any of its tests is skipped.

A run GitHub starts for Dependabot gets Dependabot secrets, not the organization's, so it
has no `PERMITIO_SDK_CI_PROJECT_API_KEY` and cannot create a scratch environment. On a pull
request Dependabot opened, while Dependabot is the one that last updated it, the `pytest`
job skips its e2e steps, runs the suite with `-m "not e2e"` and says so in its job summary,
and both `e2e` legs are skipped. The e2e tests run on `main` once the pull request merges.
A push by anyone else to that pull request runs them as usual.

The jobs set:

- `PDP_API_KEY`: the scratch environment's API key. Every e2e test fails without it.
- `PDP_URL`: `http://localhost:7766`, the PDP container, or `https://cloudpdp.api.permit.io`
  in `e2e (cloud PDP)`. When it is unset, `tests/test_cloud_pdp_e2e.py` uses the cloud PDP
  and every other test `http://localhost:7766`, or the cloud PDP with `CLOUD_PDP=true`. The
  tests of what only a container PDP serves (`check_url`, `check_all_tenants`,
  `permit.pdp_api`, and facts written with `proxy_facts_via_pdp`) need a PDP container,
  because the cloud PDP answers 404 for those routes. So does `tests/test_abac_e2e.py`,
  because the cloud PDP does not evaluate ABAC policies, and so do the `get_user_tenants`
  tests of `tests/test_tenant_membership_e2e.py`, which pin the container PDP's answer. They
  use the `container_pdp` fixture of `tests/conftest.py`, so they skip, with the reason, when
  the PDP they would call is the cloud PDP.
- `API_TIER=prod`: sends the SDK's API calls to `https://api.permit.io`.
- `ORG_PDP_API_KEY` and `PROJECT_PDP_API_KEY`: the same key, read by
  `tests/endpoints/test_envs.py`. Its two tests need an organization-level and a
  project-level key, so they skip in CI, each with an allowlist entry.
- `PERMIT_API_COVERAGE_RECORD`, in the `pytest` job only: where the request recorder writes
  the requests the tests send. The `API Coverage` job reads the e2e tests' requests from
  it (see "API coverage report").

`tests/test_environment_copy_e2e.py`, the e2e test of `environments.copy_async()` and
`get_copy_result()`, needs a project-level key, which the scratch environment's key is not.
So the jobs above leave it out (`--ignore`), and the `Environment copy test (project-level
key)` step of `pytest` runs it on its own, with `PROJECT_PDP_API_KEY` set to
`PERMITIO_SDK_CI_PROJECT_API_KEY`, the CI project's key. That step runs on pushes to `main`
only, so a pull request or a release does not run the test: every package installed from
`uv.lock` runs in its pytest process, beside the key, and on a pull request that may be a
dependency nobody has reviewed yet. No other test gets that key:
`tests/endpoints/test_envs.py` would use it to make and delete environments with fixed keys
in the CI project, which concurrent runs share. The test makes two environments
and deletes both when it ends, passed or failed. In CI their keys are
`<COPY_ENV_PREFIX>-source` and `<COPY_ENV_PREFIX>-target`, where the step sets
`COPY_ENV_PREFIX` to `python-sdk-ci-<run id>-<attempt>-copy` and records it in
`$GITHUB_ENV` before the test starts; without it, each key is unique. A cancelled run (a
newer push to the pull request) or the job's timeout kills pytest before its teardown, so
the last step of the job, `Delete the environment-copy test's environments`, deletes both by
key whatever happened before it, as the scratch environment is deleted. A 404 there means
the test already deleted the environment or never made it. The
test's teardown also waits for the copy to end before it deletes the target, so a copy
still running when the test gave up cannot make the target after its delete. The test
skips, with the reason, unless the key is project-level, and the step runs the skipped-test
check with `--no-skips`, so a skip fails it. With a project-level key of a throwaway
project:

```sh
PROJECT_PDP_API_KEY="$PROJECT_API_KEY" uv run pytest tests/test_environment_copy_e2e.py
```

Without `API_TIER=prod` (or an explicit `PDP_CONTROL_PLANE`), `tests/conftest.py` sends API
calls to `http://localhost:8000`. To reproduce the `pytest` job locally with an
environment-level API key, on the PDP image they pin:

```sh
PDP_IMAGE=$(grep -Eo 'permitio/pdp-v2:[0-9.]+@sha256:[0-9a-f]{64}' .github/workflows/test.yml)
docker run -d --name permit-pdp -p 7766:7000 -e PDP_API_KEY="$PDP_API_KEY" "$PDP_IMAGE"
PDP_URL=http://localhost:7766 API_TIER=prod \
  ORG_PDP_API_KEY="$PDP_API_KEY" PROJECT_PDP_API_KEY="$PDP_API_KEY" \
  uv run pytest -s --cache-clear --ignore=tests/test_environment_copy_e2e.py tests/
```

Set `PDP_IMAGE=permitio/pdp-v2:latest` instead to reproduce `e2e (latest PDP image)`. The
cloud PDP tests need no container. They send their API calls to `https://api.permit.io`
whatever `API_TIER` is, unless `PDP_CONTROL_PLANE` is set:

```sh
PDP_URL=https://cloudpdp.api.permit.io uv run pytest tests/test_cloud_pdp_e2e.py
```

The suite creates and deletes objects in that environment, so use a throwaway one.

### Leftover scratch environments

The CI project is the one `PERMITIO_SDK_CI_PROJECT_API_KEY` belongs to: no workflow names
it. Before an e2e job creates its environment, its `Find the CI project` step runs
`.github/scripts/scratch_envs.py project`, which asks the API for the key's scope
(`GET /v2/api-key/scope`) and fails on any key but a project's. An organization's key
reaches every project, and an environment's key finds no other environment, so a sweep with
it would find nothing and pass. The API writes the project's id as 32 hex digits, and the
script takes it with the dashes of a UUID too. The create and fetch steps take the id from
that step's output, and the script masks it, and the organization's, in the rest of the
job's log. The delete step and the sweep ask the API the same way, so they depend on no
other step.

The create step of each e2e job records the environment's key in `$GITHUB_ENV` before its
POST, and its id once the API answers 2xx with an environment of that key; an error answer
carries an id of its own, which is not the environment's. The last step of the job deletes
the environment with `.github/scripts/scratch_envs.py`: by its id, or by its key when there
is no id or the id finds none. The script sends a request again when it gets no answer, or
408, 429 or 5xx, waiting at least what `Retry-After` asks, for up to three minutes. It
reports the environment deleted only once a GET by its id and one by its key both answer
404, and deletes it again while either still finds it. When it cannot, the step logs a
`Scratch env leaked` warning that says what the API answered, adds it to the job summary,
and fails; the job goes on (`continue-on-error`), since a leak says nothing about the SDK.
The script gets the key in its environment as `PROJECT_API_KEY`, never on its command line,
and runs as `python3 -I`, so no `PYTHON*` variable a test step wrote to `$GITHUB_ENV`
reaches it. A delete that cannot find the project is a leak too, since the environment may
still exist.

A run killed before its last step, a lost runner, or a delete that fails still leaves an
environment behind, with its API keys. `.github/workflows/scratch-env-sweep.yml` runs every
day at 05:17 UTC. It lists the CI project's environments whose key has the form `test.yml`
gives its scratch environments, `python-sdk-ci-<run id>-` followed by lowercase letters,
digits and dashes, and that are older than 6 hours. It never touches another environment:
other repositories' CI shares the project. 6 hours is past the end of any run that could
still use one: the jobs that create them stop after 30 minutes, and GitHub stops any job on
its hosted runners after 6 hours. The script refuses an age under 1 hour.

The sweep deletes nothing until asked. To delete:

- **once**: Actions, `Scratch Environment Sweep`, Run workflow, with `delete` ticked, or
  `gh workflow run scratch-env-sweep.yml -f delete=true`. Unticked, the run only lists.
- **on every scheduled run**: set the repository variable `SCRATCH_ENV_SWEEP` to `delete`
  (Settings, Secrets and variables, Actions, Variables), or
  `gh variable set SCRATCH_ENV_SWEEP --body delete`. Delete the variable, or set it to
  anything else, and the scheduled runs go back to listing only.

Each run's job summary lists the leftovers it found, with their id, creation time and age,
and what became of each, and counts the younger CI environments it kept. It exits 1 when a
leftover it tried to delete still exists, and 2 when it did not run: the listing failed, or
`PERMITIO_SDK_CI_PROJECT_API_KEY` is not set or is not a project's key. Its `Notify Slack`
job posts to the channel the `PERMITIO_RND_SLACK_WEBHOOK_URL` secret points to, on a
scheduled run that found a leftover or did not pass, a cancelled one included, and on every
manual run. `.github/scripts/scratch-env-sweep-slack.ts` words the message from the sweep
job's result and counts, and says which of these happened:

- **found, none deleted**, a notice (`:information_source:`): the run only listed them. The
  key of each names the run that left it (`python-sdk-ci-<run id>-<attempt>-...`); its
  delete step's warning says why. Then delete them with a manual run with `delete` ticked.
- **deleted** (`:wastebasket:`): the run deleted them. Look at the runs that left them, as
  above.
- **could not all be deleted**, an alert (`:rotating_light:`) with the counts found, deleted
  and still there: the job summary says what the API answered for each one still there.
  Run the workflow again, or delete them by hand in the CI project.
- **did not complete**, an alert: the sweep job failed or was cancelled before the sweep
  wrote its counts, or the sweep could not run. There is no result, which is not a clean
  one. Read the log and run the workflow again.
- **no leftover** (`:white_check_mark:`): only a manual run posts it.

A post Slack refuses, or a missing secret on `permitio/permit-python`, fails `Notify Slack`.
Its steps run whatever happened before them, and when its post does not succeed, its last
step posts that the run failed, with the run's link, using nothing from the checkout.

### Moving the PDP pin

Dependabot does not update `PINNED_PDP_IMAGE`. To move it to a new PDP release, first check
that `e2e (latest PDP image)` passed on that release: its `Start the PDP` step logs the
digest `:latest` resolved to. Then set `PINNED_PDP_IMAGE` to
`permitio/pdp-v2:<version>@<digest>`, where `<digest>` is the digest of the release's
multi-arch image index:

```sh
curl -s https://hub.docker.com/v2/repositories/permitio/pdp-v2/tags/<version> | jq -r .digest
```

Docker pulls by the digest; the tag only names it.

Then refresh the PDP spec snapshot the API coverage report reads, from a container of the
new image (see "API coverage report" below). Until then, the `Audit Script Tests` job fails:
a test there checks that `.github/api-specs/pdp.source.json` names the pinned image.

## CI

`.github/workflows/test.yml` holds every check a pull request must pass, and runs on every
pull request, every push to `main` and, before it builds, every release (see
[Releasing](#releasing)). A push to a pull request cancels the runs of its
older commits, so a pull request only runs its head; runs on `main` are never cancelled.
Only `CI` and the steps that delete a scratch environment or stop the PDP container keep
running after a cancel. Its last job, `CI`, is the one check to require: it
needs every other job in the workflow but the advisory ones (see below), and fails unless
each of them succeeded. A job that failed, was cancelled or was skipped fails it, because
GitHub counts a skipped required check as passing. The exceptions: `Dependency Review` runs
on pull requests only, so on a push it is skipped and `CI` passes; and in a release
`Dependency Audit`, `Post Audit Comment`, `Dependency Review` and `Docs` are skipped and `CI`
passes.
`Post Audit Comment` runs on every event, posts only on a pull request from a branch of this
repository, and elsewhere succeeds with its steps skipped. When the post fails, it warns that
the pull request's comment may show an older report and still succeeds: `Dependency Audit`
is the gate.

The `main` ruleset requires `CI` alone, by that name. Do not rename it: GitHub leaves a
required check that never reports pending, which blocks every pull request. The other jobs
can be renamed freely.

`.github/CODEOWNERS` makes the `@permitio/r-d` team the owner of every file, so GitHub asks
that team to review every pull request.

To add a job to `test.yml`, do one of these in the same change:

- add its id to the `needs` of the `ci` job, and set `EXPECTED_JOBS` in that job's step to
  the new number of jobs in `needs`;
- or, if it must not block a pull request, add its id to `ADVISORY_JOBS` in the `Check that
  CI needs every job` step of the `Workflow Hardening` job, with a comment saying why.
  There are two: `e2e-unpinned-pdp` (`e2e (latest PDP image)` and `e2e (cloud PDP)`) and
  `coverage-report` (`Coverage report`, see below).

That step fails `Workflow Hardening` when a job is in neither list, when an `ADVISORY_JOBS`
entry is not a job, is listed twice or is also in `needs`, when a job in `needs` sets
`continue-on-error` (a failed job that sets it reports success to `CI`), or when
`EXPECTED_JOBS` is not the number of jobs in `needs`. `CI` itself exits 2 when the number
of job results it gets is not `EXPECTED_JOBS`. When you delete a job, remove its id from
`needs` and lower `EXPECTED_JOBS`, or remove it from `ADVISORY_JOBS`.

`.github/workflows/security.yml` is the weekly dependency audit and secret scan. Every Monday
at 09:00 UTC, and when started with Run workflow, it runs the same audit as the `Dependency
Audit` job (`.github/actions/dependency-audit`), scans the whole history for secrets (see
[Secret scanning](#secret-scanning)) and posts the results to the Slack channel
`PERMITIO_SECURITY_ALERTS_SLACK_WEBHOOK_URL` points to. `.github/scripts/security-slack.ts`
words the message:

- An alert, with a header and `:rotating_light:`, for a HIGH or CRITICAL advisory, a
  verified secret, or any part of the run that failed, was cancelled or did not run: the
  audit or its reports, a scanner report, pip-audit, the exception list, TruffleHog, gitleaks
  or its upload to code scanning, the Dependabot count, or the start of the `release/3.x`
  scan. Each such part is marked `:x:` with what happened, beside the parts that ran. When
  no scan produced a result, the alert says the run failed and links it.
- A notice, one line with `:information_source:`, for anything else found: advisories below
  HIGH, gitleaks findings to review, and advisories the exception list accepts.
- Nothing, only when every part ran and found nothing.

The `Notify Slack` job and each of its steps run whatever happened before them, a
cancelled run included. When its post does not succeed (the checkout or Node failed, or the
script could not build or post the message), its last step posts that the run failed, with
the run's link, using nothing from the checkout.

Both carry every finding (each package with its versions, advisory count, worst severity and
fix), the scanner reports that could not be read, the exception list's problems and accepted
advisories, the TruffleHog, gitleaks and `release/3.x` results, the open Dependabot pull
requests and the oldest one's age, and the branch, commit and run. Neither mentions `@here`
or `@channel`. A run on `main` also starts the workflow on `release/3.x`, where
that branch's own copy does the same with its own scripts (see
[Releasing a 3.x security fix](#releasing-a-3x-security-fix)); when it cannot start it,
because `release/3.x` does not exist or GitHub refused, the job that starts it fails and the
`main` message says so. It gates no pull request. Neither do the schema drift check
(`schema-drift.yml`), the weekly API coverage run (`api-coverage.yml`) and the daily sweep
of leftover scratch environments (`scratch-env-sweep.yml`). The
`RELEASE_SKIP_AUDIT_GATE` variable (see [Releasing](#releasing)) skips only the release
workflow's Security Gate: nothing skips the `Dependency Audit` job or the weekly audit.

actionlint shellchecks the bash in workflows but not in the local actions under
`.github/actions`, so the `Shellcheck the local actions` step of `Workflow Hardening` does
that, with the options actionlint uses.

The repository's Actions settings allow only the actions GitHub owns and those of
`aquasecurity/setup-trivy`, `aquasecurity/trivy-action`, `astral-sh/setup-uv`,
`pypa/gh-action-pypi-publish`, `rhysd/actionlint`, `slackapi/slack-github-action` and
`zizmorcore/zizmor-action`, each pinned to a full commit SHA. A workflow that uses any other
action, itself or through an action it uses, does not start. Install another tool from its
release, pinned by version and checksum, as the secret scans install gitleaks and TruffleHog
with `.github/scripts/install-release-binary.sh`, or have a maintainer add the action to
that list (Settings, Actions, General) before a pull request uses it.

`.github/workflows/outside-prs.yml` posts each pull request that someone outside the team
opens to the #github-support channel (see [Organization secrets](#organization-secrets)). It
runs on `pull_request_target`, which GitHub blocks in public repositories unless an Actions
event policy allows it, so it needs an organization policy that allows `pull_request_target`
for the path `.github/workflows/outside-prs.yml`. Without one, or once the file has another
name than the policy's, every run ends in `startup_failure` without running its job, and
nothing on the pull request shows it. Keep the policy to that path: a policy's event rules
are an allowlist, so one that covers every workflow and allows only `pull_request_target`
would stop the others' `push`, `pull_request` and `schedule` runs. `pull_request_target`
gives a fork's pull request the secret too, so the workflow checks out only the default
branch and runs nothing from the pull request; `test_ci_checks.py` lists its steps and fails
when one is added or changed.

### Coverage report

The `Coverage report` job shows the SDK's line coverage, which is a different thing from the
[API coverage report](#api-coverage-report). The `pytest` job and both legs of
`e2e-unpinned-pdp` run their tests under `coverage run`, with the settings in
`[tool.coverage]` in `pyproject.toml`: the `permit` package is measured, without the
generated `permit/api/models.py`. Each job uploads its data in a directory named after its
artifact, and the job combines it and writes the artifacts the data came from, the total and
a table of the files with lines no test ran to its job summary
(`.github/scripts/coverage_summary.sh`). A job that failed before its tests ran uploads no
data, and a data file coverage cannot read is left out (the summary says how many, from
which artifacts), so check the artifact list before reading a lower total as your change's.
It never blocks a merge: `CI` does not need it, it sets `continue-on-error`, and when there
is no data, or data it cannot read, it writes that to the summary instead of failing. It
sets no threshold, and a release skips it. The same report for the offline tests, locally:

```sh
uv run coverage run -m pytest -m "not e2e"
uv run coverage combine
uv run coverage report --skip-covered
```

### Secret scanning

The `Secret Scan` job of `test.yml`, which `CI` needs, runs gitleaks on the commits a pull
request adds (its base to its head), or on a push to `main` the commits the push adds,
through `.github/scripts/gitleaks-scan.sh`. gitleaks reads its rules and allowlist from
`.gitleaks.toml` and the findings accepted as not secret from `.gitleaksignore`. The job
fails on a finding, printed as an annotation with where it is and its fingerprint but not
the secret, and fails without scanning when `.gitleaks.toml` is missing or git cannot read
the range. A secret that reached a commit stays in the history, so revoke it where it was
issued; removing it in a later commit does not help. When a finding in your pull request is
not a secret, allowlist its exact value or its path in `.gitleaks.toml`, with a comment
saying why, or end its line with a `gitleaks:allow` comment. Do not list it in
`.gitleaksignore`: a fingerprint names its commit, and a squash merge puts the change on
`main` in a new commit, which the push's scan then fails on. `.gitleaksignore` is only for
findings in commits already on `main`. To scan your branch the way the job does:

```sh
gitleaks git --config .gitleaks.toml --redact --log-opts="origin/main..HEAD"
```

Every Monday, with the dependency audit, `security.yml` scans the whole history twice:

- `gitleaks (whole history)` runs gitleaks with the same config and uploads its findings,
  redacted, to code scanning (Security, Code scanning), where they wait for review. They do
  not fail the job; the job fails when gitleaks cannot scan.
- `TruffleHog (verified secrets)` runs TruffleHog through
  `.github/scripts/trufflehog-verified.sh` and keeps only the secrets it verified, by
  authenticating with each candidate at its provider, still work. A verified secret fails
  the job, and the weekly Slack message, which carries both results, says so. The job's log
  is as public as the repository, so it gives only how many verified secrets there are and
  their detectors; the job posts each one's file, line and commit to Slack itself. Nothing
  shows the secret. Revoke it where it was issued. Its candidates include credentials in
  URLs, so the hosts they name get a sign-in attempt each week, and providers may log a
  failed sign-in.

The jobs install gitleaks and TruffleHog from their GitHub releases, each pinned by version
and by the SHA-256 of the archive (`.github/scripts/install-release-binary.sh`). Dependabot
does not update those pins: to move one, change the version and the checksum, taken from the
release's `checksums.txt`, in every workflow that installs it. `test_secret_scans.py` checks
that they pin the same gitleaks.

### Organization secrets

The workflows read four secrets, all of them the organization's, and no other. Each name
starts with `PERMITIO_` because GitHub refuses secret names that start with `GITHUB_`, and
so that none collides with a repository secret: a repository secret with the same name as
an organization secret wins.

- `PERMITIO_SDK_CI_PROJECT_API_KEY`: an API key of the CI project. The CI project is the
  one the key belongs to, which `scratch_envs.py` asks the API for; an organization's or an
  environment's key fails the job (see
  [Leftover scratch environments](#leftover-scratch-environments)). The `pytest` and `e2e`
  jobs of `test.yml`, on pull requests, on `main` and in
  each release, create their scratch environment with it, read that environment's API key,
  and delete the environment when they end. On a push to `main`, the `pytest` job also
  gives it to `tests/test_environment_copy_e2e.py`, and to no other test, as that test's
  project-level key, and deletes that test's environments with it. The runs GitHub starts
  for Dependabot get Dependabot secrets only, so on Dependabot's pull requests those jobs
  skip their e2e tests (see [End-to-end tests](#end-to-end-tests)).
  `scratch-env-sweep.yml` lists the scratch environments those jobs left behind with it,
  and deletes them once asked (see
  [Leftover scratch environments](#leftover-scratch-environments)).

  The key is project-level (the environment-copy step fails unless it is). It can create,
  change and delete every environment of the CI project, read each one's API key, and
  change their policies and data. Most steps that read it run only `curl`, or
  `scratch_envs.py`, which imports only the standard library, under `python3 -I`. The
  environment-copy step is the exception: `copy_async()` and `get_copy_result()` accept
  only a project-level or organization-level key, so the step runs a pytest process with
  the key in its environment, and every package installed from `uv.lock` can run code in
  that process. So the step runs on pushes to `main` only, after review, and never on a
  pull request. A compromised dependency that reaches `main`, for example through a
  Dependabot update, would still get the key on the next run there. The alternative is a
  throwaway project with nothing else in it, and a second secret holding that project's
  key for this one step, so that a leaked key reaches only that project. The repository
  keeps the one key for now (PER-20664). If it leaks, revoke it in the CI project and store
  a new one.
- `PERMITIO_RND_SLACK_WEBHOOK_URL`: the Slack incoming webhook of the R&D channel, which
  the `Notify Slack` jobs of `schema-drift.yml`, `api-coverage.yml` and
  `scratch-env-sweep.yml`, and the `Announce the release in Slack` job of
  `python-sdk-publish.yml`, post to.
- `PERMITIO_SECURITY_ALERTS_SLACK_WEBHOOK_URL`: the Slack incoming webhook of the security
  channel, which the `Notify Slack` and `TruffleHog (verified secrets)` jobs of
  `security.yml` post to.
- `PERMITIO_SUPPORT_GITHUB_SLACK_WEBHOOK_URL`: the Slack incoming webhook of the
  #github-support channel, which the `Notify Slack` job of `outside-prs.yml` posts to when
  someone outside the team opens a pull request. An author with write, maintain or admin
  access to the repository is on the team, and a bot's pull request is skipped; when GitHub
  does not give the author's access, `author_association` decides. The workflow was copied
  from `permitio/opal`'s `outside-prs.yml` (permitio/opal#1047), and here posts through
  `.github/scripts/outside-prs-slack.ts`.

Without its webhook, a job on `permitio/permit-python` fails, so a weekly scan or a release
nobody was told about shows red in Actions; on a fork, or a pull request's run,
`outside-prs.yml`'s included, it posts nothing and logs a notice. The Slack scripts
(`.github/scripts/slack.ts`) also fail the step when the secret is not a
`https://hooks.slack.com/services/` URL or Slack refuses the post, and never print the
webhook.

`GITHUB_TOKEN`, the token GitHub creates for each run, is not a stored secret. A release
reads `PERMITIO_SDK_CI_PROJECT_API_KEY` only to run `test.yml` (see [Releasing](#releasing)),
and publishes to PyPI with no secret. `release/3.x` keeps its own workflows, which read the
repository's secrets under their former names (`PROJECT_API_KEY`, `SLACK_WEBHOOK_URL` and
`SECURITY_SLACK_WEBHOOK_URL`). Keep no other secret in the repository: delete any secret that
no workflow on any branch reads, and revoke the credential behind it where it was issued.

`test_ci_checks.py` reads every workflow, every local action and `.github/dependabot.yml`.
It fails when they read a secret this list leaves out, when nothing reads a secret the list
names, or when they read secrets without naming one: `toJSON(secrets)`, a computed
`secrets[...]` index, or `secrets: inherit`, and it fails on a read of a former repository
secret name. To add a secret, add it to this list and to `ORGANIZATION_SECRETS` in that test
in the same change.

## Regenerating the sync stubs

The blocking client, `permit.sync.Permit`, wraps the async classes at runtime, which type
checkers cannot follow. `permit/_sync_types.pyi` declares the blocking signatures for them
and is generated from the async classes. After changing an async API class, regenerate it:

```sh
uv run python scripts/generate_sync_stubs.py
```

The stub copies each async method's docstring, so an editor shows it for the blocking client
too. In the docstrings' ```` ```python ```` examples, the generator drops the `await` before
each call of a method the blocking class makes blocking, and stops with an error when an
example awaits anything else or uses `async with`, `async for` or `async def`, which have no
blocking form. Examples in other fences are copied as they are, and
`tests/test_typing_surface.py` fails if one of them awaits a blocking method.

Type checkers read a stub's annotations in the finished class, where a method named `list`
hides the builtin `list`. So wherever an annotation names a builtin that a method of the
same class hides, the generator writes `builtins.` before it, as in `builtins.list[str]`. It
stops with an error when such a method hides a name that is not a builtin, such as an
imported class, which `builtins.` cannot reach.

## Regenerating the API models

`permit/api/models.py` is generated from the Permit OpenAPI spec as pydantic 2 models whose
base class is `permit.api.model_base.PermitBaseModel`, then hand-edited in a few places.
Regenerating overwrites those edits, so they have to be re-applied by hand.

1. Regenerate:

   ```sh
   bash scripts/generate_models.sh
   ```

   The script runs the generator through `uvx`, pinned to 0.33.0, the release that produced
   the current file. Its `--exclude-newer` date freezes the generator's dependencies and
   formatters, so an unchanged spec regenerates the same models, and those dependencies do
   not install on Python 3.14, hence `--python 3.11`. The comments in the script explain the
   generator flags, such as `--use-default-kwarg` and `--base-class`.

2. Re-apply the hand fixes: the entries in `.github/scripts/schema_drift_allowlist.json`
   whose reason says "by hand", the block of old class names at the end of the file when there
   is one (step 4), the `_missing_` method of `ErrorCode`, which makes a code the API adds
   later parse instead of failing the error body, and `PermitBaseModel` as the first base of
   `EmailConfigurationCreate` and `EmailConfigurationRead`, without which their validation
   errors show the refused value, an SMTP password or a Mailgun API key. The schema drift
   check sees none of the three, but `tests/test_public_names.py` fails while `__all__` lists
   a name the models no longer define, `tests/test_regenerated_models_offline.py` fails
   without the method, and `tests/test_validation_errors_hide_input_offline.py` fails without
   the base.

3. Do not run `ruff format` on it: `permit/api/models.py` is excluded from ruff and typos
   in `pyproject.toml` and keeps the generator's formatting, so the diff shows only API changes.

4. Add each new model to `__all__` in `permit/__init__.py`: `from permit import *` binds only
   the names `__all__` lists, and type checkers treat only those as exported.
   `tests/test_public_names.py` fails until the list matches. A name the models import for
   their own use, such as one from `typing`, goes in that test's `NOT_EXPORTED` instead. Keep
   every name a release exported until the next major: when the schema renames a class, add the
   old name to the block at the end of the file as an alias of the new class; when it drops one,
   keep the class by hand with an allowlist entry. List either in the README's Deprecations
   section, so users know the next major removes it.

5. Run the schema drift check, the offline tests and `uv run prek run --all-files`.

### Schema drift check

`.github/scripts/check_schema_drift.py` runs the same generator with the same flags (a unit test
keeps it equal to `scripts/generate_models.sh`) and compares the result with `permit/api/models.py`
by structure: classes, whether each is a `RootModel`, fields, types, required or optional, defaults,
aliases, the `extra` of `model_config` and enum members. A difference that makes the SDK send what
the API rejects, or reject what it returns, fails the check. A class or optional field the SDK lacks
is only reported. That includes a class deleted from `permit/api/models.py`: the schema has classes
no SDK method uses, and a class the SDK does not have cannot change what it sends or parses. Known
differences are listed in `.github/scripts/schema_drift_allowlist.json` with a one-line reason each,
and an entry that no longer matches fails the check until it is removed.

```sh
uv run python .github/scripts/check_schema_drift.py --models permit/api/models.py \
  --allowlist .github/scripts/schema_drift_allowlist.json
```

It exits 0 (no new failing drift and no stale entry), 1 (new failing drift or a stale entry)
or 2 (the comparison did not run). `.github/workflows/schema-drift.yml` runs it weekly, on
manual dispatch and on pull requests that change `permit/api/models.py`,
`.github/scripts/check_schema_drift.py`, `.github/scripts/schema_drift_allowlist.json` or the
workflow itself.

#### When the schema drift job fails

The API schema changes without a commit here, so a red scheduled run (Mondays 08:00 UTC) is
the only sign that the models fell behind. The `Notify Slack` job posts it to the channel
the `PERMITIO_RND_SLACK_WEBHOOK_URL` secret points to, with
`.github/scripts/schema-drift-slack.ts`. It
runs after the drift job whatever its result, a cancelled run included, posts an alert for
every scheduled run that did not pass, and posts the result of every manual run, so Run
workflow tries the Slack path on demand. A post that Slack rejects, or a missing secret on
`permitio/permit-python`, fails `Notify Slack`; when its post does not succeed, its last
step posts that the run failed, with the run's link.

The SDK maintainers own a red scheduled run, and fix it before the next scheduled run, seven
days later. The Slack alert says which of two things happened:

- **API schema drift found** (exit 1): the check ran and found new failing drift or a stale
  allowlist entry; the job summary lists each one. Regenerate the models (above), or, for a
  difference the SDK keeps on purpose, add an allowlist entry whose reason says why and
  names the ticket that decided it. When the API returns something other than its schema,
  follow the API and name the ticket that fixes the schema. Delete each stale entry.
- **API schema drift check did not complete** (exit 2, or the job failed or was cancelled
  before the check finished): there is no result, which is not a clean one. The alert quotes
  why when the check said so, for example that the schema download answered HTTP 500. Read
  the log and run the workflow again. If it fails the same way, the job itself is broken,
  and fixing it has the same deadline.

## API coverage report

`.github/scripts/api_coverage.py` reports which operations of the Permit API the SDK covers
(PER-16337). An operation counts as covered when an offline test sends a request that
matches it: `tests/api_coverage_recorder.py`, a pytest plugin that `tests/conftest.py`
loads, writes down the method and path of every request the tests send when it is given a
record file, and does nothing otherwise. The report matches each request to an operation
of two specs: the control plane's (`https://api.permit.io/v2/openapi.json`) and the
container PDP's (`/openapi.json` on the PDP image `PINNED_PDP_IMAGE` names). It reads them
from the operation inventories committed under `.github/api-specs/`, each with a
`.source.json` file that says where and when it was taken. Request and response shapes are
the schema drift check's job (above), not this one's.

```sh
uv run pytest -q -m "not e2e" --api-coverage-record /tmp/offline.jsonl
uv run python .github/scripts/api_coverage.py report \
  --spec control-plane=.github/api-specs/control-plane.json \
  --spec pdp=.github/api-specs/pdp.json \
  --allowlist .github/scripts/api_coverage_allowlist.json \
  --record /tmp/offline.jsonl
```

An operation no offline test sends a request to must be in
`.github/scripts/api_coverage_allowlist.json`, with the stage the spec gives it (`GA`,
`EAP` or `deprecated`), a status and one reason:

- `excluded`: the SDK does not mean to cover it.
- `deferred`: planned, with the ticket that plans it.
- `untested`: an SDK method sends it, but no offline test does. The reason names the method.

A request that matches no operation in either spec is SDK-only, and needs an `sdk_only`
entry: `undocumented` (the SDK calls a route the spec does not list, with a ticket) or
`test-only` (a made-up route a test sends to). An entry's path may use `{name}` for a path
segment.

The report exits 1 on a GA operation that is neither covered nor allowlisted, on a stale
entry (its operation is covered now, or is not in the spec, or no request matches an
`sdk_only` entry), on an entry whose stage no longer matches the spec, and on an SDK-only
request no entry explains. EAP and deprecated operations that are not allowlisted are
listed, but do not fail it. It exits 2 when it did not run: a spec it cannot read or that
lists too few operations, an invalid allowlist, or a record that is missing, comes from a
session that failed or did not finish, or holds too few requests.

So when an offline test starts sending an allowlisted operation's request (the wire test
of a new method for a `deferred` operation, or a new test for an `untested` one), its
entry has to go in the same change. A method's wire test with `proxy_facts_via_pdp` on may
also send a `/facts/...` request that the PDP forwards to the control plane but does not
list in its spec; that request needs an `undocumented` `sdk_only` entry. Every public
method of the facts APIs has such a test: `tests/facts_methods.py` pins the request each one
sends with the proxy on, the tests of the PDP's waits and of the cloud PDP's 404 run on each,
and a new facts method fails `test_every_public_facts_method_has_a_case` until it has a case
there.

A method's wire test is in the offline module of its API, for example
`tests/test_schema_offline.py` (resources, their attributes, relations and roles, roles,
condition sets and condition set rules), `tests/test_facts_operations_offline.py` (the bulk
and single-object facts methods with the proxy off and on, and user invites) or
`tests/test_projects_environments_offline.py`. Such a module calls the method on the async
and the blocking client with the helpers of `tests/utils.py` (`invoke`, `sent_headers`,
`ApiError`), and checks the request, its headers, what the response parses into and the
error an API error response raises. The schema and the projects and environments modules,
and `tests/test_fix_resource_actions.py`, fail `test_every_public_method_has_a_case` until
every public method of their APIs has a case; the facts operations module holds only the
user invite methods to that, with `test_every_public_user_invites_method_has_a_case`. Add a
new method's wire test there in the same change, so that its operation never needs an
`untested` entry.

CI runs the report in two places:

- The `API Coverage` job in `.github/workflows/test.yml`, on every pull request, against
  the committed snapshots. The `pytest` job records its requests too, and the report's
  end-to-end column shows which operations its e2e tests got a 2xx or 3xx answer from,
  or "not run" when there is no record.
- `.github/workflows/api-coverage.yml`, weekly and on manual dispatch, against the live
  control-plane spec. It lists how the live spec differs from the committed snapshot,
  and fails on an untriaged GA operation. When a scheduled run fails, cannot run or is
  cancelled, its `Notify Slack` job posts an alert (`.github/scripts/api-coverage-slack.ts`)
  that marks each part: the offline tests, the spec download with the HTTP status it got,
  the report with its counts or why it did not run, and the upload of `api-coverage-live`.
  A manual run posts its result whatever it is. When the post does not succeed, the job's
  last step posts that the run failed, with the run's link.

When the live spec changes, refresh the control-plane snapshot. The weekly run's
`api-coverage-live` artifact holds a ready one under `live/`; or take it yourself:

```sh
curl -fsS -o /tmp/openapi.json https://api.permit.io/v2/openapi.json
uv run python .github/scripts/api_coverage.py snapshot control-plane /tmp/openapi.json \
  --source https://api.permit.io/v2/openapi.json
```

For the PDP, start a container of the pinned image with an environment's API key, as in
"End-to-end tests" (it answers 503 until it has loaded that environment's configuration),
then:

```sh
curl -fsS -o /tmp/pdp-openapi.json http://localhost:7766/openapi.json
uv run python .github/scripts/api_coverage.py snapshot pdp /tmp/pdp-openapi.json \
  --source "GET /openapi.json on a container of $PDP_IMAGE (PINNED_PDP_IMAGE in .github/workflows/test.yml)"
```

Commit the snapshot together with the allowlist entries for whatever it adds.

## The API reference site

<https://permitio.github.io/permit-python/> is the SDK's API reference, generated from its
docstrings and type annotations by [Zensical](https://zensical.org/) and mkdocstrings.
`mkdocs.yml` configures it, the pages are under `docs/`, and the tools are exact pins in the
`docs` dependency group. Guides stay on docs.permit.io, which every page links to.

Zensical also writes [`llms.txt`](https://llmstxt.org) at the root of the site: a list of the
pages, each linked to a Markdown copy of the page that it writes beside the page's HTML, such
as `reference/permit/index.md`. The sections of the `llmstxt` plugin in `mkdocs.yml` say which
pages it lists, in which order; a page they do not list gets no copy.

Build it the way CI does, into `site/` (gitignored):

```sh
uv run --locked --group docs python .github/scripts/check_docs_build.py
```

That runs `zensical build --strict --clean` under the docs build gate, which the `docs` job
in `.github/workflows/test.yml` runs too, and which fails on any warning in the build log and
on any broken link in the site:

- `--strict` fails the build on a broken link to a page, a missing anchor, a cross-reference
  that resolves to nothing, or a `:::` line that names no object.
- `--strict` checks only the links of the pages under `docs/`, before they are rendered. The
  links in docstrings, and in `README.md` and `MIGRATION.md`, which the home page and
  "Upgrading" include, come later, so the gate reads the built site: each relative
  link must reach a page or file of the site, and its `#anchor` an id on that page. It lists
  each broken one with the built page that has it, such as
  `reference/api/roles/index.html: ../../nope/: reference/nope/index.html does not exist`.
- What the build logs while it renders the pages does not fail it: Griffe's docstring
  warnings, such as an `Args:` entry for a parameter the function does not have, and any
  warning from mkdocstrings, a Markdown extension or the Griffe extension. The build still
  ends with "No issues found". The gate runs Zensical under a logging handler that prints each
  of those records with its level, as
  `WARNING:mkdocs.plugins.griffe:griffe: <file>:<line>: <message>`, and fails on those lines,
  so fix every one.
- `--clean` empties Zensical's page cache (`.cache/`, gitignored). Without it, a build renders
  only the pages whose sources changed, and does not print the warnings of the pages it
  skips.
- The site must have `llms.txt`, written by this build, and a Markdown copy of every page
  but `404.html`. The gate lists each one that is missing, such as
  `reference/new/index.md: the Markdown copy of reference/new/index.html; ...`.

The gate exits 0 when the build passed, 1 when it failed, logged a warning, left a broken
link or lacks a file of the `llms.txt` output (it lists each one at the end), and 2 when the
build did not run to the end, so there is no result: `zensical` is not installed, a signal
stopped the build, or the build wrote no `site/index.html`. An error from `uv run` itself,
such as an out-of-date `uv.lock`, comes before the gate starts, so no verdict follows it; CI
installs the docs group in a step of its own, which fails instead.

The gate reads Zensical's log and the pages it writes, which a Zensical release can change, so
the `docs` job then runs `.github/scripts/test_check_docs_build_with_zensical.py`. It builds a
one-page site with the installed Zensical and checks that the gate passes it as it is and
fails it on a Griffe warning, a missing anchor and a broken link in a docstring. A docs-tools
update that hid one of them from the gate fails there. Run it with:

```sh
uv run --locked --group docs pytest -c .github/scripts/pytest.ini \
  .github/scripts/test_check_docs_build_with_zensical.py
```

To preview the site while editing, run
`uv run --locked --group docs zensical serve` and open <http://localhost:8000>. It rebuilds on
every change to `docs/`, the SDK, the Griffe extension, `README.md` or `MIGRATION.md`.

Docstrings are Google style, and the site renders their text as Markdown. Their examples are
fenced code blocks (```` ```python ````, or ```` ```pycon ```` for a doctest) in an
`Examples:` section, which render as code. Put a placeholder such as
`<resourceKey:actionKey>` in backticks, or the page renders it as an HTML tag, which the
browser hides. Write a `Returns:` or `Yields:` section as one item with no `type:` prefix and
its continuation lines indented, and leave a blank line above a list. None of these mistakes
makes the build log a warning, so `tests/test_docs_griffe_extension.py` checks every
docstring, the stub's and the models' included, and names each one it finds.

`scripts/docs_griffe_extension.py` makes the pages show what a type checker sees: the blocking
classes come from `permit/_sync_types.pyi`, a `@contextmanager` method returns an
`AbstractContextManager` of what it yields, and a pydantic field's `Field(description=...)`
becomes its docstring, with each placeholder the API spec writes in it put in backticks.
`tests/test_docs_griffe_extension.py`, part of the offline suite, checks it.

- **A page.** Write it under `docs/` and add it to `nav` in `mkdocs.yml`. A page under
  `docs/reference/` gets into `llms.txt` through the last pattern of the `llmstxt` plugin's
  Reference section; list it above that pattern to place it in the order of `nav`. Any other
  page needs an entry in a section of the plugin, or the gate fails for want of its Markdown
  copy. A line `::: permit.module.Name` renders that object. The home page and
  "Upgrading" include `README.md` and `MIGRATION.md`: edit those files, and link from
  them with absolute URLs, which work on GitHub, PyPI and the site alike. In them, and on any
  page, indent a list, a table, a code block or a second paragraph that belongs to a list item
  by 4 spaces, and leave a blank line above the next item after such a block. GitHub nests a
  block from 2 spaces and starts an item without the blank line, but the site's Markdown does
  neither: it moves the block out of the item, flattens a nested list, or joins the next item
  to the paragraph above it, and logs no warning.
- **An API class.** Copy a page under `docs/reference/api/`: it documents the async class,
  then its blocking twin from `permit.api.sync_api_client`. Add the page to `nav` and to the
  table in `docs/reference/api/index.md`.
- **A model.** `docs/reference/models.md` lists the models of `permit.api.models` that a
  public method takes or returns. When a method starts or stops using one,
  `tests/test_docs_griffe_extension.py` fails and names it; add it to, or remove it from,
  the alphabetical `members` list on that page.

Pull requests build the site but never deploy it. `.github/workflows/docs-deploy.yml`
(Deploy Docs) builds it through the same gate and deploys it to GitHub Pages when a release
is published, or a prerelease is changed to a release (a prerelease itself does not deploy),
and when started by hand with Run workflow. The site has one version, the newest release's
from `main`. Deploy Docs' first job, **Release from main**, decides with the release branch
check (`.github/scripts/check_release_branch.py --docs`, see [Releasing](#releasing)): a run
on `main` deploys, and so does a run on the tag of a release that check passes from `main`. A
3.x release, or a run started on a 3.x tag, builds and deploys nothing. Any other ref fails
the job and deploys nothing: a tag not in the release form, a 4.x tag on a commit that is not
on `main`, or a branch other than `main`.

A release runs Deploy Docs as it is at the tagged commit, and older commits' copies do not
have that job. So the `github-pages` environment (Settings, Environments) also accepts
deploys only from `main` and from tags matching `v[4-9]*` or `v[1-9][0-9]*`, the tags of 4.x
and later. It refuses `v3.*`, a tag with a leading zero such as `v03.2.1`, and any other tag,
such as `vdocs`. Deploy Docs does not wait for the PyPI upload ([Releasing](#releasing)): if
the publish workflow fails, the site documents a version PyPI does not have until the release
is fixed.

## Building

```sh
uv build    # sdist and wheel into dist/
```

`dist/` is the only build output; uv's build backend leaves no `build/` or `*.egg-info`
directory behind.

## Releasing

To release version `X.Y.Z`:

1. In a pull request, run `uv version --no-sync X.Y.Z`, which changes the version in
   `pyproject.toml` and `uv.lock` and nothing else. On a new minor or major version, also
   update the supported-versions table in `SECURITY.md`. From 4.0.0, keep a row there for the
   last 3.x minor version, such as `| 3.2.x | Security fixes until YYYY-MM-DD |`, until 12
   months after 4.0.0's release date. On 4.0.0, also put that date in the text above the
   table. Merge it.
2. Publish a GitHub release whose tag is `vX.Y.Z`, on that merge commit. Keep the `v`: the
   `github-pages` environment accepts the API reference site's deploy only from `main` and
   from `v` tags of 4.x and later (see [The API reference site](#the-api-reference-site)).

These steps release 4.x and later from `main`. 3.x is released from `release/3.x` instead
(see [Releasing a 3.x security fix](#releasing-a-3x-security-fix)).

The publish workflow fails a release while `SECURITY.md` still says `YYYY-MM-DD` (step 1).
`MIGRATION.md` tells users to download `permit-python-4-migration.skill` from the 4.0.0
release, so before you publish 4.0.0, build it from the merge commit of step 1 and attach it
to the GitHub release. Attach a new one to a later release that changes the skill:

```sh
cd skills
zip -r ../permit-python-4-migration.skill permit-python-4-migration -x '*/__pycache__/*'
```

Publishing a GitHub release runs `.github/workflows/python-sdk-publish.yml`. It runs on
`published` only, so saving a draft publishes nothing. The release tag must be `vX.Y.Z`,
optionally followed by `aN`, `bN` or `rcN`, then `.postN`, then `.devN`, with no leading zero
in any number: a version as PEP 440 normalizes it, such as `v4.0.0rc1` or `v4.0.0.post1`.
Any other tag fails the release before the build, including `X.Y.Z` without the `v`, which
the `pypi` environment would refuse to deploy after the build, the hyphenated `X.Y.Z-rc.N`
form older releases used, and `vX.Y.Z.N`, which would publish a final release the commit
does not declare. Its `X.Y.Z` must equal the `X.Y.Z` that
`[project].version` in `pyproject.toml` begins with at the tagged commit
(`.github/scripts/check_release_version.py`), so a tag on a commit that does not declare that
version, such as one on `main` before the version-bump pull request merged, fails before
anything is built. The check does not tie the tag to the merge commit:
a tag on a later commit that still declares the version passes it, so tag the commit that
step 2 above names. The tag then sets the published version, suffix included: the build
writes it into `[project].version`. PyPI accepts each version once, so a version published
from the wrong commit could not be replaced.

A published GitHub release is immutable, and its tag cannot be moved. So when a release
fails a check that runs before the build because of its tag or its commit (**Tagged commit is
on its release branch**, or the tag check of **Build distribution**), fixing it takes a new
release with a new tag on the right commit: the next patch version, or the same version with
a `.post1` suffix. A 3.x release that failed the branch check only for being Latest, a
release whose branch check did not run because a git or gh command failed, such as for a
GitHub outage or a token error (**Release branch check did not run**), and a release whose
later job failed, such as a flaky test or an upload PyPI refused, can re-run that job on the
same tag.

Publish one release at a time. A second release waits for the first to finish rather than
cancelling it, but GitHub keeps only one waiting run: a third release cancels the waiting
one, which must then be re-run. Two checks run first, and the build starts only if both
pass:

- **Tagged commit is on its release branch** fails unless the tagged commit is on the
  branch the tag's major version is released from: `main` for 4.x and later, `release/3.x`
  for 3.x (`.github/scripts/check_release_branch.py`, `git merge-base --is-ancestor`). It
  fails a tag of any other major, and a 3.x release while `release/3.x` does not exist or
  while the release is marked Latest. A release runs the workflow as it is at the tagged
  commit, so the job fails a release from a commit that is not on its branch only when that
  commit's workflow has the job, as an older branch's may not. Releases from other commits
  are stopped by the `pypi` environment's rules and the release-tag ruleset (below).
- **Tests** runs every job of `.github/workflows/test.yml` on the tagged commit, through
  `workflow_call`, as `CI` runs them on a pull request: the `pytest` job with its e2e
  tests, the offline tests on every supported Python, the secret scan, the CI script tests
  and the rest. It takes about ten minutes, and its e2e jobs create and delete scratch
  environments in the CI project with `PERMITIO_SDK_CI_PROJECT_API_KEY`. Its `CI` job must
  pass. In a
  release, `test.yml` skips the dependency audit and its pull request comment (the
  Security Gate below replaces them), dependency review, the docs build (`docs-deploy.yml`
  builds the site on release), and `e2e-unpinned-pdp` and the coverage report, which are
  advisory.

Then three jobs, each of which runs only if the one before it passed:

1. **Build distribution** checks the tag against `pyproject.toml` as described above, then
   builds the sdist and the wheel with the uv version and checksum pinned in the workflow.
   It fails if either one lacks `permit/py.typed` or `permit/_sync_types.pyi`, or ships a
   package other than `permit`: the wheel may hold only `permit/` and its `.dist-info`, and
   the sdist nothing outside its `permit-X.Y.Z/` directory and no directory in it but
   `permit/` (`.github/scripts/check_dist_contents.py`). Pull requests run the same script:
   one leg of the `compatibility` job in `.github/workflows/test.yml` builds both files and
   checks them with it.
2. **Security Gate** scans the runtime dependency trees with `.github/scripts/audit-deps.sh`
   and fails on any fixable HIGH or CRITICAL advisory. The report is kept as the
   `release-dependency-audit` artifact for 90 days. A maintainer can release past the gate
   by setting the repository variable `RELEASE_SKIP_AUDIT_GATE` to that release's exact tag,
   such as `v3.0.1`. The audit still runs and its report still goes to the job summary, but
   nothing in it blocks the release, nor does an empty or unparsable scanner report. A value
   left behind matches no later tag; delete the variable after the release anyway.
3. **Publish to PyPI** uploads the two files with PyPI trusted publishing, so the job needs
   no PyPI token. PyPI accepts the upload because the `permit` project on pypi.org lists
   repository `permitio/permit-python`, workflow `python-sdk-publish.yml` and environment
   `pypi` as a trusted publisher. Renaming the workflow file or the environment needs the
   same change on pypi.org first, or the next release cannot upload. PyPI does not check
   which branch or tag the job ran from, so a branch that edits the workflow to run on push
   could upload too; the `pypi` environment's settings (Settings, Environments) stop it. The
   environment deploys only from tags matching `v[0-9]*`, each deployment waits for the
   approval of the `@permitio/r-d` team, and admins cannot bypass either rule. The
   `Release tags` ruleset (Settings, Rules) lets only the organization's and the
   repository's admins create, move or delete tags matching `v[0-9]*` or `[0-9]*`.

Releases read one secret, `PERMITIO_SDK_CI_PROJECT_API_KEY`, which the release passes by
name to the **Tests** run (see [Organization secrets](#organization-secrets)). The publish
job has no token to fall back on: if PyPI does not accept the job as a trusted publisher,
the upload fails and nothing is published. To
recover, fix the trusted publisher on pypi.org and re-run the failed job within 7 days,
while GitHub still keeps the built files. Releases up to 3.0.1 uploaded with a PyPI API
token stored as the `PYPI_TOKEN` secret. Once a release has reached PyPI through trusted
publishing, delete that secret and revoke the token on pypi.org: nothing reads it.

**Announce the release in Slack** runs once every other job has ended, whatever their
results, and posts to the channel `PERMITIO_RND_SLACK_WEBHOOK_URL` points to
(`.github/scripts/release-slack.ts`). When **Publish to PyPI** passed, it posts the version,
the release's name and link, the PyPI link, and whether it is the Latest release from `main`
or a security release from a maintenance branch. When any job failed or was cancelled, it
posts that the release failed: the version, each job's result, and the run's link. No job
needs it, so it cannot stop or fail the publish. A post Slack refuses, or a missing secret on
`permitio/permit-python`, fails that job alone; when its post does not succeed, its last
step posts that the run failed, using nothing from the checkout.

None of the release's own jobs uses the Actions cache, and each has a timeout. The jobs of
**Tests** are `test.yml`'s, with their own caches and timeouts.

### Releasing a 3.x security fix

From 4.0.0, `main` is 4.x. 3.x gets security fixes, and only those, for 12 months after
4.0.0's release date, the date `SECURITY.md` gives. A security fix includes a runtime floor
raised past an advisory rated HIGH or above. They are released from `release/3.x`, a branch
cut from the `v3.2.0` tag, which the same rules as `main` protect: pull requests only, the `CI`
check and a code owner's review, no force push and no deletion.

1. Fix it on `main` first, in a pull request, as any change, and merge it. Fix it on
   `release/3.x` alone only when `main` does not have the problem.
2. Pick the fix into a branch from `release/3.x`, and open a pull request into
   `release/3.x`:

   ```sh
   git fetch origin release/3.x
   git switch -c fix/3x-<what> origin/release/3.x
   git cherry-pick -x <the merge commit on main>
   ```

   Resolve what does not apply, and keep the change to the fix itself: no feature, no
   refactor, no dependency update beyond the floors the advisory needs. Its `CI` runs
   `release/3.x`'s own `test.yml`.
3. In that pull request or one after it, run `uv version --no-sync 3.Y.Z` with the next
   patch version, and merge it.
4. Publish the release on that merge commit, and do not mark it Latest. With the GitHub CLI:

   ```sh
   gh release create v3.Y.Z --target <the merge commit on release/3.x> --latest=false \
     --title v3.Y.Z --notes-file <notes>
   ```

   On the web, choose the commit as the target and clear **Set as the latest release**.
   GitHub marks a new release Latest unless told not to, and Latest belongs to the newest
   release from `main`.

The release runs `release/3.x`'s copy of `python-sdk-publish.yml`, with the checks and jobs
described above. **Tagged commit is on its release branch** fails it when the tagged commit is
not on `release/3.x`, and when the release is marked Latest; for the latter, mark the newest
release from `main` Latest (`gh release edit <its tag> --latest`) and re-run the failed jobs.
`release/3.x`'s Deploy Docs builds and deploys nothing for a `v3.*` tag, so the API reference
site stays on 4.x.

`release/3.x` gets no Dependabot security updates: GitHub opens those against the default
branch only. Every Monday, `security.yml` on `main` starts `release/3.x`'s own copy of the
workflow, which audits that branch's dependency trees and scans its history, and posts the
result to Slack under the branch's name. If `release/3.x` does not exist, the job that starts
it fails, and `main`'s message says that `release/3.x` was not scanned. Two Dependabot entries
with `target-branch: release/3.x` keep that branch's dependency-group pins (dev and docs) and
its action pins current, in one pull request per ecosystem a week, minor and patch updates
only. They leave the runtime dependencies alone: raise a runtime floor on `release/3.x` by
hand, for an advisory only.

`.github/scripts/check_release_branch.py` says which branch releases which major version
(`MAIN_MAJOR` and `MAINTENANCE_BRANCHES`). Deploy Docs runs it with `--docs`, so it skips the
tags of each maintenance branch from the same list.

When the 12 months end, stop releasing 3.x, and keep `release/3.x` as the record of what 3.x
shipped. In one pull request into `main`:

- In `.github/workflows/security.yml`, delete the `release-3x` job, `release-3x` from the
  `needs` of the `notify` job, and the `RELEASE_3X_RESULT` line of its **Post the results to
  Slack** step. In `.github/scripts/security-slack.ts` and its tests, delete the
  `release/3.x scan` field (`release3x`).
- In `.github/dependabot.yml`, delete the two entries with `target-branch: "release/3.x"`
  and the comment above them.
- In `.github/scripts/check_release_branch.py`, delete the 3 from `MAINTENANCE_BRANCHES`,
  which leaves it empty. The branch check then fails a 3.x tag, and Deploy Docs fails a run
  on one rather than skipping it. The Latest check and the `--docs` skip stay, unused until
  another major gets a maintenance branch.
- In `.github/scripts`, delete the tests and parameters marked `release_3x`
  (`rg -n release_3x .github/scripts`), the rest of the "weekly scan of release/3.x"
  section of `test_check_release_branch.py`, the `release_3x` marker in `pytest.ini`, and
  `release-3x` from the `notify` `needs` and `RELEASE_3X_RESULT` from the post's `env`
  that `test_secret_scans.py` expects.
- Update what `SECURITY.md` (the 3.x row and the text above the table), `README.md`
  ("3.x support") and this file say about 3.x releases, and the comments and docstrings
  that `rg -n 'release/3\.x|release-3x|release_3x' .github` still finds.

The CI script tests (see [The CI scripts' tests](#the-ci-scripts-tests)) and
`uv run prek run --all-files` then pass.
