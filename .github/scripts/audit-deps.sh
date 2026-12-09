#!/usr/bin/env bash
#
# Scan this package's dependencies for known vulnerabilities.
#
# Usage: audit-deps.sh <output-dir>
#
# Needs uv, trivy and jq on PATH. .github/scripts/test_audit_deps.py runs it
# against a real Trivy.
#
# Writes ten dependency trees to <output-dir>, each as a directory holding a
# file literally named requirements.txt, plus one Trivy report per tree:
#
#   runtime-ceiling/  + trivy-runtime-ceiling.json
#       pyproject.toml [project].dependencies alone, current resolution. What
#       a fresh `pip install permit` gets today.
#   runtime-floor/    + trivy-runtime-floor.json
#   runtime-floor-pydantic-v2/  + trivy-runtime-floor-pydantic-v2.json
#       pyproject.toml [project].dependencies alone, lowest-direct: each direct
#       dependency at the floor the PUBLISHED specs permit, the rest resolved as
#       usual. The dependencies accept either pydantic major, and lowest-direct
#       picks the lowest release they allow, which is a pydantic 1 release, so
#       runtime-floor alone never scans a pydantic 2 floor.
#       runtime-floor-pydantic-v2 holds pydantic to 2 and scans the lowest
#       pydantic 2 (and the pydantic-core it pins) the specs permit.
#   runtime-lowest/   + trivy-runtime-lowest.json
#   runtime-lowest-pydantic-v2/  + trivy-runtime-lowest-pydantic-v2.json
#       The same, resolved with lowest: every package, transitive ones
#       included, at the lowest release the specs permit. A transitive
#       dependency's minimum is set by whatever requires it, not by permit, so
#       a consumer who already has an old release keeps it on `pip install
#       permit`, as with the dnspython releases before 2.9.2 that
#       email-validator allows (PER-20598).
#   The four trees above are the lowest versions the published specs permit --
#   real consumer exposure. They matter most for a library with open `>=`
#   ranges, and Dependabot never fixes them: its uv updates move uv.lock but
#   never raise a floor. format_audit.py's FLOOR_TREES names them, with the two
#   below, so the gate says which floor to raise for an advisory found in them.
#   dev-ceiling/      + trivy-dev-ceiling.json
#       [project].dependencies + the `dev` dependency group, current
#       resolution. Test tooling only; never ships to a user.
#   runtime-ceiling-newest-python/  + trivy-runtime-ceiling-newest-python.json
#       pyproject.toml [project].dependencies alone, current resolution, on the
#       newest supported Python. The trees above resolve on the oldest, and a
#       dependency resolves to another release on a newer Python when its newer
#       releases need that Python or its requirement has a version marker.
#   runtime-lowest-newest-python/  + trivy-runtime-lowest-newest-python.json
#   runtime-lowest-pydantic-v2-newest-python/
#                     + trivy-runtime-lowest-pydantic-v2-newest-python.json
#       runtime-lowest and runtime-lowest-pydantic-v2 on the newest supported
#       Python, where pydantic's floors are higher (1.10.25, and 2.13 with a
#       newer pydantic-core and typing-inspection), so no 3.11 tree holds them.
#   docs-locked/      + trivy-docs-locked.json
#       [project].dependencies + the `docs` dependency group at the versions
#       uv.lock pins, on the Python the API reference site is built on: what
#       test.yml's docs job and docs-deploy.yml install and run to build the
#       published site. The site's build tools only; never ships to a user. Like
#       dev-ceiling, it blocks the pull request and weekly audits but not the
#       release gate.
#
# The other trees are compiled from pyproject.toml, NOT exported from uv.lock:
# the lock pins one resolution for this repo's own CI, while the audit has to
# see what a consumer can resolve from the published ranges -- today's ceiling
# and the floors. The docs tree is the exception, because no consumer resolves
# it: a fresh resolution of it is nobody's install, and would hide an advisory
# in a version the lock still holds.
#
# Plus pip-audit-<tree>.json (advisory only) for each of the ten trees.
#
# format_audit.py knows which Python each tree is resolved on (TREE_PYTHONS), since an
# entry in audit_exceptions.json applies to one Python only. Keep the two in step;
# .github/scripts/test_format_audit.py checks that they are.
#
# WHY RUNTIME IS COMPILED ALONE. Compiling the runtime and dev deps together
# lets a dev tool drag a runtime dependency's floor upward and hide the real
# exposure: when a dev tool needs a newer release of a runtime dependency than
# the floor in pyproject.toml, the combined floor resolves that newer release,
# but a consumer installing only `permit` can still land on the older one.
# Scanning the combined floor would silently under-report exactly the versions
# users can actually get.
#
# WHY COMPILE AT ALL. Trivy's pip analyzer only understands `==`. Pointed at
# a list of open ranges it reports zero findings and exits 0 -- a
# silently green gate. It also keys on the FILENAME, which is why each tree is
# written to its own directory as `requirements.txt` rather than scanned as a
# loose file (a loose file reports "Not scanned" and, again, exits 0).
set -euo pipefail

