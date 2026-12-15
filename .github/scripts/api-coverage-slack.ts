// Posts the result of the API Coverage (live spec) workflow
// (.github/workflows/api-coverage.yml) to the R&D channel, through slack.ts: its notify
// job runs `node .github/scripts/api-coverage-slack.ts` after the coverage job, whatever
// that job's result. api_coverage.py builds the report and writes its result as JSON
// (check-report.ts); this script words it.
//
// - A scheduled run in which every part ran and the report passed posts nothing. A
//   manual run that passed posts that it passed, so the Slack path can be tried on
//   demand.
// - Anything else is an alert with one field per part of the coverage job, each marked
//   :white_check_mark: when it worked and :x: when it failed or did not run, saying
//   what happened:
//   - the offline tests that record the SDK's requests;
//   - the download of the live control-plane spec, with the HTTP status it got;
//   - the report: the GA operations neither covered nor allowlisted, the allowlisted
//     operations whose stage changed, the stale allowlist entries and the unexplained
//     SDK-only requests, counted; or why it did not run;
//   - the upload of the report and the live snapshot, `api-coverage-live`;
//   and the job's own result when it failed outside those parts.
// Every message ends with the branch, the commit and a link to the run.
//
// Input, through the environment:
// - PERMITIO_RND_SLACK_WEBHOOK_URL: the R&D channel's incoming webhook,
//   https://hooks.slack.com/services/... When it is not set, slack.ts's runStep fails the
//   step on the upstream repository, and skips the post with a notice on a fork.
// - COVERAGE_RESULT: the coverage job's result.
// - COVERAGE_REPORT: the coverage job's `report` output, which api_coverage.py writes;
//   empty when the job stopped before the report wrote it.
// - TESTS_OUTCOME, FETCH_OUTCOME and UPLOAD_OUTCOME: the outcome of the offline tests,
//   the spec download and the upload steps; empty when the job stopped before the step.
// - FETCH_STATUS: the HTTP status of the spec download's last attempt; 000 or empty when
//   no answer came.
// - GITHUB_EVENT_NAME, GITHUB_SERVER_URL, GITHUB_REPOSITORY, GITHUB_RUN_ID, GITHUB_SHA
//   and GITHUB_REF_NAME come from the runner.
//
// Exit codes are runStep's (slack.ts): 0 posted, nothing to post, or no webhook on a
// fork (a notice); 1 Slack did not take the message, PERMITIO_RND_SLACK_WEBHOOK_URL is not a Slack
// webhook, or it is not set on the upstream repository; 2 an input the runner sets is
// missing or invalid, or the message is not valid Block Kit. On 1 or 2 the notify job's
// last step posts that the run failed, without this script.

import { type CheckReport, firstLine, parseCheckReport } from "./check-report.ts";
import {
  codeSpan,
  contextBlock,
  ended,
  type Env,
  escapeMrkdwn,
  header,
  type Io,
  JOB_RESULTS,
  type JobResult,
  jobResult,
  type Message,
  plural,
  processIo,
  type RunContext,
  runContext,
  runStep,
  section,
  type SlackPayload,
} from "./slack.ts";

export const SECRET_NAME = "PERMITIO_RND_SLACK_WEBHOOK_URL";
const COUNTS = ["missing", "stale", "changed", "sdk_only"] as const;
export type CoverageCount = (typeof COUNTS)[number];
export const ARTIFACT = "api-coverage-live";
// The longest reason the message quotes; the job summary and the log have all of it.
const MAX_REASON_CHARS = 300;

/** A step's outcome; null when the job stopped before the step. */
export type Outcome = JobResult | null;

export interface CoverageRun {
  readonly context: RunContext;
  /** Whether a schedule started the run, rather than a person. */
  readonly scheduled: boolean;
  readonly job: JobResult;
  readonly tests: Outcome;
  readonly fetch: { readonly outcome: Outcome; readonly status: number | null };
  readonly report: CheckReport<CoverageCount>;
  readonly upload: Outcome;
}

export type Level = "alert" | "passed";

interface Part {
  readonly name: string;
  readonly ok: boolean;
  /** The field's text after its icon. */
  readonly text: string;
  /** What went wrong, for the notification text; empty when the part worked. */
  readonly problem: string;
}

