## What this changes

<!-- What the code does now, and why. Link the issue or the Linear ticket (PER-12345). -->

## Checklist

<!-- Tick what applies; delete the lines that don't. CONTRIBUTING.md has the details. -->

- [ ] `uv run prek run --all-files` and `uv run pytest -m "not e2e"` pass.
- [ ] A changed pydantic import also passes under pydantic 1:
      `uv run --group pydantic-v1 pytest -m "not e2e"`, `uv run --group pydantic-v1 mypy` and
      `uv run --group pydantic-v1 ty check`.
- [ ] A dependency change commits `uv.lock` with `pyproject.toml`; a runtime dependency's floor
      (but pydantic's) is raised to the release `uv.lock` pins, and section C3 of
      `MIGRATION.md` and of the migration skill, and the skill's `scripts/scan.py`, name it
      ("Dependencies").
- [ ] A changed async API class comes with a regenerated `permit/_sync_types.pyi`
      ("Regenerating the sync stubs").
- [ ] A new method has its wire test in its API's offline module; if its operation was in the
      API coverage allowlist, that entry is removed ("API coverage report").
- [ ] A new job in `test.yml` is in the `needs` of `CI`, with `EXPECTED_JOBS` to match, or in
      `ADVISORY_JOBS`; a new secret is in CONTRIBUTING.md's list and `REPOSITORY_SECRETS`
      ("CI").
- [ ] User-visible changes are in the docstrings, the README or `MIGRATION.md`.
- [ ] Nothing here names an internal host, a private repository, a customer or a secret: this
      repository is public.
