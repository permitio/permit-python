#!/usr/bin/env bash
#
# Write the SDK's line coverage to the job summary. test.yml's Coverage report job runs it
# on the coverage data the `pytest` and e2e-unpinned-pdp jobs upload: it combines the data
# files, appends the total and the per-file table (fully covered files left out) to the
# summary, and prints the table to the step log too. The report blocks nothing, so no data,
# data coverage cannot combine, or a total it cannot read is written to the summary as such,
# and the script still exits 0.
#
# Usage: coverage_summary.sh DATA_DIR
# Run it from the repository root, where coverage reads [tool.coverage] in pyproject.toml and
# finds the files the data names, with coverage on PATH. In CI:
#   uv run --frozen --only-group coverage .github/scripts/coverage_summary.sh DATA_DIR
# Environment:
#   GITHUB_STEP_SUMMARY  the file the summary is appended to
#
# .github/scripts/test_coverage_summary.py runs it against real coverage data.
set -euo pipefail

data_dir="${1:?usage: coverage_summary.sh DATA_DIR}"
summary="${GITHUB_STEP_SUMMARY:?GITHUB_STEP_SUMMARY is required}"

shopt -s nullglob
files=("${data_dir}"/coverage_data.*)
summarized=0
# errexit stays on for the script's own errors, but each coverage call below is the
# condition of an if or elif, where bash does not apply it: a combine or report that fails
# falls through to a note in the summary instead of failing the step.
{
  echo "## Coverage report"
  echo
  if [[ ${#files[@]} -eq 0 ]]; then
    echo "_No coverage data was uploaded: no test job got as far as running pytest._"
  elif ! coverage combine "${files[@]}" >&2 ||
    ! total=$(coverage report --format=total) ||
    [[ ! ${total} =~ ^[0-9]+(\.[0-9]+)?$ ]]; then
    echo "_Coverage data was found but could not be summarized; the step log says why._"
  else
    summarized=1
    echo "**Total line coverage: ${total}%**"
    echo
    echo "<details><summary>Per-file coverage (fully covered files hidden)</summary>"
    echo
    if ! coverage report --format=markdown --skip-covered; then
      echo "_The per-file table could not be written._"
    fi
    echo
    echo "</details>"
  fi
} >>"${summary}"

if [[ ${summarized} -eq 1 ]] && ! coverage report --skip-covered; then
  echo "The per-file table could not be printed to the log." >&2
fi
