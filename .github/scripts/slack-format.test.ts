// Builds every Slack message the scripts post, from the test data and from worst cases,
// and checks that slack.ts's validatePayload takes each one as it is (valid Block Kit,
// and nothing over Slack's limits) and that it matches its golden copy in
// testdata/slack-previews/<name>.json.
//
// After a deliberate change to a message, rewrite the golden copies and review the diff:
//   UPDATE_SLACK_PREVIEWS=1 node --test slack-format.test.ts
// That run also prints a Block Kit Builder link for each message, to see how Slack
// renders it.
import assert from "node:assert/strict";
import { readdir, readFile, writeFile } from "node:fs/promises";
import { join } from "node:path";
import { describe, it } from "node:test";

import { buildReleasePayload, readRelease } from "./release-slack.ts";
import {
  type AuditSummary,
  buildVerifiedSecretsPayload,
  buildWeeklyMessage,
  type PackageSummary,
  readAuditReport,
  type Severity,
  type WeeklyRun,
} from "./security-slack.ts";
import { runContext, type SlackPayload, validatePayload } from "./slack.ts";
import { RUNNER_ENV, WEBHOOK } from "./slack-testing.ts";

const TESTDATA = join(import.meta.dirname, "testdata");
const PREVIEWS = join(TESTDATA, "slack-previews");
const UPDATE = process.env["UPDATE_SLACK_PREVIEWS"] === "1";
const BLOCK_KIT_BUILDER = "https://app.slack.com/block-kit-builder#";

// Text a message must show as written: it must not ping, link, format or break a line.
const SPECIAL =
  "<!channel> @here & *bold* _it_ ~s~ `code` |pipe| <https://evil.example|click> " +
  "‮rtl​\nnext line \u{1F680}";
const LONG_BRANCH = `feature/${"a-very-long-branch-name-".repeat(9)}${SPECIAL}`;

const CONTEXT = runContext(RUNNER_ENV);
const LONG_CONTEXT = runContext({ ...RUNNER_ENV, GITHUB_REF_NAME: LONG_BRANCH });

async function testdataSummary(level: "alert" | "notice"): Promise<AuditSummary> {
  const path = join(TESTDATA, "security-slack", level, "audit-summary.json");
  const report = await readAuditReport(path);
  assert.equal(report.state, "read");
  return report.summary;
}

function weekly(run: WeeklyRun): SlackPayload {
  const message = buildWeeklyMessage(run);
  assert.ok(message !== null, "expected a weekly message");
  return message.payload;
}

const SEVERITY_CYCLE: readonly Severity[] = ["CRITICAL", "HIGH", "HIGH", "MEDIUM", "LOW"];

