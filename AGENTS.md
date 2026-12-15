# permit-python

The Permit.io Python SDK (`permit` on PyPI): an async client, `permit.Permit`, and a blocking
one, `permit.sync.Permit`. Python 3.11 and later, pydantic 1 and 2, built with uv. Source in
`permit/`, tests in `tests/`, the migration skill and its tests in `skills/`.

[CONTRIBUTING.md](CONTRIBUTING.md) has the setup, every test suite, what CI runs, and how to
change dependencies, regenerate code and release. This file is the short version.

## Commands

```sh
uv sync                                    # .venv exactly as uv.lock pins it
uv run prek install                        # the hooks, on every commit
uv run prek run --all-files                # every hook, as CI runs them
uv run pytest -m "not e2e"                 # offline tests: no API key, PDP or network
uv run --group pydantic-v1 pytest -m "not e2e"   # the same under pydantic 1
uv run mypy && uv run ty check             # type checks (the hooks run both)
uv run --group pydantic-v1 mypy && uv run --group pydantic-v1 ty check
uv run python -m pytest -c skills/tests/pytest.ini skills/tests   # migration skill
uv run --locked --group docs python .github/scripts/check_docs_build.py   # API reference site
uv build                                   # sdist and wheel into dist/
```

The CI scripts' tests have their own command and tool needs: CONTRIBUTING.md, "The CI scripts'
tests". The `e2e` tests need a Permit environment and a PDP: "End-to-end tests".

## Rules

- **Public repository.** Code, comments, commits, pull requests and docs name no internal
  host, private repository, customer or person's email. Linear ticket IDs (PER-12345) are
  fine.
- **No secrets, not even in tests.** Fixtures use fake keys that cannot be real. The gitleaks
  hook (`.gitleaks.toml`) catches a real-format `permit_key_` before it is committed. A fake
  key either breaks that format, with an underscore within the first 20 characters after
  `permit_key_`, or is allowlisted in `.gitleaks.toml` by its exact value.
- **Zero warnings.** ruff runs `select = ["ALL"]`, mypy is strict, ty fails on warnings, and
  pytest turns every warning into an error. Silence a finding only on its line, with the
  reason.
- 100-character lines, absolute imports only, Google-style docstrings.
- **Logging** goes through `permit.utils.sdk_logger`, which redacts the API key; ruff bans
  `logging` and `loguru.logger` elsewhere.
- **Dependencies** change through `pyproject.toml` and `uv lock`, committed together. Every
  runtime floor but pydantic's follows the release `uv.lock` pins, and the tests fail until
  it does (CONTRIBUTING.md, "Dependencies").
- **Generated files.** After changing an async API class, run
  `uv run python scripts/generate_sync_stubs.py`. `permit/api/models.py` is generated, then
  hand-edited: CONTRIBUTING.md, "Regenerating the API models".
- **API coverage.** A new method gets its wire test in its API's offline module in the same
  change (CONTRIBUTING.md, "API coverage report").
- **CI.** A new job in `.github/workflows/test.yml` goes into the `needs` of the `CI` job, with
  `EXPECTED_JOBS` raised to match (or to `ADVISORY_JOBS` for an advisory job); a new secret
  goes into CONTRIBUTING.md's list and `ORGANIZATION_SECRETS` (CONTRIBUTING.md, "CI").
- Docs describe what the code does now, in plain, factual words.
