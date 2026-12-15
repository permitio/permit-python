// The cases that show how the scheduled checks post to Slack: schema-drift-slack.ts
// (Schema Drift), api-coverage-slack.ts (API Coverage, live spec) and
// scratch-env-sweep-slack.ts (Scratch Environment Sweep). slack-previews.ts runs each
// message's main() over each case the way its notify step runs it, and
// check-slack-previews.test.ts checks what each case posts.
//
// A case sets the job outputs the notify step reads. Each report comes from a file in
// testdata that check_schema_drift.py or api_coverage.py writes for the same run; their
// tests check that they still write it. The sweep's outputs are counts, which
// test_scratch_envs.py checks that scratch_envs.py writes.

import { readFileSync } from "node:fs";
import { join } from "node:path";

import { main as coverageMain, SECRET_NAME as COVERAGE_SECRET } from "./api-coverage-slack.ts";
import { runFailedStep } from "./run-failed-step.ts";
import { main as driftMain, SECRET_NAME as DRIFT_SECRET } from "./schema-drift-slack.ts";
import { main as sweepMain, SECRET_NAME as SWEEP_SECRET } from "./scratch-env-sweep-slack.ts";
import type { Io } from "./slack.ts";

type CaseEnv = Readonly<Record<string, string | undefined>>;

export interface CheckPreviewCase {
  readonly case: string;
  /** One plain sentence: when the script posts this. */
  readonly when: string;
  /** The step's environment on top of the message's. */
  readonly env?: CaseEnv;
  /** What Slack answers the post; it takes it when this is not set. */
  readonly slackAnswer?: { readonly status: number; readonly body: string };
  /** What posts it, when that is not the message's script. */
  readonly main?: (io: Io) => Promise<number>;
}

export interface CheckPreviewMessage {
  readonly message: string;
  readonly channel: "rnd";
  /** The secret that holds the channel's webhook. */
  readonly secretName: string;
  readonly main: (io: Io) => Promise<number>;
  /** The environment every case starts from, on top of the runner's. */
  readonly env: CaseEnv;
  readonly cases: readonly CheckPreviewCase[];
}

const TESTDATA = join(import.meta.dirname, "testdata");

/** A report from testdata as the job output holds it: one line of JSON. */
function report(check: "schema-drift-slack" | "api-coverage-slack", name: string): string {
  return JSON.stringify(JSON.parse(readFileSync(join(TESTDATA, check, `${name}.json`), "utf8")));
}

// The limits of a message: text that must show as written, in a long branch name and in
// a reason whose first line, the one the message quotes, is longer than it shows.
const SPECIAL =
  "<!channel> @here & *bold* _it_ ~s~ `code` |pipe| <https://evil.example|click> " +
  "‮rtl​ \u{1F680}";
const LONG_BRANCH = `feature/${"a-very-long-branch-name-".repeat(9)}${SPECIAL}\nnext line`;
const LONG_REASON =
  `${SPECIAL} ${"could not read the spec ".repeat(20)}\n` + "Traceback (most recent call last):";

function didNotRun(reason: string): string {
  return JSON.stringify({ exit_code: 2, reason, result: "did-not-run" });
}

const DRIFT_FOUND = { DRIFT_RESULT: "failure", DRIFT_REPORT: report("schema-drift-slack", "fail") };

export const SCHEMA_DRIFT_PREVIEW: CheckPreviewMessage = {
  message: "schema-drift",
  channel: "rnd",
  secretName: DRIFT_SECRET,
  main: driftMain,
  env: {
    GITHUB_EVENT_NAME: "schedule",
    DRIFT_RESULT: "success",
    DRIFT_REPORT: report("schema-drift-slack", "pass"),
  },
  cases: [
    {
      case: "drift-found",
      when:
        "The comparison finds a difference between permit/api/models.py and the API schema " +
        "that the allowlist does not cover, or a stale allowlist entry.",
      env: DRIFT_FOUND,
    },
    {
      case: "nothing-found",
      when: "A scheduled run's comparison finds no new failing difference, so nothing is posted.",
    },
    {
      case: "nothing-found-manual",
      when: "A run started by hand finds no new failing difference.",
      env: { GITHUB_EVENT_NAME: "workflow_dispatch" },
    },
    {
      case: "schema-download-500",
      when:
        "The comparison cannot run, here because the API schema download answered HTTP 500 " +
        "three times.",
      env: { DRIFT_RESULT: "failure", DRIFT_REPORT: report("schema-drift-slack", "did-not-run") },
    },
    {
      case: "job-stopped",
      when:
        "The drift job stops before the comparison writes a result, for example when a setup " +
        "step fails.",
      env: { DRIFT_RESULT: "failure", DRIFT_REPORT: "" },
    },
    {
      case: "job-cancelled",
      when: "The drift job is cancelled before the comparison writes a result.",
      env: { DRIFT_RESULT: "cancelled", DRIFT_REPORT: "" },
    },
    {
      case: "failed-after-pass",
      when: "The comparison passes, but the drift job fails after it.",
      env: { DRIFT_RESULT: "failure" },
    },
    {
      case: "result-unreadable",
      when: "The comparison's result in the job output is not the JSON the check writes.",
      env: { DRIFT_RESULT: "failure", DRIFT_REPORT: "{not json" },
    },
    {
      case: "post-refused",
      when:
        "Slack answers the drift alert with HTTP 500 three times, so the notify job fails and " +
        "the run shows red.",
      env: DRIFT_FOUND,
      slackAnswer: { status: 500, body: "internal_error" },
    },
    {
      case: "worst-case",
      when:
        "A test of the limits, not a real run: a long reason with special characters, and a " +
        "long branch name.",
      env: {
        GITHUB_REF_NAME: LONG_BRANCH,
        DRIFT_RESULT: "failure",
        DRIFT_REPORT: didNotRun(LONG_REASON),
      },
    },
    {
      case: "fallback",
      when:
        "The drift alert did not succeed, here because Node could not be set up, so the " +
        "job's last step posts this with bash, jq and curl.",
      env: DRIFT_FOUND,
      main: runFailedStep("schema-drift.yml"),
    },
  ],
};

