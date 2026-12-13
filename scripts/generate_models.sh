#!/usr/bin/env bash
#
# Regenerate permit/api/models.py from the Permit OpenAPI spec.
#
# Usage: bash scripts/generate_models.sh
#
# --use-default-kwarg writes Field(default=None, ...): type checkers only treat a
# keyword default as optional, so a positional one makes every optional field
# required to them. --output-datetime-class datetime keeps date-time fields
# datetime.datetime, which takes a timestamp with or without an offset, as the
# models have always taken them; the generator's default for pydantic 2,
# AwareDatetime, rejects one without. --base-class makes every model a
# permit.api.model_base.PermitBaseModel, whose validation errors leave out the
# input.
# The generator is pinned to 0.33.0, the release that produced the current file.
# --exclude-newer freezes its dependencies and formatters at that date, so an
# unchanged spec regenerates the same models; those dependencies do not install
# on Python 3.14, hence --python 3.11. It runs through uvx, so it needs uv.
#
# Schema drift check: .github/scripts/check_schema_drift.py runs this generator
# with these flags (a unit test keeps the two equal) and compares the result with
# permit/api/models.py by structure: classes, fields, types, required or optional,
# defaults, aliases, the extra of model_config and enum members. A difference that makes the SDK
# send what the API rejects, or reject what it returns, fails the check; a class or
# optional field the SDK lacks is only reported. That includes a class deleted from
# permit/api/models.py: the schema has classes no SDK method uses, and a class the
# SDK does not have cannot change what it sends or parses. Known differences are
# listed in .github/scripts/schema_drift_allowlist.json with a one-line reason each,
# and an entry that no longer matches fails the check until it is removed. The
# entries whose reason says "by hand" are hand fixes to re-apply after regenerating,
# and so are the block of old class names at the end of permit/api/models.py, when
# there is one, the _missing_ method of ErrorCode and the PermitBaseModel base of the
# two EmailConfiguration unions, which the check does not see (CONTRIBUTING.md,
# "Regenerating the API models").
# Run it after regenerating; it exits 0 (no new failing drift and no stale entry),
# 1 (new failing drift or a stale entry) or 2 (the comparison did not run):
#   python .github/scripts/check_schema_drift.py --models permit/api/models.py \
#     --allowlist .github/scripts/schema_drift_allowlist.json
# .github/workflows/schema-drift.yml runs it weekly, on manual dispatch and on pull
# requests that change permit/api/models.py, .github/scripts/check_schema_drift.py,
# .github/scripts/schema_drift_allowlist.json or the workflow itself.
set -euo pipefail

# --output is relative to the repository root, so run from there wherever the
# script is called from.
cd "$(dirname "${BASH_SOURCE[0]}")/.."

uvx --python 3.11 --exclude-newer 2025-09-18T00:00:00Z \
  --from 'datamodel-code-generator[http]==0.33.0' datamodel-codegen \
  --url https://api.permit.io/v2/openapi.json \
  --input-file-type openapi \
  --output permit/api/models.py \
  --output-model-type pydantic_v2.BaseModel \
  --output-datetime-class datetime \
  --base-class permit.api.model_base.PermitBaseModel \
  --allow-extra-fields \
  --enum-field-as-literal one \
  --use-one-literal-as-default \
  --use-subclass-enum \
  --use-default-kwarg
