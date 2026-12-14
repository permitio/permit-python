// Shows how every Slack message looks: `node .github/scripts/slack-previews.ts` runs each
// Slack script over each of its cases, the way a workflow step runs it, and writes what
// it posts to testdata/slack-previews/<message>--<case>.json as
// {message, case, channel, when, payload}. `payload` is null when the script posts
// nothing. It deletes the files of cases that no longer exist, and prints a Slack Block
// Kit Builder link for each message, to see it rendered.
//
// slack-format.test.ts checks that each file is what this script writes today, so a
// change to a message shows as a diff of these files. A new Slack script needs one entry
// in MESSAGES: its main(), the channel it posts to, and its cases.

import { mkdtemp, readdir, rm, unlink, writeFile } from "node:fs/promises";
import { readFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

import { main as coverageMain } from "./api-coverage-slack.ts";
import { main as releaseMain } from "./release-slack.ts";
import { main as driftMain } from "./schema-drift-slack.ts";
import { type AuditSummary, main as securityMain, type Severity } from "./security-slack.ts";
import { type Io, type SlackPayload, validatePayload } from "./slack.ts";
import { posted, recordingIo, RUNNER_ENV, WEBHOOK } from "./slack-testing.ts";

const TESTDATA = join(import.meta.dirname, "testdata");
export const PREVIEWS_DIR = join(TESTDATA, "slack-previews");
const BLOCK_KIT_BUILDER = "https://app.slack.com/block-kit-builder#";

/** The channels the webhooks post to: R&D (SLACK_WEBHOOK_URL) and security. */
export type Channel = "rnd" | "security";

type CaseEnv = Readonly<Record<string, string | undefined>>;

export interface PreviewCase {
  readonly case: string;
  /** One plain sentence: when the script posts this. */
  readonly when: string;
  /** The step's environment on top of the message's; undefined leaves a variable unset. */
  readonly env?: CaseEnv;
  /** Files the script reads: the variable that names each one, and what it holds. */
  readonly files?: Readonly<Record<string, string>>;
  /** What Slack answers the post; it takes it when this is not set. */
  readonly slackAnswer?: SlackAnswer;
}

export interface SlackAnswer {
  readonly status: number;
  readonly body: string;
}

export interface PreviewMessage {
  readonly message: string;
  readonly channel: Channel;
  /** The secret that holds the channel's webhook. */
  readonly secretName: string;
  readonly main: (io: Io) => Promise<number>;
  /** The environment every case starts from, on top of the runner's. */
  readonly env: CaseEnv;
  readonly cases: readonly PreviewCase[];
}

export interface Preview {
  readonly message: string;
  readonly case: string;
  readonly channel: Channel;
  readonly when: string;
  /** What the script posts; null when it posts nothing. */
  readonly payload: SlackPayload | null;
  /** For a case where Slack refuses the post: Slack's answer, and what the step logs. */
  readonly slackAnswer?: SlackAnswer;
  readonly log?: readonly string[];
}

// ---------------------------------------------------------------------------
// Inputs

// Text a message must show as written: it must not ping, link, format or break a line.
const SPECIAL =
  "<!channel> @here & *bold* _it_ ~s~ `code` |pipe| <https://evil.example|click> " +
  "‮rtl​\nnext line \u{1F680}";
const LONG_BRANCH = `feature/${"a-very-long-branch-name-".repeat(9)}${SPECIAL}`;

const ALERT_SUMMARY = join(TESTDATA, "security-slack", "alert", "audit-summary.json");
const NOTICE_SUMMARY = join(TESTDATA, "security-slack", "notice", "audit-summary.json");
const ABSENT = join(TESTDATA, "slack-previews-absent.json");

/**
 * A check's `report=` job output as check_schema_drift.py or api_coverage.py writes it:
 * one line of JSON, from the example in testdata/<dir>/<name>.json.
 */
function checkReport(dir: string, name: "pass" | "fail" | "did-not-run"): string {
  return JSON.stringify(JSON.parse(readFileSync(join(TESTDATA, dir, `${name}.json`), "utf8")));
}

/** An audit summary as `format_audit.py --json` writes it. */
function summaryJson(summary: AuditSummary): string {
  return JSON.stringify({
    findings: summary.findings,
    packages: summary.packages,
    errors: summary.errors,
    pip_audit_incomplete: summary.pipAuditIncomplete,
    accepted: summary.accepted,
    exception_problems: summary.exceptionProblems,
  });
}

const CLEAN: AuditSummary = {
  findings: [],
  packages: [],
  errors: [],
  pipAuditIncomplete: [],
  accepted: [],
  exceptionProblems: [],
};
const CLEAN_SUMMARY = summaryJson(CLEAN);

const SEVERITY_CYCLE: readonly Severity[] = ["CRITICAL", "HIGH", "HIGH", "MEDIUM", "LOW"];

/** 65 advisories in 65 packages, and long lists of everything else. */
function worstCaseSummary(): AuditSummary {
  const severities = Array.from(
    { length: 65 },
    (_, index) => SEVERITY_CYCLE[index % SEVERITY_CYCLE.length] ?? "LOW",
  );
  const isSevere = (severity: Severity) => severity === "CRITICAL" || severity === "HIGH";
  const name = (index: number) =>
    index % 10 === 0 ? `pkg-${index}-${SPECIAL}` : `a-long-package-name-of-many-parts-${index}`;
  const fixed = (index: number) => (index % 4 === 0 ? null : `${index}.0.1`);
  return {
    findings: severities.map((severity, index) => ({
      id: `CVE-2026-${70000 + index}`,
      package: name(index),
      installed: `${index}.0.0`,
      severity,
      fixed: fixed(index),
      blocking: fixed(index) !== null && isSevere(severity),
    })),
    packages: severities.map((severity, index) => {
      const version = fixed(index);
      return {
        package: name(index),
        installed: [`${index}.0.0`, `${index}.0.0rc1`, `${index}.0.0.post1.dev7`],
        advisories: 1,
        severe: isSevere(severity) ? 1 : 0,
        worst: severity,
        unfixed: version === null ? 1 : 0,
        fix:
          version === null
            ? { action: "none", version: null }
            : { action: index % 3 === 0 ? "add-requirement" : "raise-floor", version },
      };
    }),
    errors: Array.from(
      { length: 15 },
      (_, index) => `trivy:tree-${index}: /tmp/audit/${SPECIAL}.json is empty ${"x".repeat(250)}`,
    ),
    pipAuditIncomplete: Array.from({ length: 8 }, (_, index) => `tree-${index}-${SPECIAL}`),
    accepted: Array.from({ length: 12 }, (_, index) => ({
      id: `GHSA-${index}`,
      package: `accepted-${index}-${SPECIAL}`,
      installed: "1.0.0",
      python: "3.11",
      severity: "HIGH",
      ticket: `PER-${index}`,
      expires: "2999-12-31",
      reason: `${SPECIAL} ${"because ".repeat(40)}`,
    })),
    exceptionProblems: Array.from(
      { length: 12 },
      (_, index) => `The exception for GHSA-${index} (${SPECIAL}) expired. ${"y".repeat(300)}`,
    ),
  };
}

// ---------------------------------------------------------------------------
// The messages and their cases

const RELEASE_URL = "https://github.com/permitio/permit-python/releases/tag/";

export const MESSAGES: readonly PreviewMessage[] = [
  {
    message: "security-weekly",
    channel: "security",
    secretName: "SECURITY_SLACK_WEBHOOK_URL",
    main: securityMain,
    env: {
      GITHUB_EVENT_NAME: "schedule",
      SLACK_NOTICE: "weekly",
      AUDIT_RESULT: "success",
      AUDIT_DOWNLOAD: "success",
      AUDIT_SUMMARISE: "success",
      GITLEAKS_RESULT: "success",
      GITLEAKS_FINDINGS: "0",
      TRUFFLEHOG_RESULT: "success",
      TRUFFLEHOG_VERIFIED: "0",
      TRUFFLEHOG_LOCATIONS_POST: "skipped",
      RELEASE_3X_RESULT: "success",
      DEPENDABOT_OPEN: "1",
      DEPENDABOT_OLDEST_DAYS: "2",
    },
    cases: [
      {
        case: "alert",
        when:
          "The weekly scan finds a HIGH or CRITICAL advisory, here one with a fix and one " +
          "without.",
        env: {
          AUDIT_SUMMARY: ALERT_SUMMARY,
          AUDIT_RESULT: "failure",
          DEPENDABOT_OPEN: "3",
          DEPENDABOT_OLDEST_DAYS: "9",
        },
      },
      {
        case: "post-refused",
        when:
          "Slack refuses the weekly alert, here because the webhook was removed, so the step " +
          "fails and the run shows red.",
        env: { AUDIT_SUMMARY: ALERT_SUMMARY, AUDIT_RESULT: "failure" },
        slackAnswer: { status: 404, body: "no_service" },
      },
      {
        case: "notice",
        when:
          "The weekly scan finds only advisories below HIGH, advisories the exception list " +
          "accepts, or gitleaks findings to review.",
        env: { AUDIT_SUMMARY: NOTICE_SUMMARY, GITLEAKS_FINDINGS: "2" },
      },
      {
        case: "notice-gitleaks-only",
        when: "The weekly scan's only finding is a gitleaks finding to review.",
        env: {
          GITLEAKS_FINDINGS: "1",
          DEPENDABOT_OPEN: "0",
          DEPENDABOT_OLDEST_DAYS: undefined,
          RELEASE_3X_RESULT: undefined,
        },
        files: { AUDIT_SUMMARY: CLEAN_SUMMARY },
      },
      {
        case: "nothing-found",
        when: "Every scan of the weekly run ran and found nothing, so nothing is posted.",
        files: { AUDIT_SUMMARY: CLEAN_SUMMARY },
      },
      {
        case: "dependabot-not-counted",
        when:
          "Every scan found nothing, but the Dependabot queue could not be counted, so the " +
          "run is an alert with that part in red.",
        env: { DEPENDABOT_OPEN: "", DEPENDABOT_OLDEST_DAYS: "" },
        files: { AUDIT_SUMMARY: CLEAN_SUMMARY },
      },
      {
        case: "audit-job-failed",
        when: "The dependency audit job failed, and its report shows nothing that explains it.",
        env: { AUDIT_RESULT: "failure" },
        files: { AUDIT_SUMMARY: CLEAN_SUMMARY },
      },
      {
        case: "audit-report-missing",
        when: "The dependency audit job failed and left no reports to download.",
        env: {
          AUDIT_SUMMARY: ABSENT,
          AUDIT_RESULT: "failure",
          AUDIT_DOWNLOAD: "failure",
          AUDIT_SUMMARISE: "skipped",
        },
      },
      {
        case: "audit-download-failed",
        when: "The dependency audit job passed, but its reports could not be downloaded.",
        env: { AUDIT_SUMMARY: ABSENT, AUDIT_DOWNLOAD: "failure", AUDIT_SUMMARISE: "skipped" },
      },
      {
        case: "audit-summarise-failed",
        when: "The audit's reports were downloaded, but format_audit.py failed to summarise them.",
        env: { AUDIT_SUMMARY: ABSENT, AUDIT_SUMMARISE: "failure" },
      },
      {
        case: "audit-summary-unreadable",
        when: "The dependency audit's summary is not valid JSON.",
        files: { AUDIT_SUMMARY: "{not json" },
      },
      {
        case: "pip-audit-incomplete",
        when: "pip-audit did not fully check a dependency tree, so the audit is incomplete.",
        files: {
          AUDIT_SUMMARY: summaryJson({ ...CLEAN, pipAuditIncomplete: ["dev-ceiling"] }),
        },
      },
      {
        case: "exception-list-problem",
        when: "An entry of the exception list matched no finding, which fails the audit job.",
        env: { AUDIT_RESULT: "failure" },
        files: {
          AUDIT_SUMMARY: summaryJson({
            ...CLEAN,
            exceptionProblems: ["The exception for GHSA-xxxx-yyyy-zzzz matched no finding."],
          }),
        },
      },
      {
        case: "trufflehog-failed",
        when: "TruffleHog did not finish its scan of the history.",
        env: { TRUFFLEHOG_RESULT: "failure", TRUFFLEHOG_VERIFIED: "" },
        files: { AUDIT_SUMMARY: CLEAN_SUMMARY },
      },
      {
        case: "trufflehog-cancelled",
        when: "The TruffleHog job was cancelled before it counted, the run cancelled included.",
        env: {
          TRUFFLEHOG_RESULT: "cancelled",
          TRUFFLEHOG_VERIFIED: "",
          TRUFFLEHOG_LOCATIONS_POST: "",
        },
        files: { AUDIT_SUMMARY: CLEAN_SUMMARY },
      },
      {
        case: "verified-secrets",
        when: "TruffleHog verified secrets that still work, and posted where they are first.",
        env: {
          TRUFFLEHOG_RESULT: "failure",
          TRUFFLEHOG_VERIFIED: "2",
          TRUFFLEHOG_LOCATIONS_POST: "success",
        },
        files: { AUDIT_SUMMARY: CLEAN_SUMMARY },
      },
      {
        case: "verified-secrets-locations-not-posted",
        when: "TruffleHog verified a secret, but the post of where it is failed.",
        env: {
          TRUFFLEHOG_RESULT: "failure",
          TRUFFLEHOG_VERIFIED: "1",
          TRUFFLEHOG_LOCATIONS_POST: "failure",
        },
        files: { AUDIT_SUMMARY: CLEAN_SUMMARY },
      },
      {
        case: "gitleaks-failed",
        when: "gitleaks did not finish its scan of the history.",
        env: { GITLEAKS_RESULT: "failure", GITLEAKS_FINDINGS: "" },
        files: { AUDIT_SUMMARY: CLEAN_SUMMARY },
      },
      {
        case: "gitleaks-upload-failed",
        when: "gitleaks scanned the history, but its upload to code scanning failed.",
        env: { GITLEAKS_RESULT: "failure", GITLEAKS_FINDINGS: "3" },
        files: { AUDIT_SUMMARY: CLEAN_SUMMARY },
      },
      {
        case: "release-3x-failed",
        when: "The job that starts the release/3.x scan failed.",
        env: { RELEASE_3X_RESULT: "failure" },
        files: { AUDIT_SUMMARY: CLEAN_SUMMARY },
      },
      {
        case: "every-scan-failed",
        when:
          "No scan of the weekly run produced a result, so the alert says the run failed and " +
          "links it.",
        env: {
          AUDIT_SUMMARY: ABSENT,
          AUDIT_RESULT: "failure",
          AUDIT_DOWNLOAD: "failure",
          AUDIT_SUMMARISE: "skipped",
          GITLEAKS_RESULT: "failure",
          GITLEAKS_FINDINGS: "",
          TRUFFLEHOG_RESULT: "failure",
          TRUFFLEHOG_VERIFIED: "",
          RELEASE_3X_RESULT: "failure",
          DEPENDABOT_OPEN: "",
          DEPENDABOT_OLDEST_DAYS: "",
        },
      },
      {
        case: "run-cancelled",
        when:
          "The run was cancelled before any scan finished, so the alert says the run failed " +
          "and links it.",
        env: {
          AUDIT_SUMMARY: ABSENT,
          AUDIT_RESULT: "cancelled",
          AUDIT_DOWNLOAD: "failure",
          AUDIT_SUMMARISE: "skipped",
          GITLEAKS_RESULT: "cancelled",
          GITLEAKS_FINDINGS: "",
          TRUFFLEHOG_RESULT: "cancelled",
          TRUFFLEHOG_VERIFIED: "",
          TRUFFLEHOG_LOCATIONS_POST: "",
          RELEASE_3X_RESULT: "cancelled",
        },
      },
      {
        case: "worst-case",
        when:
          "A test of the limits, not a real run: 65 advisories and long lists of everything, " +
          "long names, special characters and a long branch name.",
        env: {
          GITHUB_REF_NAME: LONG_BRANCH,
          AUDIT_RESULT: "failure",
          GITLEAKS_RESULT: "failure",
          GITLEAKS_FINDINGS: "120",
          TRUFFLEHOG_RESULT: "failure",
          TRUFFLEHOG_VERIFIED: "3",
          TRUFFLEHOG_LOCATIONS_POST: "failure",
          RELEASE_3X_RESULT: "cancelled",
          DEPENDABOT_OPEN: "40",
          DEPENDABOT_OLDEST_DAYS: "120",
        },
        files: { AUDIT_SUMMARY: summaryJson(worstCaseSummary()) },
      },
    ],
  },
  {
    message: "security-verified-secrets",
    channel: "security",
    secretName: "SECURITY_SLACK_WEBHOOK_URL",
    main: securityMain,
    env: { GITHUB_EVENT_NAME: "schedule", SLACK_NOTICE: "verified-secrets" },
    cases: [
      {
        case: "found",
        when: "TruffleHog verified secrets; this post, before the weekly one, says where each is.",
        files: {
          LOCATIONS_FILE:
            "• Github: tests/conftest_x.py, line 7, commit fedcba987654\n" +
            "• Stripe: docs/example.md, line 2, commit 0123456789ab\n",
        },
      },
      {
        case: "post-refused",
        when:
          "Slack refuses the post of where the secrets are, here because the webhook's token " +
          "is not valid, so the step fails and the run shows red.",
        files: { LOCATIONS_FILE: "• Github: tests/conftest_x.py, line 7, commit fedcba987654\n" },
        slackAnswer: { status: 403, body: "invalid_token" },
      },
      {
        case: "none",
        when: "TruffleHog verified no secret, so nothing is posted.",
        env: { LOCATIONS_FILE: ABSENT },
      },
      {
        case: "worst-case",
        when:
          "A test of the limits, not a real run: 60 secrets in long paths with special " +
          "characters.",
        env: { GITHUB_REF_NAME: LONG_BRANCH },
        files: {
          LOCATIONS_FILE: Array.from(
            { length: 60 },
            (_, index) =>
              `• Detector${index}: ${"dir/".repeat(40)}${SPECIAL.replaceAll("\n", " ")}.py, ` +
              `line ${index}, commit fedcba987654\n`,
          ).join(""),
        },
      },
    ],
  },
  {
    message: "release",
    channel: "rnd",
    secretName: "SLACK_WEBHOOK_URL",
    main: releaseMain,
    env: {
      GITHUB_EVENT_NAME: "release",
      GITHUB_REF_NAME: "v4.1.0",
      BRANCH_CHECK_RESULT: "success",
      TESTS_RESULT: "success",
      BUILD_RESULT: "success",
      SCAN_RESULT: "success",
      PUBLISH_RESULT: "success",
      RELEASE_TAG: "v4.1.0",
      RELEASE_NAME: "permit 4.1.0",
      RELEASE_URL: `${RELEASE_URL}v4.1.0`,
      RELEASE_BRANCH: "main",
      RELEASE_PRERELEASE: "false",
      LATEST_TAG: "v4.1.0",
    },
    cases: [
      {
        case: "latest",
        when: "PyPI publishes a release from main that is the repository's Latest release.",
      },
      {
        case: "post-refused",
        when:
          "Slack refuses the release announcement, so the notify job fails; the release is " +
          "already on PyPI.",
        slackAnswer: { status: 400, body: "invalid_payload" },
      },
      {
        case: "pre-release",
        when: "PyPI publishes a pre-release from main.",
        env: {
          GITHUB_REF_NAME: "v4.2.0rc1",
          RELEASE_TAG: "v4.2.0rc1",
          RELEASE_NAME: "permit 4.2.0rc1",
          RELEASE_URL: `${RELEASE_URL}v4.2.0rc1`,
          RELEASE_PRERELEASE: "true",
        },
      },
      {
        case: "not-latest",
        when: "PyPI publishes a release from main that is not marked Latest.",
        env: { LATEST_TAG: "v4.2.0" },
      },
      {
        case: "latest-unknown",
        when:
          "PyPI publishes a release from main, and which release is Latest could not be read.",
        env: { LATEST_TAG: "" },
      },
      {
        case: "3x-security",
        when: "PyPI publishes a security release from the release/3.x maintenance branch.",
        env: {
          GITHUB_REF_NAME: "v3.0.4",
          RELEASE_TAG: "v3.0.4",
          RELEASE_NAME: "permit 3.0.4",
          RELEASE_URL: `${RELEASE_URL}v3.0.4`,
          RELEASE_BRANCH: "release/3.x",
        },
      },
      {
        case: "worst-case",
        when:
          "A test of the limits, not a real run: the longest tag, a long name with special " +
          "characters, and a long branch name.",
        env: {
          RELEASE_TAG: "v40.100.2000rc12.post3.dev45",
          RELEASE_NAME: `${SPECIAL} ${"a long release name ".repeat(20)}`,
          RELEASE_URL: `${RELEASE_URL}v40.100.2000rc12.post3.dev45`,
          RELEASE_BRANCH: `release/${"x".repeat(200)}`,
          RELEASE_PRERELEASE: "true",
          LATEST_TAG: "",
        },
      },
      {
        case: "publish-failed",
        when: "Every job before it passed, but the upload to PyPI failed.",
        env: { PUBLISH_RESULT: "failure" },
      },
      {
        case: "tests-failed",
        when: "The tests failed, so the build, the security gate and the upload did not run.",
        env: {
          TESTS_RESULT: "failure",
          BUILD_RESULT: "skipped",
          SCAN_RESULT: "skipped",
          PUBLISH_RESULT: "skipped",
        },
      },
      {
        case: "security-gate-failed",
        when: "The security gate found a blocking advisory, so the upload did not run.",
        env: { SCAN_RESULT: "failure", PUBLISH_RESULT: "skipped" },
      },
      {
        case: "branch-check-failed",
        when:
          "The tagged commit is not on its release branch, so the branch check wrote no " +
          "branch and nothing after it ran.",
        env: {
          BRANCH_CHECK_RESULT: "failure",
          BUILD_RESULT: "skipped",
          SCAN_RESULT: "skipped",
          PUBLISH_RESULT: "skipped",
          RELEASE_BRANCH: "",
          LATEST_TAG: "",
        },
      },
      {
        case: "run-cancelled",
        when: "The release run was cancelled while the tests ran.",
        env: {
          TESTS_RESULT: "cancelled",
          BUILD_RESULT: "skipped",
          SCAN_RESULT: "skipped",
          PUBLISH_RESULT: "skipped",
        },
      },
      {
        case: "failed-worst-case",
        when:
          "A test of the limits, not a real run: a release that failed, with a tag that is " +
          "not a release tag and a long name with special characters.",
        env: {
          RELEASE_TAG: `latest-${SPECIAL}`,
          RELEASE_NAME: `${SPECIAL} ${"a long release name ".repeat(20)}`,
          RELEASE_URL: `${RELEASE_URL}latest`,
          RELEASE_BRANCH: "",
          BUILD_RESULT: "failure",
          SCAN_RESULT: "skipped",
          PUBLISH_RESULT: "skipped",
        },
      },
    ],
  },
  {
    message: "schema-drift",
    channel: "rnd",
    secretName: "SLACK_WEBHOOK_URL",
    main: driftMain,
    env: {
      GITHUB_EVENT_NAME: "schedule",
      DRIFT_RESULT: "success",
      DRIFT_REPORT: checkReport("schema-drift-slack", "pass"),
    },
    cases: [
      {
        case: "nothing-found",
        when: "A scheduled run's comparison ran and passed, so nothing is posted.",
      },
      {
        case: "manual-pass",
        when: "A manual run's comparison ran and passed.",
        env: { GITHUB_EVENT_NAME: "workflow_dispatch" },
      },
      {
        case: "drift-found",
        when: "The comparison found new failing drift or a stale allowlist entry.",
        env: {
          DRIFT_RESULT: "failure",
          DRIFT_REPORT: checkReport("schema-drift-slack", "fail"),
        },
      },
      {
        case: "schema-download-failed",
        when: "The comparison did not run because the schema download answered HTTP 500.",
        env: {
          DRIFT_RESULT: "failure",
          DRIFT_REPORT: checkReport("schema-drift-slack", "did-not-run"),
        },
      },
      {
        case: "job-stopped-before-result",
        when: "The drift job failed in a step before the comparison wrote a result.",
        env: { DRIFT_RESULT: "failure", DRIFT_REPORT: "" },
      },
      {
        case: "job-cancelled",
        when: "The drift job was cancelled before the comparison wrote a result.",
        env: { DRIFT_RESULT: "cancelled", DRIFT_REPORT: "" },
      },
      {
        case: "failed-after-pass",
        when: "The comparison passed, but the drift job failed after it.",
        env: { DRIFT_RESULT: "failure" },
      },
      {
        case: "result-unreadable",
        when: "The comparison's result in the job output is not the JSON the check writes.",
        env: { DRIFT_RESULT: "failure", DRIFT_REPORT: "{not json" },
      },
      {
        case: "post-refused",
        when: "Slack refuses the drift alert, so the step fails and the run shows red.",
        env: {
          DRIFT_RESULT: "failure",
          DRIFT_REPORT: checkReport("schema-drift-slack", "fail"),
        },
        slackAnswer: { status: 404, body: "channel_not_found" },
      },
      {
        case: "worst-case",
        when:
          "A test of the limits, not a real run: a long reason over many lines with special " +
          "characters, and a long branch name.",
        env: {
          GITHUB_REF_NAME: LONG_BRANCH,
          DRIFT_RESULT: "failure",
          DRIFT_REPORT: JSON.stringify({
            result: "did-not-run",
            exit_code: 2,
            reason: `${SPECIAL} ${"x".repeat(500)}\n${"second line ".repeat(50)}`,
          }),
        },
      },
    ],
  },
  {
    message: "api-coverage",
    channel: "rnd",
    secretName: "SLACK_WEBHOOK_URL",
    main: coverageMain,
    env: {
      GITHUB_EVENT_NAME: "schedule",
      COVERAGE_RESULT: "success",
      COVERAGE_REPORT: checkReport("api-coverage-slack", "pass"),
      TESTS_OUTCOME: "success",
      FETCH_OUTCOME: "success",
      FETCH_STATUS: "200",
      UPLOAD_OUTCOME: "success",
    },
    cases: [
      {
        case: "nothing-found",
        when: "Every part of a scheduled run worked and the report passed, so nothing is posted.",
      },
      {
        case: "manual-pass",
        when: "Every part of a manual run worked and the report passed.",
        env: { GITHUB_EVENT_NAME: "workflow_dispatch" },
      },
      {
        case: "needs-triage",
        when:
          "The report found an uncovered GA operation, a stale or changed allowlist entry, or " +
          "an unexplained SDK-only request.",
        env: {
          COVERAGE_RESULT: "failure",
          COVERAGE_REPORT: checkReport("api-coverage-slack", "fail"),
        },
      },
      {
        case: "spec-download-failed",
        when: "The live spec download answered HTTP 500, so the report did not run.",
        env: {
          COVERAGE_RESULT: "failure",
          FETCH_OUTCOME: "failure",
          FETCH_STATUS: "500",
          COVERAGE_REPORT: checkReport("api-coverage-slack", "did-not-run"),
        },
      },
      {
        case: "spec-no-answer",
        when: "The live spec download got no answer, so the report did not run.",
        env: {
          COVERAGE_RESULT: "failure",
          FETCH_OUTCOME: "failure",
          FETCH_STATUS: "000",
          COVERAGE_REPORT: checkReport("api-coverage-slack", "did-not-run"),
        },
      },
      {
        case: "spec-unreadable",
        when: "The live spec was downloaded, but its operations could not be read.",
        env: {
          COVERAGE_RESULT: "failure",
          FETCH_OUTCOME: "failure",
          FETCH_STATUS: "200",
          COVERAGE_REPORT: checkReport("api-coverage-slack", "did-not-run"),
        },
      },
      {
        case: "offline-tests-failed",
        when: "The offline tests failed, so the report did not run on their incomplete record.",
        env: {
          COVERAGE_RESULT: "failure",
          TESTS_OUTCOME: "failure",
          COVERAGE_REPORT: JSON.stringify({
            result: "did-not-run",
            exit_code: 2,
            reason: "the request record comes from a pytest session that exited 1",
          }),
        },
      },
      {
        case: "job-stopped-before-anything",
        when: "The coverage job failed in its setup, before any part ran.",
        env: {
          COVERAGE_RESULT: "failure",
          COVERAGE_REPORT: "",
          TESTS_OUTCOME: "",
          FETCH_OUTCOME: "",
          FETCH_STATUS: "",
          UPLOAD_OUTCOME: "",
        },
      },
      {
        case: "job-cancelled",
        when: "The coverage job was cancelled during the offline tests.",
        env: {
          COVERAGE_RESULT: "cancelled",
          COVERAGE_REPORT: "",
          TESTS_OUTCOME: "cancelled",
          FETCH_OUTCOME: "",
          FETCH_STATUS: "",
          UPLOAD_OUTCOME: "",
        },
      },
      {
        case: "upload-failed",
        when: "The report passed, but its upload as an artifact failed.",
        env: { COVERAGE_RESULT: "failure", UPLOAD_OUTCOME: "failure" },
      },
      {
        case: "job-failed-outside-parts",
        when: "Every part worked, but the coverage job still failed.",
        env: { COVERAGE_RESULT: "failure" },
      },
      {
        case: "result-unreadable",
        when: "The report's result in the job output is not the JSON the report writes.",
        env: { COVERAGE_RESULT: "failure", COVERAGE_REPORT: '{"result": "pass"}' },
      },
      {
        case: "post-refused",
        when: "Slack refuses the coverage alert, so the step fails and the run shows red.",
        env: {
          COVERAGE_RESULT: "failure",
          COVERAGE_REPORT: checkReport("api-coverage-slack", "fail"),
        },
        slackAnswer: { status: 403, body: "invalid_token" },
      },
      {
        case: "worst-case",
        when:
          "A test of the limits, not a real run: every part failed, with a long reason with " +
          "special characters and a long branch name.",
        env: {
          GITHUB_REF_NAME: LONG_BRANCH,
          COVERAGE_RESULT: "failure",
          TESTS_OUTCOME: "failure",
          FETCH_OUTCOME: "failure",
          FETCH_STATUS: "503",
          UPLOAD_OUTCOME: "failure",
          COVERAGE_REPORT: JSON.stringify({
            result: "did-not-run",
            exit_code: 2,
            reason: `${SPECIAL} ${"x".repeat(500)}`,
          }),
        },
      },
    ],
  },
];

// ---------------------------------------------------------------------------
// Running the cases

function defined(env: CaseEnv): Record<string, string> {
  const result: Record<string, string> = {};
  for (const [name, value] of Object.entries(env)) {
    if (value !== undefined) {
      result[name] = value;
    }
  }
  return result;
}

/**
 * What the message's script posts for the case: run as a step, with its webhook set. The
 * step must pass, or fail when the case has Slack refuse the post.
 */
async function runCase(message: PreviewMessage, entry: PreviewCase): Promise<Preview> {
  const dir = await mkdtemp(join(tmpdir(), "slack-previews-"));
  try {
    const files: Record<string, string> = {};
    for (const [name, content] of Object.entries(entry.files ?? {})) {
      const path = join(dir, name);
      await writeFile(path, content);
      files[name] = path;
    }
    const env = defined({
      ...RUNNER_ENV,
      [message.secretName]: WEBHOOK,
      ...message.env,
      ...entry.env,
      ...files,
    });
    const answer = entry.slackAnswer;
    const { io, recorded } = recordingIo(
      env,
      answer === undefined ? undefined : [new Response(answer.body, { status: answer.status })],
    );
    const status = await message.main(io);
    const expected = answer === undefined || (answer.status >= 200 && answer.status < 300) ? 0 : 1;
    // A post Slack answers with a 5xx is tried again, with the same payload.
    const payloads = new Set(posted(recorded).map((payload) => JSON.stringify(payload)));
    if (status !== expected || payloads.size > 1) {
      throw new Error(
        `${message.message}--${entry.case}: exit ${status}, not ${expected}, and ` +
          `${payloads.size} different posts. ${recorded.lines.join(" | ")}`,
      );
    }
    const [payload] = posted(recorded);
    return {
      message: message.message,
      case: entry.case,
      channel: message.channel,
      when: entry.when,
      payload: payload === undefined ? null : validatePayload(payload),
      ...(answer === undefined ? {} : { slackAnswer: answer, log: recorded.lines }),
    };
  } finally {
    await rm(dir, { recursive: true, force: true });
  }
}

/** Every case of every message, in the order MESSAGES lists them. */
export async function buildPreviews(): Promise<Preview[]> {
  const previews: Preview[] = [];
  for (const message of MESSAGES) {
    for (const entry of message.cases) {
      previews.push(await runCase(message, entry));
    }
  }
  return previews;
}

export function previewFile(preview: Preview): string {
  return `${preview.message}--${preview.case}.json`;
}

export function previewJson(preview: Preview): string {
  return `${JSON.stringify(preview, null, 2)}\n`;
}

/** The Block Kit Builder page that renders the payload's blocks. */
export function blockKitBuilderUrl(payload: SlackPayload): string {
  return `${BLOCK_KIT_BUILDER}${encodeURIComponent(JSON.stringify({ blocks: payload.blocks }))}`;
}

async function writePreviews(): Promise<void> {
  const previews = await buildPreviews();
  const files = new Set(previews.map(previewFile));
  for (const file of await readdir(PREVIEWS_DIR)) {
    if (file.endsWith(".json") && !files.has(file)) {
      await unlink(join(PREVIEWS_DIR, file));
      console.log(`Deleted ${file}: no case writes it.`);
    }
  }
  for (const preview of previews) {
    await writeFile(join(PREVIEWS_DIR, previewFile(preview)), previewJson(preview));
    const shown =
      preview.payload === null ? "nothing is posted" : blockKitBuilderUrl(preview.payload);
    console.log(`${previewFile(preview)}: ${shown}`);
  }
}

if (import.meta.main) {
  await writePreviews();
}