const GAPS_FOUND = {
  COVERAGE_RESULT: "failure",
  COVERAGE_REPORT: report("api-coverage-slack", "fail"),
};
const SPEC_NOT_FETCHED = {
  COVERAGE_RESULT: "failure",
  FETCH_OUTCOME: "failure",
  COVERAGE_REPORT: report("api-coverage-slack", "did-not-run"),
};

export const API_COVERAGE_PREVIEW: CheckPreviewMessage = {
  message: "api-coverage",
  channel: "rnd",
  secretName: COVERAGE_SECRET,
  main: coverageMain,
  env: {
    GITHUB_EVENT_NAME: "schedule",
    COVERAGE_RESULT: "success",
    COVERAGE_REPORT: report("api-coverage-slack", "pass"),
    TESTS_OUTCOME: "success",
    FETCH_OUTCOME: "success",
    FETCH_STATUS: "200",
    UPLOAD_OUTCOME: "success",
  },
  cases: [
    {
      case: "gaps-found",
      when:
        "The live control-plane spec has a GA operation that no offline test covers and the " +
        "allowlist does not list, or the allowlist is out of date.",
      env: GAPS_FOUND,
    },
    {
      case: "nothing-found",
      when:
        "Every step of a scheduled run works and the report finds every GA operation covered " +
        "or allowlisted, so nothing is posted.",
    },
    {
      case: "nothing-found-manual",
      when: "Every step of a run started by hand works and the report finds no gap.",
      env: { GITHUB_EVENT_NAME: "workflow_dispatch" },
    },
    {
      case: "spec-download-500",
      when:
        "The live spec download answers HTTP 500 after its retries, so the report has no " +
        "spec to read and does not run.",
      env: { ...SPEC_NOT_FETCHED, FETCH_STATUS: "500" },
    },
    {
      case: "spec-no-answer",
      when:
        "The live spec download gets no answer, for example a timeout, so the report does " +
        "not run.",
      env: { ...SPEC_NOT_FETCHED, FETCH_STATUS: "000" },
    },
    {
      case: "spec-unreadable",
      when:
        "The live spec downloads, but its operations cannot be read, so the report does not " +
        "run.",
      env: { ...SPEC_NOT_FETCHED, FETCH_STATUS: "200" },
    },
    {
      case: "tests-failed",
      when:
        "The offline tests fail, so the report refuses their incomplete request record and " +
        "does not run.",
      env: {
        COVERAGE_RESULT: "failure",
        TESTS_OUTCOME: "failure",
        COVERAGE_REPORT: didNotRun(
          "the offline test session that wrote /tmp/api-coverage/offline.jsonl exited 1, so " +
            "its record is not a complete account of what the tests send",
        ),
      },
    },
    {
      case: "job-stopped",
      when: "The coverage job fails in its setup, before any part runs.",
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
      when: "The coverage job is cancelled during the offline tests.",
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
      when: "The report passes, but its upload as an artifact fails.",
      env: { COVERAGE_RESULT: "failure", UPLOAD_OUTCOME: "failure" },
    },
    {
      case: "job-failed-outside-parts",
      when: "Every part works, but the coverage job still fails.",
      env: { COVERAGE_RESULT: "failure" },
    },
    {
      case: "result-unreadable",
      when: "The report's result in the job output is not the JSON the report writes.",
      env: { COVERAGE_RESULT: "failure", COVERAGE_REPORT: '{"result": "pass"}' },
    },
    {
      case: "post-refused",
      when:
        "Slack refuses the coverage alert, here because the channel was archived, so the " +
        "notify job fails and the run shows red.",
      env: GAPS_FOUND,
      slackAnswer: { status: 410, body: "channel_is_archived" },
    },
    {
      case: "worst-case",
      when:
        "A test of the limits, not a real run: every part fails, with a long reason with " +
        "special characters and a long branch name.",
      env: {
        GITHUB_REF_NAME: LONG_BRANCH,
        COVERAGE_RESULT: "failure",
        TESTS_OUTCOME: "failure",
        FETCH_OUTCOME: "failure",
        FETCH_STATUS: "503",
        COVERAGE_REPORT: didNotRun(LONG_REASON),
        UPLOAD_OUTCOME: "failure",
      },
    },
    {
      case: "fallback",
      when:
        "The coverage alert did not succeed, here in a run that was cancelled, so the job's " +
        "last step posts this with bash, jq and curl.",
      env: { ...GAPS_FOUND, COVERAGE_RESULT: "cancelled" },
      main: runFailedStep("api-coverage.yml"),
    },
  ],
};

