// Posts the result of the Schema Drift workflow (.github/workflows/schema-drift.yml) to
// the R&D channel, through slack.ts: its notify job runs
// `node .github/scripts/schema-drift-slack.ts` after the drift job, whatever that job's
// result. check_schema_drift.py compares the models and writes its result as JSON
// (check-report.ts); this script words it.
//
// - A scheduled run whose comparison ran and passed, in a job that succeeded, posts
//   nothing. A manual run that passed posts that it passed, so the Slack path can be
//   tried on demand.
// - Anything else is an alert, which says which of these happened, in red:
//   - drift found: the new failing differences, stale allowlist entries and new
//     informational differences, counted;
//   - the comparison did not run, and why (the schema download answered 500, the
//     generator failed, ...);
//   - the job stopped before the comparison wrote a result, or after it passed.
//   It names who owns a red run and links CONTRIBUTING.md's "When the schema drift job
//   fails".
// Every message ends with the branch, the commit and a link to the run.
//
// Input, through the environment:
// - PERMITIO_RND_SLACK_WEBHOOK_URL: the R&D channel's incoming webhook,
//   https://hooks.slack.com/services/... When it is not set, slack.ts's runStep fails the
//   step on the upstream repository, and skips the post with a notice on a fork.
// - DRIFT_RESULT: the drift job's result.
// - DRIFT_REPORT: the drift job's `report` output, which check_schema_drift.py writes;
//   empty when the job stopped before the comparison wrote it.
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
export const GUIDE_ANCHOR = "when-the-schema-drift-job-fails";
const COUNTS = ["failing", "informational", "stale", "allowlisted"] as const;
export type DriftCount = (typeof COUNTS)[number];
const MODELS = "permit/api/models.py";
// The longest reason the message quotes; the job summary and the log have all of it.
const MAX_REASON_CHARS = 300;

export interface DriftRun {
  readonly context: RunContext;
  /** Whether a schedule started the run, rather than a person. */
  readonly scheduled: boolean;
  readonly job: JobResult;
  readonly report: CheckReport<DriftCount>;
}

export type Level = "alert" | "passed";

function drift(counts: Readonly<Record<DriftCount, number>>): string {
  return (
    `${plural(counts.failing, "new failing difference", "new failing differences")}, ` +
    `${plural(counts.stale, "stale allowlist entry", "stale allowlist entries")}, ` +
    `${counts.informational} new informational`
  );
}

/** What happened, in red, for a run that did not pass. */
function failure(run: DriftRun): { title: string; line: string; summary: string } {
  const { job, report } = run;
  const retry =
    "There is no result, which is not a clean one. Read the log and run the workflow again.";
  switch (report.state) {
    case "ran": {
      if (!report.passed) {
        const counted = drift(report.counts);
        return {
          title: "API schema drift found",
          line:
            `:x: *${MODELS} differs from the API schema*: ${counted}. ` +
            "The job summary lists them.",
          summary: counted,
        };
      }
      return {
        title: "API schema drift check did not complete",
        line:
          `:white_check_mark: ${MODELS} matches the API schema apart from allowlisted ` +
          `differences.\n:x: *The drift job then ${ended(job)}*, so the run is not clean. ` +
          "The run's log says why.",
        summary: `the drift job ${ended(job)} after the comparison passed`,
      };
    }
    case "did-not-run": {
      return {
        title: "API schema drift check did not complete",
        line:
          `:x: *The comparison did not run* (the drift job ${ended(job)}): ` +
          `${codeSpan(firstLine(report.reason), MAX_REASON_CHARS)}. ${retry}`,
        summary: "the comparison did not run",
      };
    }
    case "missing": {
      return {
        title: "API schema drift check did not complete",
        line:
          `:x: *The comparison did not run* (the drift job ${ended(job)}): the drift job stopped ` +
          `before the comparison wrote a result. ${retry}`,
        summary: "the comparison did not run",
      };
    }
    case "unreadable": {
      return {
        title: "API schema drift check did not complete",
        line:
          `:x: *The comparison's result could not be read* (the drift job ${ended(job)}): ` +
          `${escapeMrkdwn(report.reason, MAX_REASON_CHARS)}. ${retry}`,
        summary: "the comparison's result could not be read",
      };
    }
  }
}

/**
 * The message for a drift run: a pass on a manual run, an alert for anything but a pass,
 * or null for a scheduled run that passed.
 */
export function buildDriftMessage(
  run: DriftRun,
): { readonly level: Level; readonly payload: SlackPayload } | null {
  const { context, report } = run;
  const repo = escapeMrkdwn(context.repo);
  if (report.state === "ran" && report.passed && run.job === "success") {
    if (run.scheduled) {
      return null;
    }
    const informational = report.counts.informational;
    return {
      level: "passed",
      payload: {
        text: `:white_check_mark: API schema drift check passed in ${repo}.`,
        blocks: [
          section(
            `:white_check_mark: *API schema drift check passed: ${repo}*. ${MODELS} matches ` +
              `the API schema apart from allowlisted differences; ${informational} new ` +
              "informational.",
          ),
          contextBlock(context),
        ],
        unfurl_links: false,
        unfurl_media: false,
      },
    };
  }
  const { title, line, summary } = failure(run);
  const guide = `${context.repoUrl}/blob/main/CONTRIBUTING.md#${GUIDE_ANCHOR}`;
  return {
    level: "alert",
    payload: {
      text: `:rotating_light: ${title} in ${repo}: ${summary}.`,
      blocks: [
        header(`:rotating_light: ${title}: ${context.repo}`),
        section(line),
        section(
          "The SDK maintainers own this run and fix it before the next scheduled run: " +
            `<${guide}|When the schema drift job fails>.`,
        ),
        contextBlock(context),
      ],
      unfurl_links: false,
      unfurl_media: false,
    },
  };
}

export function readDriftRun(env: Env): DriftRun {
  return {
    context: runContext(env),
    scheduled: env["GITHUB_EVENT_NAME"] === "schedule",
    job: jobResult(env, "DRIFT_RESULT"),
    report: parseCheckReport(env["DRIFT_REPORT"] ?? "", COUNTS),
  };
}

function build(env: Env): Message | { readonly nothing: string } {
  const message = buildDriftMessage(readDriftRun(env));
  if (message === null) {
    return { nothing: "The scheduled comparison ran and passed, so nothing is posted." };
  }
  return {
    payload: message.payload,
    what: message.level === "alert" ? "the schema drift alert" : "the schema drift pass",
    secretName: SECRET_NAME,
    notConfigured:
      `${SECRET_NAME} is not set for this repository, so the schema drift result was not ` +
      "posted. Share the organization secret with the repository to post it.",
  };
}

/** Builds the drift message and posts it. Returns the exit code. */
export async function main(io: Io): Promise<number> {
  return runStep(io, async () => build(io.env));
}

if (import.meta.main) {
  process.exitCode = await main(processIo());
}