OUT="${1:?usage: audit-deps.sh <output-dir>}"
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"

# The declared minimum. Resolving at the floor of supported Python is the
# worst case a consumer can legitimately be in.
#
# The lowest trees resolve on the oldest and the newest supported Python, the
# lowest-direct ones on the oldest only. On 3.13 the pydantic 2 floor is 2.8.0,
# between the 3.11 and 3.14 floors, so it is never resolved here. An advisory that
# affects everything below its fixed version, which is almost every advisory,
# affects the lower 3.11 floor whenever it affects a higher one, so it still fails
# this gate. What is missed is an advisory confined to a range in the middle, as
# CONTRIBUTING.md ("Dependencies") says.
OLDEST_PYTHON="3.11"
# The newest Python in pyproject.toml's classifiers.
NEWEST_PYTHON="3.14"
# The Python test.yml's docs job and docs-deploy.yml build the site on.
DOCS_PYTHON="3.14"
TREES=(
  runtime-ceiling
  runtime-floor
  runtime-floor-pydantic-v2
  runtime-lowest
  runtime-lowest-pydantic-v2
  dev-ceiling
  runtime-ceiling-newest-python
  runtime-lowest-newest-python
  runtime-lowest-pydantic-v2-newest-python
  docs-locked
)

# A resolved tree with almost nothing in it means the compile silently produced
# garbage. The real runtime tree is ~20 packages; 5 is a floor low enough never
# to false-positive and high enough to catch an empty or truncated compile.
MIN_PACKAGES=5

# The packages a compiled tree pins: one `name==version` line each.
count_pins() {
  grep -c '^[^#[:space:]].*==' "$1" || true
}

compile_tree() {
  local name="$1" python="$2" resolution="$3"
  shift 3
  mkdir -p "${OUT}/${name}"
  # --no-sources: the published build ignores [tool.uv.sources] (uv build
  # --no-sources), so the audit must too. --exclude-newer false: the publish-age
  # cooldown in pyproject.toml applies to this repo's `uv lock` only; consumers
  # resolve against the index as it is today.
  local args=(
    --no-sources
    --exclude-newer false
    --python-version "${python}"
    --quiet
    -o "${OUT}/${name}/requirements.txt"
  )
  if [ -n "${resolution}" ]; then
    args+=(--resolution "${resolution}")
  fi
  uv pip compile "$@" "${args[@]}"

  # Hard post-condition. Without this, an empty tree flows straight into Trivy,
  # which writes {"Results": null}, exits 0, and reads as a clean scan.
  local count
  count=$(count_pins "${OUT}/${name}/requirements.txt")
  if [ "${count:-0}" -lt "${MIN_PACKAGES}" ]; then
    echo "::error title=Dependency resolution failed::Tree '${name}' resolved only ${count:-0} packages (expected at least ${MIN_PACKAGES}). Refusing to scan an empty tree and report it as clean."
    exit 1
  fi
  echo "${name} (Python ${python}): ${count} packages"
}