const NOT_ALL_DELETED = {
  SWEEP_RESULT: "failure",
  SWEEP_EXIT: "1",
  FOUND: "3",
  DELETED: "2",
  FAILED: "1",
  MODE: "delete",
};
const NO_COUNTS = { SWEEP_EXIT: "", FOUND: "", DELETED: "", FAILED: "" };
// The sweep's one untrusted text is the branch, which the message cuts at 100 characters,
// so the special characters come first.
const HOSTILE_BRANCH = `${SPECIAL}\nnext line ${"a-very-long-branch-name-".repeat(9)}`;

export const SCRATCH_ENV_SWEEP_PREVIEW: CheckPreviewMessage = {
  message: "scratch-env-sweep",
  channel: "rnd",
  secretName: SWEEP_SECRET,
  main: sweepMain,
  env: {
    GITHUB_EVENT_NAME: "schedule",
    MAX_AGE_HOURS: "6",
    SWEEP_RESULT: "success",
    SWEEP_EXIT: "0",
    FOUND: "0",
    DELETED: "0",
    FAILED: "0",
    MODE: "dry-run",
  },
  cases: [
    {
      case: "found-not-deleted",
      when:
        "The sweep finds leftover scratch environments and only lists them, because " +
        "deleting is off.",
      env: { FOUND: "3" },
    },
    {
      case: "deleted",
      when: "The sweep finds leftover scratch environments and deletes every one.",
      env: { FOUND: "4", DELETED: "4", MODE: "delete" },
    },
    {
      case: "could-not-delete",
      when:
        "The sweep deletes the leftovers it finds, but one still exists after its delete, " +
        "so the sweep job fails.",
      env: NOT_ALL_DELETED,
    },
    {
      case: "sweep-did-not-run",
      when:
        "The sweep cannot run, here because the CI project's environments could not be " +
        "listed, so the sweep job fails with no counts.",
      env: { SWEEP_RESULT: "failure", ...NO_COUNTS, SWEEP_EXIT: "2", MODE: "delete" },
    },
    {
      case: "job-stopped",
      when:
        "The sweep job fails before the sweep writes its counts, for example when the " +
        "checkout fails.",
      env: { SWEEP_RESULT: "failure", ...NO_COUNTS, MODE: "" },
    },
    {
      case: "job-cancelled",
      when: "The sweep job is cancelled while the sweep deletes, before it writes its counts.",
      env: { SWEEP_RESULT: "cancelled", ...NO_COUNTS, MODE: "delete" },
    },
    {
      case: "nothing-found",
      when: "A scheduled sweep finds no leftover, so nothing is posted.",
    },
    {
      case: "nothing-found-manual",
      when: "A sweep started by hand finds no leftover.",
      env: { GITHUB_EVENT_NAME: "workflow_dispatch" },
    },
    {
      case: "post-refused",
      when:
        "Slack refuses the sweep alert, here because the webhook was removed, so the notify " +
        "job fails and the run shows red.",
      env: NOT_ALL_DELETED,
      slackAnswer: { status: 404, body: "no_service" },
    },
    {
      case: "worst-case",
      when:
        "A test of the limits, not a real run: large counts and a long branch name that " +
        "starts with special characters.",
      env: {
        ...NOT_ALL_DELETED,
        GITHUB_REF_NAME: HOSTILE_BRANCH,
        FOUND: "123456",
        DELETED: "123000",
        FAILED: "456",
      },
    },
    {
      case: "fallback",
      when:
        "The sweep alert did not succeed, here because the checkout failed, so the job's " +
        "last step posts this with bash, jq and curl.",
      env: NOT_ALL_DELETED,
      main: runFailedStep("scratch-env-sweep.yml"),
    },
  ],
};