function notRun(outcome: Outcome): string {
  return outcome === "cancelled"
    ? "Cancelled."
    : "Did not run: the job stopped before this step. The run's log says why.";
}

function testsPart(tests: Outcome): Part {
  const name = "Offline tests";
  if (tests === "success") {
    return { name, ok: true, text: "Passed, and their requests were recorded.", problem: "" };
  }
  if (tests === "failure") {
    return {
      name,
      ok: false,
      text: "Failed, so the request record is incomplete. The run's log says which tests.",
      problem: "the offline tests failed",
    };
  }
  return { name, ok: false, text: notRun(tests), problem: "the offline tests did not run" };
}

function fetchPart(fetch: CoverageRun["fetch"]): Part {
  const name = "Live control-plane spec";
  const { outcome, status } = fetch;
  if (outcome === "success") {
    return { name, ok: true, text: "Fetched.", problem: "" };
  }
  if (outcome !== "failure") {
    return { name, ok: false, text: notRun(outcome), problem: "the live spec was not fetched" };
  }
  if (status === null || status === 0) {
    return {
      name,
      ok: false,
      text: "Not fetched: no answer from the server. The run's log says why.",
      problem: "the live spec was not fetched",
    };
  }
  if (status >= 200 && status < 300) {
    return {
      name,
      ok: false,
      text:
        `Fetched (HTTP ${status}), but its operations could not be read. The run's log ` +
        "says why.",
      problem: "the live spec could not be read",
    };
  }
  return {
    name,
    ok: false,
    text: `Not fetched: the server answered HTTP ${status}.`,
    problem: `the live spec was not fetched (HTTP ${status})`,
  };
}

function reportPart(report: CheckReport<CoverageCount>, job: JobResult): Part {
  const name = "Coverage report";
  switch (report.state) {
    case "ran": {
      if (report.passed) {
        return {
          name,
          ok: true,
          text: "Every GA operation in the live control-plane spec is covered or allowlisted.",
          problem: "",
        };
      }
      const { missing, changed, stale, sdk_only: sdkOnly } = report.counts;
      const counted = [
        `${plural(missing, "GA operation", "GA operations")} neither covered nor allowlisted`,
        `${plural(changed, "allowlisted operation", "allowlisted operations")} whose stage ` +
          "changed",
        plural(stale, "stale allowlist entry", "stale allowlist entries"),
        plural(sdkOnly, "unexplained SDK-only request", "unexplained SDK-only requests"),
      ].join(", ");
      return {
        name,
        ok: false,
        text: `${counted}. The job summary lists them.`,
        problem: counted,
      };
    }
    case "did-not-run": {
      return {
        name,
        ok: false,
        text:
          `Did not run: ${codeSpan(firstLine(report.reason), MAX_REASON_CHARS)}. There is no ` +
          "result, which is not a clean one.",
        problem: "the report did not run",
      };
    }
    case "missing": {
      return {
        name,
        ok: false,
        text: `No result: the job ${ended(job)} before the report wrote one.`,
        problem: "the report did not run",
      };
    }
    case "unreadable": {
      return {
        name,
        ok: false,
        text: `Its result could not be read: ${escapeMrkdwn(report.reason, MAX_REASON_CHARS)}.`,
        problem: "the report's result could not be read",
      };
    }
  }
}

function uploadPart(upload: Outcome, fetched: boolean): Part {
  const name = "Report artifact";
  if (upload === "success") {
    // The live snapshot is there only when the spec download worked.
    const snapshot = fetched ? `, with the live snapshot under ${codeSpan("live/")}` : "";
    return { name, ok: true, text: `Uploaded as ${codeSpan(ARTIFACT)}${snapshot}.`, problem: "" };
  }
  if (upload === "failure") {
    return {
      name,
      ok: false,
      text: `${codeSpan(ARTIFACT)} was not uploaded. The run's log says why.`,
      problem: "the report was not uploaded",
    };
  }
  return { name, ok: false, text: notRun(upload), problem: "the report was not uploaded" };
}

