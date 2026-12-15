// Tests for check-slack-previews.ts: `node --test .github/scripts/check-slack-previews.test.ts`.
// Each case runs its message's main() the way its notify step runs it, with the webhook
// set, and must post what its sentence says, or nothing. A fallback case runs the job's
// last step instead (run-failed-step.ts).
import assert from "node:assert/strict";
import { describe, it } from "node:test";

import {
  API_COVERAGE_PREVIEW,
  type CheckPreviewCase,
  type CheckPreviewMessage,
  SCHEMA_DRIFT_PREVIEW,
  SCRATCH_ENV_SWEEP_PREVIEW,
} from "./check-slack-previews.ts";
import { posted, type Recorded, recordingIo, RUNNER_ENV, WEBHOOK } from "./slack-testing.ts";

interface Expected {
  readonly exit: 0 | 1;
  /** How the notification text starts; null when nothing is posted. */
  readonly text: string | null;
  /** Text the payload must hold. */
  readonly holds?: string;
}

const DRIFT_ALERT = ":rotating_light: API schema drift check did not complete in ";
const COVERAGE_ALERT = ":rotating_light: API coverage check did not complete in ";
const SWEEP_NOT_ALL_DELETED =
  ":rotating_light: Leftover scratch environments could not all be deleted in ";
const SWEEP_DID_NOT_COMPLETE =
  ":rotating_light: Scratch environment sweep did not complete in permitio/permit-python: ";
const EXPECTED: Readonly<Record<string, Expected>> = {
  "schema-drift--drift-found": {
    exit: 0,
    text: ":rotating_light: API schema drift found in ",
    holds: "1 new failing difference, 1 stale allowlist entry, 1 new informational",
  },
  "schema-drift--nothing-found": { exit: 0, text: null },
  "schema-drift--nothing-found-manual": {
    exit: 0,
    text: ":white_check_mark: API schema drift check passed in ",
  },
  "schema-drift--schema-download-500": {
    exit: 0,
    text: DRIFT_ALERT,
    holds: "HTTP Error 500: Internal Server Error",
  },
  "schema-drift--job-stopped": {
    exit: 0,
    text: DRIFT_ALERT,
    holds: "stopped before the comparison wrote a result",
  },
  "schema-drift--job-cancelled": {
    exit: 0,
    text: DRIFT_ALERT,
    holds: "(the drift job was cancelled): the drift job stopped before the comparison wrote",
  },
  "schema-drift--failed-after-pass": {
    exit: 0,
    text: `${DRIFT_ALERT}permitio/permit-python: the drift job failed after the comparison`,
  },
  "schema-drift--result-unreadable": {
    exit: 0,
    text: `${DRIFT_ALERT}permitio/permit-python: the comparison's result could not be read.`,
    holds: "it is not JSON",
  },
  "schema-drift--post-refused": { exit: 1, text: ":rotating_light: API schema drift found in " },
  "schema-drift--worst-case": { exit: 0, text: DRIFT_ALERT },
  "schema-drift--fallback": {
    exit: 0,
    text: ":rotating_light: Schema drift alert: the Schema Drift workflow failed",
    holds: "could not post its result. The drift job failed.",
  },
  "api-coverage--gaps-found": {
    exit: 0,
    text: ":rotating_light: API coverage needs triage in ",
    holds: "1 GA operation neither covered nor allowlisted",
  },
  "api-coverage--nothing-found": { exit: 0, text: null },
  "api-coverage--nothing-found-manual": {
    exit: 0,
    text: ":white_check_mark: API coverage against the live spec passed in ",
  },
  "api-coverage--spec-download-500": {
    exit: 0,
    text: COVERAGE_ALERT,
    holds: "Not fetched: the server answered HTTP 500.",
  },
  "api-coverage--spec-no-answer": {
    exit: 0,
    text: COVERAGE_ALERT,
    holds: "Not fetched: no answer from the server.",
  },
  "api-coverage--spec-unreadable": {
    exit: 0,
    text: `${COVERAGE_ALERT}permitio/permit-python: the live spec could not be read;`,
    holds: "Fetched (HTTP 200), but its operations could not be read.",
  },
  "api-coverage--tests-failed": {
    exit: 0,
    text:
      `${COVERAGE_ALERT}permitio/permit-python: the offline tests failed; the report did ` +
      "not run.",
    holds: "exited 1, so its record is not a complete account",
  },
  "api-coverage--job-stopped": {
    exit: 0,
    text:
      `${COVERAGE_ALERT}permitio/permit-python: the offline tests did not run; the live ` +
      "spec was not fetched; the report did not run; the report was not uploaded.",
  },
  "api-coverage--job-cancelled": {
    exit: 0,
    text: COVERAGE_ALERT,
    holds: "No result: the job was cancelled before the report wrote one.",
  },
  "api-coverage--upload-failed": {
    exit: 0,
    text: `${COVERAGE_ALERT}permitio/permit-python: the report was not uploaded.`,
  },
  "api-coverage--job-failed-outside-parts": {
    exit: 0,
    text: `${COVERAGE_ALERT}permitio/permit-python: the coverage job failed.`,
  },
  "api-coverage--result-unreadable": {
    exit: 0,
    text: `${COVERAGE_ALERT}permitio/permit-python: the report's result could not be read.`,
  },
  "api-coverage--post-refused": { exit: 1, text: ":rotating_light: API coverage needs triage in " },
  "api-coverage--worst-case": { exit: 0, text: COVERAGE_ALERT },
  "api-coverage--fallback": {
    exit: 0,
    text: ":rotating_light: API coverage alert: the API Coverage workflow failed",
    holds: "could not post its result. The coverage job was cancelled.",
  },
  "scratch-env-sweep--found-not-deleted": {
    exit: 0,
    text:
      ":information_source: 3 leftover scratch environments found in permitio/permit-python, " +
      "none deleted.",
    holds: "once the repository variable `SCRATCH_ENV_SWEEP` is `delete`",
  },
  "scratch-env-sweep--deleted": {
    exit: 0,
    text: ":wastebasket: 4 leftover scratch environments deleted in permitio/permit-python.",
  },
  "scratch-env-sweep--could-not-delete": {
    exit: 0,
    text: `${SWEEP_NOT_ALL_DELETED}permitio/permit-python: 3 found, 2 deleted, 1 still there.`,
  },
  "scratch-env-sweep--sweep-did-not-run": {
    exit: 0,
    text:
      `${SWEEP_DID_NOT_COMPLETE}\`PERMITIO_SDK_CI_PROJECT_API_KEY\` is not set or not a ` +
      "project's key, or the CI project's environments could not be listed.",
  },
  "scratch-env-sweep--job-stopped": {
    exit: 0,
    text: `${SWEEP_DID_NOT_COMPLETE}the sweep job failed before the sweep wrote its result.`,
  },
  "scratch-env-sweep--job-cancelled": {
    exit: 0,
    text:
      `${SWEEP_DID_NOT_COMPLETE}the sweep job was cancelled before the sweep wrote its ` +
      "result.",
  },
  "scratch-env-sweep--nothing-found": { exit: 0, text: null },
  "scratch-env-sweep--nothing-found-manual": {
    exit: 0,
    text: ":white_check_mark: No leftover scratch environments in permitio/permit-python.",
    holds: "holds no python-sdk-ci environment older than 6 hours",
  },
  "scratch-env-sweep--post-refused": { exit: 1, text: SWEEP_NOT_ALL_DELETED },
  "scratch-env-sweep--worst-case": {
    exit: 0,
    text: SWEEP_NOT_ALL_DELETED,
    holds: "123456 found, 123000 deleted, 456 still there",
  },
  "scratch-env-sweep--fallback": {
    exit: 0,
    text: ":rotating_light: Sweep alert: the Scratch Environment Sweep workflow failed",
    holds: "could not post its result. The sweep job failed.",
  },
};

