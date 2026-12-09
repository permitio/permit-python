#!/usr/bin/env bash
# Scans the commits a pull request or a push adds for secrets, with gitleaks and the
# repository's .gitleaks.toml (and .gitleaksignore, which gitleaks reads by itself).
# Run it from the repository root, in a clone that has both ends of the range
# (actions/checkout with fetch-depth: 0).
#
# The range comes from the event, through the environment:
# - BASE_SHA and HEAD_SHA, on a pull request: BASE_SHA..HEAD_SHA.
# - BEFORE_SHA, on a push: BEFORE_SHA..GITHUB_SHA.
# - Otherwise, as when the release workflow runs test.yml: GITHUB_SHA alone.
#
# Exit codes: 0 no secret found; 1 a secret found, each printed as an error
# annotation with the secret left out; 2 the scan did not run: no .gitleaks.toml, a
# range git cannot read or that holds no commit, or gitleaks failing.
set -euo pipefail

CONFIG=.gitleaks.toml
NO_COMMIT=0000000000000000000000000000000000000000

did_not_run() {
  echo "::error title=Secret scan did not run::$1"
  exit 2
}

commit_id() {
  if [[ ! ${2} =~ ^[0-9a-f]{40}$ ]]; then
    did_not_run "$1 is '${2}', not a commit id."
  fi
}

if [[ ! -f ${CONFIG} ]]; then
  did_not_run "${CONFIG} is missing from the repository root. gitleaks reads its rules and allowlist from it."
fi

if [[ -n ${BASE_SHA:-} ]]; then
  commit_id BASE_SHA "${BASE_SHA}"
  commit_id HEAD_SHA "${HEAD_SHA:-}"
  range="${BASE_SHA}..${HEAD_SHA}"
elif [[ -n ${BEFORE_SHA:-} && ${BEFORE_SHA} != "${NO_COMMIT}" ]]; then
  commit_id BEFORE_SHA "${BEFORE_SHA}"
  commit_id GITHUB_SHA "${GITHUB_SHA:-}"
  range="${BEFORE_SHA}..${GITHUB_SHA}"
else
  commit_id GITHUB_SHA "${GITHUB_SHA:-}"
  range="${GITHUB_SHA}^!"
fi

# gitleaks scans nothing and passes when git cannot read the range, so count first.
git_error=$(mktemp)
if ! commits=$(git rev-list --count "${range}" 2>"${git_error}"); then
  did_not_run "git cannot read the range ${range}: $(tr '\n' ' ' <"${git_error}")"
fi
if ((commits == 0)); then
  did_not_run "The range ${range} holds no commit."
fi
echo "Scanning ${commits} commit(s): ${range}"

report=$(mktemp)
status=0
gitleaks git --config "${CONFIG}" --redact --no-banner --log-opts="${range}" \
  --exit-code 99 --report-format json --report-path "${report}" || status=$?
case ${status} in
0)
  echo "gitleaks found no secret."
  exit 0
  ;;
99) ;;
*) did_not_run "gitleaks exited ${status}. Its log above says why." ;;
esac

# The report is redacted; only where each finding is and why it matched is printed.
jq -r '
  def data: gsub("%"; "%25") | gsub("\r"; "%0D") | gsub("\n"; "%0A");
  def property: data | gsub(":"; "%3A") | gsub(","; "%2C");
  .[]
  | "::error file=\(.File | property),line=\(.StartLine),title=\("gitleaks " + .RuleID | property)::"
    + ("Commit \(.Commit[0:12]), fingerprint \(.Fingerprint): \(.Description)" | data)
' "${report}"
echo "gitleaks found $(jq length "${report}") secret(s). Revoke each one where it was issued:" \
  "it stays in the history. If a finding in this change is not a secret, allowlist its exact" \
  "value or its path in .gitleaks.toml, or end its line with a gitleaks:allow comment. Its" \
  ".gitleaksignore fingerprint names its commit, which a squash merge replaces, so" \
  ".gitleaksignore is only for findings in commits already on main."
exit 1
