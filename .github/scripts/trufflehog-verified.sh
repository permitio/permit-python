#!/usr/bin/env bash
# Scans the git history of the repository in the working directory with TruffleHog
# and keeps only verified secrets: candidates TruffleHog confirmed still work by
# authenticating with them at their provider. Each candidate it finds is sent to
# its provider, which may log a failed sign-in.
#
# Prints each verified secret as an error annotation with its file, line, commit and
# detector, and TruffleHog's redacted form of it when the detector has one. It never
# prints the secret: TruffleHog's Raw, RawV2 and SecretParts fields are not read.
#
# Exit codes: 0 no verified secret; 1 a verified secret; 2 the scan did not complete.
set -euo pipefail

did_not_complete() {
  echo "::error title=TruffleHog scan did not complete::$1"
  exit 2
}

results=$(mktemp)
log=$(mktemp)
status=0
trufflehog git "file://${PWD}" --results=verified --json --no-update \
  --fail --fail-on-scan-errors >"${results}" 2>"${log}" || status=$?

# The log is JSON lines. Its errors say why a scan did not complete.
jq -rR 'fromjson? | select(.level == "error") | "TruffleHog: \(.msg): \(.error // "")"' "${log}"
finished=$(jq -rR 'fromjson? | select(.msg == "finished scanning") | "\(.chunks) chunks, \(.bytes) bytes"' "${log}")

case ${status} in
0)
  if [[ -z ${finished} ]]; then
    did_not_complete "TruffleHog exited 0 without logging that it finished scanning."
  fi
  echo "TruffleHog found no verified secret in ${finished}."
  exit 0
  ;;
183) ;;
*) did_not_complete "TruffleHog exited ${status}." ;;
esac

jq -r '
  def data: gsub("%"; "%25") | gsub("\r"; "%0D") | gsub("\n"; "%0A");
  def property: data | gsub(":"; "%3A") | gsub(","; "%2C");
  (.SourceMetadata.Data.Git // {}) as $git
  | (.Redacted // "") as $redacted
  | "::error file=\($git.file // "" | property),line=\($git.line // 0),title=\("TruffleHog verified " + .DetectorName | property)::"
    + ("Commit \(($git.commit // "")[0:12]): a working \(.DetectorName) credential"
      + (if $redacted == "" then "" else " (\($redacted))" end)
      + ". Revoke it at its provider." | data)
' "${results}"
echo "TruffleHog found $(jq -s length "${results}") verified secret(s). Each still works:" \
  "revoke it where it was issued. Removing it from the code does not, as it stays in the history."
exit 1