/** An audit summary with 65 advisories in 65 packages, and long lists of everything else. */
function worstCaseSummary(): AuditSummary {
  const packages: PackageSummary[] = [];
  const findings = Array.from({ length: 65 }, (_, index) => {
    const severity = SEVERITY_CYCLE[index % SEVERITY_CYCLE.length] ?? "LOW";
    const name =
      index % 10 === 0 ? `pkg-${index}-${SPECIAL}` : `a-long-package-name-of-many-parts-${index}`;
    const fixed = index % 4 === 0 ? null : `${index}.0.1`;
    packages.push({
      package: name,
      installed: [`${index}.0.0`, `${index}.0.0rc1`, `${index}.0.0.post1.dev7`],
      advisories: 1,
      severe: severity === "CRITICAL" || severity === "HIGH" ? 1 : 0,
      worst: severity,
      unfixed: fixed === null ? 1 : 0,
      fix:
        fixed === null
          ? { action: "none", version: null }
          : { action: index % 3 === 0 ? "add-requirement" : "raise-floor", version: fixed },
    });
    return {
      id: `CVE-2026-${70000 + index}`,
      package: name,
      installed: `${index}.0.0`,
      severity,
      fixed,
      blocking: fixed !== null && (severity === "CRITICAL" || severity === "HIGH"),
    };
  });
  return {
    findings,
    packages,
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

const RELEASE_ENV = {
  ...RUNNER_ENV,
  GITHUB_REF_NAME: "v4.1.0",
  SLACK_WEBHOOK_URL: WEBHOOK,
  RELEASE_TAG: "v4.1.0",
  RELEASE_NAME: "permit 4.1.0",
  RELEASE_URL: "https://github.com/permitio/permit-python/releases/tag/v4.1.0",
  RELEASE_BRANCH: "main",
  RELEASE_PRERELEASE: "false",
  LATEST_TAG: "v4.1.0",
};

/** Each message the scripts post, by the name of its golden copy. */
const MESSAGES: Readonly<Record<string, () => Promise<SlackPayload>>> = {
  "security-weekly-alert": async () =>
    weekly({
      context: CONTEXT,
      audit: {
        result: "failure",
        report: { state: "read", summary: await testdataSummary("alert") },
      },
      gitleaks: { result: "success", findings: 0 },
      trufflehog: { result: "success", verified: 0 },
      release3x: "success",
      dependabot: { open: 3, oldestDays: 9 },
    }),
  "security-weekly-notice": async () =>
    weekly({
      context: CONTEXT,
      audit: {
        result: "success",
        report: { state: "read", summary: await testdataSummary("notice") },
      },
      gitleaks: { result: "success", findings: 2 },
      trufflehog: { result: "success", verified: 0 },
      release3x: "success",
      dependabot: { open: 1, oldestDays: 2 },
    }),
  // Nothing in the audit's lists: only gitleaks found something.
  "security-weekly-notice-empty-lists": async () =>
    weekly({
      context: CONTEXT,
      audit: {
        result: "success",
        report: {
          state: "read",
          summary: {
            findings: [],
            packages: [],
            errors: [],
            pipAuditIncomplete: [],
            accepted: [],
            exceptionProblems: [],
          },
        },
      },
      gitleaks: { result: "success", findings: 1 },
      trufflehog: { result: "success", verified: 0 },
      release3x: null,
      dependabot: { open: 0, oldestDays: null },
    }),
  "security-weekly-every-scan-failed": async () =>
    weekly({
      context: CONTEXT,
      audit: { result: "failure", report: { state: "missing" } },
      gitleaks: { result: "failure", findings: null },
      trufflehog: { result: "failure", verified: null },
      release3x: "failure",
      dependabot: { open: null, oldestDays: null },
    }),
  "security-weekly-summary-unreadable": async () =>
    weekly({
      context: CONTEXT,
      audit: {
        result: "cancelled",
        report: { state: "unreadable", reason: `findings[0] has no text id. ${SPECIAL}` },
      },
      gitleaks: { result: "cancelled", findings: null },
      trufflehog: { result: "cancelled", verified: null },
      release3x: "cancelled",
      dependabot: { open: 1, oldestDays: 0 },
    }),
  "security-weekly-worst-case": async () =>
    weekly({
      context: LONG_CONTEXT,
      audit: { result: "failure", report: { state: "read", summary: worstCaseSummary() } },
      gitleaks: { result: "failure", findings: 120 },
      trufflehog: { result: "failure", verified: 3 },
      release3x: "cancelled",
      dependabot: { open: 40, oldestDays: 120 },
    }),
  "security-verified-secrets": async () =>
    buildVerifiedSecretsPayload(CONTEXT, [
      "• Github: tests/conftest_x.py, line 7, commit fedcba987654",
      "• Stripe: docs/example.md, line 2, commit 0123456789ab",
    ]),
  "security-verified-secrets-worst-case": async () =>
    buildVerifiedSecretsPayload(
      LONG_CONTEXT,
      Array.from(
        { length: 60 },
        (_, index) =>
          `• Detector${index}: ${"dir/".repeat(40)}${SPECIAL}.py, line ${index}, commit ` +
          "fedcba987654",
      ),
    ),
  "release-latest": async () => buildReleasePayload(readRelease(RELEASE_ENV)),
  "release-3x-security": async () =>
    buildReleasePayload(
      readRelease({
        ...RELEASE_ENV,
        RELEASE_TAG: "v3.0.4",
        RELEASE_NAME: "permit 3.0.4",
        RELEASE_URL: "https://github.com/permitio/permit-python/releases/tag/v3.0.4",
        RELEASE_BRANCH: "release/3.x",
        LATEST_TAG: "v4.1.0",
      }),
    ),
  "release-worst-case": async () =>
    buildReleasePayload(
      readRelease({
        ...RELEASE_ENV,
        RELEASE_TAG: "v40.100.2000rc12.post3.dev45",
        RELEASE_NAME: `${SPECIAL} ${"a long release name ".repeat(20)}`,
        RELEASE_URL:
          "https://github.com/permitio/permit-python/releases/tag/v40.100.2000rc12.post3.dev45",
        RELEASE_BRANCH: `release/${"x".repeat(200)}`,
        RELEASE_PRERELEASE: "true",
        LATEST_TAG: "",
      }),
    ),
};

function previewPath(name: string): string {
  return join(PREVIEWS, `${name}.json`);
}

describe("every Slack message", () => {
  for (const [name, build] of Object.entries(MESSAGES)) {
    it(`${name}: valid Block Kit, within Slack's limits, as its golden copy`, async (t) => {
      const payload = await build();
      assert.deepEqual(validatePayload(payload), payload, "the validator changed the message");
      const json = `${JSON.stringify(payload, null, 2)}\n`;
      if (UPDATE) {
        await writeFile(previewPath(name), json);
        const blocks = JSON.stringify({ blocks: payload.blocks });
        t.diagnostic(`${name}: ${BLOCK_KIT_BUILDER}${encodeURIComponent(blocks)}`);
        return;
      }
      const golden = await readFile(previewPath(name), "utf8").catch(() => {
        assert.fail(
          `No ${previewPath(name)}: run UPDATE_SLACK_PREVIEWS=1 node --test slack-format.test.ts`,
        );
      });
      assert.equal(json, golden, `${name} changed: review it, then rewrite the golden copies`);
    });
  }

  it("has a golden copy only for a message that exists", async () => {
    const files = (await readdir(PREVIEWS)).sort();
    assert.deepEqual(files, Object.keys(MESSAGES).map((name) => `${name}.json`).sort());
  });
});