/** Each part of the coverage job, and the job itself when it failed outside them. */
export function parts(run: CoverageRun): Part[] {
  const found = [
    testsPart(run.tests),
    fetchPart(run.fetch),
    reportPart(run.report, run.job),
    uploadPart(run.upload, run.fetch.outcome === "success"),
  ];
  if (run.job !== "success" && found.every((part) => part.ok)) {
    found.push({
      name: "Coverage job",
      ok: false,
      text: `The job ${ended(run.job)} after every part above worked. The run's log says why.`,
      problem: `the coverage job ${ended(run.job)}`,
    });
  }
  return found;
}

/**
 * The message for a coverage run: a pass on a manual run, an alert for anything but a
 * pass, or null for a scheduled run that passed.
 */
export function buildCoverageMessage(
  run: CoverageRun,
): { readonly level: Level; readonly payload: SlackPayload } | null {
  const { context, report } = run;
  const repo = escapeMrkdwn(context.repo);
  const found = parts(run);
  if (found.every((part) => part.ok)) {
    if (run.scheduled) {
      return null;
    }
    return {
      level: "passed",
      payload: {
        text: `:white_check_mark: API coverage against the live spec passed in ${repo}.`,
        blocks: [
          section(
            `:white_check_mark: *API coverage against the live spec passed: ${repo}*. Every ` +
              "GA operation in the live control-plane spec is covered or allowlisted.",
          ),
          contextBlock(context),
        ],
        unfurl_links: false,
        unfurl_media: false,
      },
    };
  }
  const title =
    report.state === "ran" && !report.passed
      ? "API coverage needs triage"
      : "API coverage check did not complete";
  const problems = found.filter((part) => !part.ok).map((part) => part.problem);
  return {
    level: "alert",
    payload: {
      text: `:rotating_light: ${title} in ${repo}: ${problems.join("; ")}.`,
      blocks: [
        header(`:rotating_light: ${title}: ${context.repo}`),
        section(`*API coverage against the live spec*: ${problems.join("; ")}.`),
        {
          type: "section",
          fields: found.map((part) => ({
            type: "mrkdwn",
            text: `*${part.name}*\n${part.ok ? ":white_check_mark:" : ":x:"} ${part.text}`,
          })),
        },
        contextBlock(context),
      ],
      unfurl_links: false,
      unfurl_media: false,
    },
  };
}

/** A step outcome from a job output: null when the job stopped before the step. */
function outcome(env: Env, name: string): Outcome {
  const value = env[name] ?? "";
  return JOB_RESULTS.find((known) => known === value) ?? null;
}

/** curl's `%{http_code}`: three digits, 000 when no answer came. */
function httpStatus(env: Env, name: string): number | null {
  const value = env[name] ?? "";
  return /^\d{3}$/.test(value) ? Number(value) : null;
}

export function readCoverageRun(env: Env): CoverageRun {
  return {
    context: runContext(env),
    scheduled: env["GITHUB_EVENT_NAME"] === "schedule",
    job: jobResult(env, "COVERAGE_RESULT"),
    tests: outcome(env, "TESTS_OUTCOME"),
    fetch: { outcome: outcome(env, "FETCH_OUTCOME"), status: httpStatus(env, "FETCH_STATUS") },
    report: parseCheckReport(env["COVERAGE_REPORT"] ?? "", COUNTS),
    upload: outcome(env, "UPLOAD_OUTCOME"),
  };
}

function build(env: Env): Message | { readonly nothing: string } {
  const message = buildCoverageMessage(readCoverageRun(env));
  if (message === null) {
    return { nothing: "The scheduled coverage report ran and passed, so nothing is posted." };
  }
  return {
    payload: message.payload,
    what: message.level === "alert" ? "the API coverage alert" : "the API coverage pass",
    secretName: SECRET_NAME,
    notConfigured:
      `${SECRET_NAME} is not set for this repository, so the API coverage result was not ` +
      "posted. Share the organization secret with the repository to post it.",
  };
}

/** Builds the coverage message and posts it. Returns the exit code. */
export async function main(io: Io): Promise<number> {
  return runStep(io, async () => build(io.env));
}

if (import.meta.main) {
  process.exitCode = await main(processIo());
}
