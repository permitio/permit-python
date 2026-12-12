# Tests for the migration skills

These tests check `MIGRATION.md`, the skills in `../permit-python-3-migration/` and
`../permit-python-4-migration/`, and their scanners against each other and against the SDK.
They are not part of the SDK's test suite: CI runs them in their own job, `Migration Skill
Tests`.

- `test_migration_skill.py` covers the permit-python-3-migration skill and the second guide in
  `MIGRATION.md`, from 2.x to 3.0.0.
- `test_migration_skill_4.py` covers the permit-python-4-migration skill and the first guide,
  from 3.x to 4.0.0. It also runs that guide's diffs against the SDK.

Run them from the repository root (`CONTRIBUTING.md` covers the setup):

```bash
uv run python -m pytest -c skills/tests/pytest.ini skills/tests
```

They also run both scanners on Python 3.8, 3.9 and 3.10, the oldest Pythons projects run them
on, with `uv run --no-project --python`, and check that each reports there what it reports on
the Python the tests run on. uv downloads each of those Pythons the first time. If uv doesn't
have one of them and can't download it (offline, or with `UV_PYTHON_DOWNLOADS=never`), its
tests fail; `-k "not oldest_pythons"` leaves out the tests on all three.

## Do not use the sample apps

`fixtures/v2_app` is a sample project written against permit 2.x. It pins **old versions
with known vulnerabilities on purpose**:

- permit 2.8.3;
- aiohttp 3.12.14 (CVE-2026-69244 and other advisories);
- pydantic 1 from 1.10.0 (CVE-2024-3772 before 1.10.13);
- Python 3.8/3.9;
- older typing-extensions and loguru.

`fixtures/v3_app` is the same app after the migration to 3.0.0. `fixtures/v32_app` is a
sample project written against permit 3.2.0 that uses what 4.0.0 removes, on Python 3.10 and
pydantic below 2.10. `fixtures/v4_app` is that app after the migration to 4.0.0.

These versions must not be used anymore:

- Don't install or run the sample apps, and don't copy their pins or code into a project.
- They exist as input for the scanners, which read them and never import them. The tests copy
  them to a temporary directory and scan the copy. `test_migration_skill_4.py` also imports
  the copies of `v4_app` and `v32_app` with the SDK under test, to show that the migrated app
  runs on 4.0.0 and the old one does not. Their pins are never installed.

The dependency files are stored as `*.fixture` (`pyproject.toml.fixture`,
`requirements.txt.fixture`, `uv.lock.fixture`), so dependency scanners don't read the sample
apps' pins as this repository's dependencies:

- GitHub's dependency graph, Dependency Review, Dependabot and Snyk find manifests by file
  name, so they skip these files.
- The Trivy step of the dependency audit (`.github/actions/dependency-audit/action.yml`) and
  of `python-sdk-publish.yml` also skips `skills/tests/fixtures`.
- `test_no_fixture_file_has_a_name_github_reads_as_a_dependency_manifest` fails if a
  fixture is stored under a manifest name again.