echo "::group::Resolving dependency trees"
# lowest-direct pins the declared bounds to their floor and lets transitives
# resolve normally; lowest drags transitives back to the oldest releases the
# ranges allow too, which is what a consumer can already have installed.
# Passing pyproject.toml compiles [project].dependencies only; dependency
# groups are added solely by an explicit --group.
PYDANTIC_V2="${OUT}/pydantic-v2-constraint.txt"
mkdir -p "${OUT}"
echo "pydantic>=2" >"${PYDANTIC_V2}"
compile_tree runtime-ceiling "${OLDEST_PYTHON}" "" "${REPO_ROOT}/pyproject.toml"
compile_tree runtime-floor "${OLDEST_PYTHON}" "lowest-direct" "${REPO_ROOT}/pyproject.toml"
compile_tree runtime-floor-pydantic-v2 "${OLDEST_PYTHON}" "lowest-direct" \
  "${REPO_ROOT}/pyproject.toml" --constraints "${PYDANTIC_V2}"
compile_tree runtime-lowest "${OLDEST_PYTHON}" "lowest" "${REPO_ROOT}/pyproject.toml"
compile_tree runtime-lowest-pydantic-v2 "${OLDEST_PYTHON}" "lowest" \
  "${REPO_ROOT}/pyproject.toml" --constraints "${PYDANTIC_V2}"
compile_tree dev-ceiling "${OLDEST_PYTHON}" "" "${REPO_ROOT}/pyproject.toml" \
  --group "${REPO_ROOT}/pyproject.toml:dev"
compile_tree runtime-ceiling-newest-python "${NEWEST_PYTHON}" "" "${REPO_ROOT}/pyproject.toml"
compile_tree runtime-lowest-newest-python "${NEWEST_PYTHON}" "lowest" \
  "${REPO_ROOT}/pyproject.toml"
compile_tree runtime-lowest-pydantic-v2-newest-python "${NEWEST_PYTHON}" "lowest" \
  "${REPO_ROOT}/pyproject.toml" --constraints "${PYDANTIC_V2}"
# uv export writes the docs group's tree from uv.lock for every Python and
# platform, with markers; compiling that list of pins with --no-deps keeps the
# pins whose markers match DOCS_PYTHON, at the versions the lock holds.
# --locked refuses a uv.lock that is out of date with pyproject.toml, which
# `uv sync --locked` in the docs job refuses too.
DOCS_LOCK="${OUT}/docs-lock-export.txt"
if ! uv export --project "${REPO_ROOT}" --locked --no-default-groups --group docs \
  --no-emit-project --no-hashes --quiet -o "${DOCS_LOCK}"; then
  message="uv export --locked could not read the docs group's versions from uv.lock."
  message+=" Run uv lock and commit uv.lock."
  echo "::error title=Dependency resolution failed::${message}"
  exit 1
fi
compile_tree docs-locked "${DOCS_PYTHON}" "" "${DOCS_LOCK}" --no-deps

# The package-count check above cannot tell a group's tree from a runtime one,
# so a --group that silently matched nothing would scan the runtime tree twice
# and report the group's tooling as clean.
require_group() {
  local tree="$1" group="$2" package="$3" message
  if ! grep -q "^${package}==" "${OUT}/${tree}/requirements.txt"; then
    message="Tree '${tree}' does not contain ${package}, so the '${group}' dependency group"
    message+=" was not resolved. Refusing to scan a runtime-only tree and report the ${group}"
    message+=" tooling as clean."
    echo "::error title=Dependency resolution failed::${message}"
    exit 1
  fi
}
require_group dev-ceiling dev pytest
require_group docs-locked docs zensical
echo "::endgroup::"

# Trivy takes its settings from three places besides its command line: a
# trivy.yaml and a .trivyignore in the directory it runs in, which in CI is the
# checkout, and a TRIVY_<FLAG> environment variable for each flag. Each of them
# can drop an advisory from the JSON before format_audit.py reads it -- a
# severity list without HIGH, an ignored status, a skipped file, an ignore
# policy, an ignore file naming the advisory -- and it then vanishes from the
# gate, the PR comment and the Slack message with no trace that anything was
# suppressed. A pull request could lower the gate that way without changing a
# workflow. So the scan reads none of them: --config /dev/null and --ignorefile
# /dev/null stand in for the two files, every TRIVY_* variable is removed here,
# and the settings below are given on the command line, which overrides both.
# Unfixable advisories already fail open (see Finding.blocking), so there is no
# need for a mute button.
trivy_variables=()
for name in $(compgen -e); do
  case "${name}" in
  TRIVY_*) trivy_variables+=("${name}") ;;
  esac
