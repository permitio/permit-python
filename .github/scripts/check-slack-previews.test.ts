// Tests for check-slack-previews.ts: `node --test .github/scripts/check-slack-previews.test.ts`.
// Each case runs its message's main() the way its notify step runs it, with the webhook
// set, and must post what its sentence says, or nothing.
import assert from "node:assert/strict";
import { describe, it } from "node:test";

import {
  API_COVERAGE_PREVIEW,
  type CheckPreviewCase,
  type CheckPreviewMessage,
  SCHEMA_DRIFT_PREVIEW,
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
  "schema-drift--post-refused": { exit: 1, text: ":rotating_light: API schema drift found in " },
  "schema-drift--worst-case": { exit: 0, text: DRIFT_ALERT },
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
  "api-coverage--tests-failed": {
    exit: 0,
    text: `${COVERAGE_ALERT}permitio/permit-python: the offline tests failed.`,
  },
  "api-coverage--post-refused": { exit: 1, text: ":rotating_light: API coverage needs triage in " },
  "api-coverage--worst-case": { exit: 0, text: COVERAGE_ALERT },
};

const MESSAGES = [SCHEMA_DRIFT_PREVIEW, API_COVERAGE_PREVIEW];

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
  return { status: await message.main(io), recorded };
}

describe("the schema drift and API coverage previews", () => {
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