const MESSAGES = [SCHEMA_DRIFT_PREVIEW, API_COVERAGE_PREVIEW, SCRATCH_ENV_SWEEP_PREVIEW];

/** The step's environment for the case: the runner's, the webhook, the message's, the case's. */
function stepEnv(message: CheckPreviewMessage, entry: CheckPreviewCase): Record<string, string> {
  const env: Record<string, string> = {};
  const layers = [RUNNER_ENV, { [message.secretName]: WEBHOOK }, message.env, entry.env ?? {}];
  for (const layer of layers) {
    for (const [name, value] of Object.entries(layer)) {
      if (value !== undefined) {
        env[name] = value;
      }
    }
  }
  return env;
}

async function runCase(
  message: CheckPreviewMessage,
  entry: CheckPreviewCase,
): Promise<{ status: number; recorded: Recorded }> {
  const answer = entry.slackAnswer;
  const { io, recorded } = recordingIo(
    stepEnv(message, entry),
    answer === undefined ? undefined : [new Response(answer.body, { status: answer.status })],
  );
  return { status: await (entry.main ?? message.main)(io), recorded };
}

describe("the schema drift, API coverage and scratch environment sweep previews", () => {
  for (const message of MESSAGES) {
    for (const entry of message.cases) {
      const name = `${message.message}--${entry.case}`;
      it(`${name}: ${entry.when}`, async () => {
        const expected = EXPECTED[name];
        assert.ok(expected, `${name} has no expectation in this test`);
        const { status, recorded } = await runCase(message, entry);
        assert.equal(status, expected.exit, recorded.lines.join("\n"));
        const payloads = posted(recorded);
        if (expected.text === null) {
          assert.deepEqual(payloads, []);
          return;
        }
        // A post Slack answers with a 5xx is tried again, with the same payload.
        assert.ok(payloads.length > 0);
        const [payload] = payloads;
        for (const other of payloads) {
          assert.deepEqual(other, payload);
        }
        assert.ok(payload?.text.startsWith(expected.text), payload?.text);
        if (expected.holds !== undefined) {
          assert.ok(JSON.stringify(payload).includes(expected.holds), JSON.stringify(payload));
        }
      });
    }
  }

  it("lists each case once, with a sentence saying when it is posted", () => {
    const names = MESSAGES.flatMap((message) =>
      message.cases.map((entry) => {
        assert.match(entry.when, /^[^\n]+\.$/, entry.case);
        return `${message.message}--${entry.case}`;
      }),
    );
    assert.deepEqual(names.toSorted(), Object.keys(EXPECTED).toSorted());
  });

  it("has a post-refused case for each message, which fails the step", async () => {
    for (const message of MESSAGES) {
      const refused = message.cases.find((entry) => entry.case === "post-refused");
      assert.ok(refused?.slackAnswer, message.message);
      const { status, recorded } = await runCase(message, refused);
      assert.equal(status, 1);
      assert.match(recorded.lines.join("\n"), /::error title=Slack post failed::Slack answered/);
    }
  });

  it("shows the special characters of the worst case as text", async () => {
    for (const message of MESSAGES) {
      const worst = message.cases.find((entry) => entry.case === "worst-case");
      assert.ok(worst, message.message);
      const { recorded } = await runCase(message, worst);
      const json = JSON.stringify(posted(recorded));
      for (const live of ["<!channel>", "@here", "<https://evil.example|click>", "‮"]) {
        assert.ok(!json.includes(live), `${message.message} posts ${live} as it is`);
      }
    }
  });
});