done
if [ "${#trivy_variables[@]}" -gt 0 ]; then
  echo "::warning title=Trivy settings ignored::The environment cannot change the dependency audit's Trivy scan, so it ignored ${trivy_variables[*]}."
  unset "${trivy_variables[@]}"
fi

# --exit-code 0: the report must be produced and rendered whatever the outcome,
# and the pass/fail decision is made once, later, by format_audit.py --gate. One
# decision point means the PR comment and the check can never disagree.
#
# --list-all-pkgs puts every package Trivy read in the report, findings or not.
# A pin Trivy skipped is never checked for advisories, and a report without it
# reads as clean, so a tree counts as scanned only when Trivy listed as many
# packages as it pins. That also holds Trivy to the MIN_PACKAGES floor the trees
# were compiled to.
for tree in "${TREES[@]}"; do
  echo "::group::Trivy scan (${tree})"
  report="${OUT}/trivy-${tree}.json"
  trivy fs \
    --config /dev/null \
    --ignorefile /dev/null \
    --scanners vuln \
    --pkg-types library \
    --severity UNKNOWN,LOW,MEDIUM,HIGH,CRITICAL \
    --exit-code 0 \
    --list-all-pkgs \
    --format json \
    --output "${report}" \
    --quiet \
    "${OUT}/${tree}"
  pinned=$(count_pins "${OUT}/${tree}/requirements.txt")
  listed=$(jq '[.Results[]?.Packages[]?] | length' "${report}")
  if [ "${listed}" -ne "${pinned}" ]; then
    echo "::error title=Trivy scan incomplete::Trivy listed ${listed} packages in tree '${tree}', which pins ${pinned}. Refusing to report the tree as scanned."
    exit 1
  fi
  echo "${tree}: Trivy read ${listed} packages"
  echo "::endgroup::"
done

# pip-audit is advisory-only. It reports no severity at all, so it can never
# gate; it is here because it reads PYSEC, which sometimes carries a
# Python-specific advisory before it reaches the GHSA feed Trivy uses.
# A pip-audit failure must never fail the job.
#
# Each tree is already a fully pinned `uv pip compile` output, so pip-audit
# reads the pins as written (--no-deps --disable-pip) instead of resolving them
# again in a throwaway venv. That venv is where it used to fail: ensurepip
# exits non-zero on the uv-managed Python, so pip-audit never produced a report.
#
# The exit code cannot tell a failure from a finding: pip-audit exits 1 for
# both. A finished run always writes its report and a failed one writes
# nothing, so each report is deleted before its run and a missing one is the
# failure signal. format_audit.py names every tree without a report in the PR
# comment, the job summary and the Slack message.
#
# PIP_AUDIT_LOGLEVEL=ERROR drops the warning pip-audit logs for --no-deps,
# which recommends hashing the requirements. With --disable-pip, pip-audit only
# checks that hashes are present and never verifies them, so hashing would add
# nothing. Errors, and the summary line, still print.
PIP_AUDIT_VERSION="2.10.1"
for tree in "${TREES[@]}"; do
  report="${OUT}/pip-audit-${tree}.json"
  echo "::group::pip-audit (${tree}, advisory)"
  rm -f "${report}"
  status=0
  PIP_AUDIT_LOGLEVEL=ERROR uv tool run --from "pip-audit==${PIP_AUDIT_VERSION}" pip-audit \
    --requirement "${OUT}/${tree}/requirements.txt" \
    --no-deps \
    --disable-pip \
    --format json \
    --output "${report}" \
    --progress-spinner off || status=$?
  if [ ! -s "${report}" ]; then
    echo "::warning title=pip-audit did not run::pip-audit exited ${status} without a report for ${tree}, so only Trivy checked that tree. The audit report names it too."
  fi
  echo "::endgroup::"
done
