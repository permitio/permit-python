// Tests for api-coverage-slack.ts: `node --test .github/scripts/api-coverage-slack.test.ts`.
// testdata/api-coverage-slack holds the results api_coverage.py writes for a pass, a
// report that needs triage and a live spec that was not fetched; test_api_coverage.py
// checks that it still writes them.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, it } from "node:test";

import { buildCoverageMessage, main, readCoverageRun } from "./api-coverage-slack.ts";
import { type Block, runContext, type SlackPayload } from "./slack.ts";
import { posted, recordingIo, RUNNER_ENV, WEBHOOK } from "./slack-testing.ts";

const TESTDATA = join(import.meta.dirname, "testdata", "api-coverage-slack");
const RUN_URL = "https://github.com/permitio/permit-python/actions/runs/42";

/** A `report=` value as the step writes it: one line of JSON. */
function example(name: "pass" | "fail" | "did-not-run"): string {
  return JSON.stringify(JSON.parse(readFileSync(join(TESTDATA, `${name}.json`), "utf8")));
}

/** A scheduled run in which every step worked and the report passed. */
const SCHEDULED: Readonly<Record<string, string>> = {
  ...RUNNER_ENV,
  GITHUB_EVENT_NAME: "schedule",
  PERMITIO_RND_SLACK_WEBHOOK_URL: WEBHOOK,
  COVERAGE_RESULT: "success",
  COVERAGE_REPORT: example("pass"),
  TESTS_OUTCOME: "success",
  FETCH_OUTCOME: "success",
  FETCH_STATUS: "200",
  UPLOAD_OUTCOME: "success",
};
const MANUAL = { ...SCHEDULED, GITHUB_EVENT_NAME: "workflow_dispatch" };

const OK = {
  tests: "*Offline tests*\n:white_check_mark: Passed, and their requests were recorded.",
  fetch: "*Live control-plane spec*\n:white_check_mark: Fetched.",
  report:
    "*Coverage report*\n:white_check_mark: Every GA operation in the live control-plane " +
    "spec is covered or allowlisted.",
  upload:
    "*Report artifact*\n:white_check_mark: Uploaded as `api-coverage-live`, with the live " +
    "snapshot under `live/`.",
};

function alert(changes: Readonly<Record<string, string>>): SlackPayload {
  const message = buildCoverageMessage(readCoverageRun({ ...SCHEDULED, ...changes }));
  assert.equal(message?.level, "alert");
  return message.payload;
}

/** The text of each part's field, in order. */
function fields(payload: SlackPayload): string[] {
  const block: Block | undefined = payload.blocks.find((item) => "fields" in item);
  assert.ok(block !== undefined && "fields" in block, "the alert has no fields");
  return block.fields.map((field) => field.text);
}

function headerText(payload: SlackPayload): string {
  const block = payload.blocks[0];
  assert.ok(block?.type === "header");
  return block.text.text;
}

describe("buildCoverageMessage", () => {
  it("posts nothing for a scheduled run in which everything ran and passed", () => {
    assert.equal(buildCoverageMessage(readCoverageRun(SCHEDULED)), null);
  });

  it("posts a pass for a manual run that passed", () => {
    const message = buildCoverageMessage(readCoverageRun(MANUAL));
    assert.equal(message?.level, "passed");
    const context = runContext(RUNNER_ENV);
    assert.deepEqual(message.payload, {
      text:
        ":white_check_mark: API coverage against the live spec passed in " +
        "permitio/permit-python.",
      blocks: [
        {
          type: "section",
          text: {
            type: "mrkdwn",
            text:
              ":white_check_mark: *API coverage against the live spec passed: " +
              "permitio/permit-python*. Every GA operation in the live control-plane spec is " +
              "covered or allowlisted.",
          },
        },
        {
          type: "context",
          elements: [
            {
              type: "mrkdwn",
              text:
                `Branch \`main\` · Commit <${context.commitUrl}|0123456> · ` +
                `<${RUN_URL}|View the run>`,
            },
          ],
        },
      ],
      unfurl_links: false,
      unfurl_media: false,
    });
  });

  it("alerts a report that needs triage, with each count and every part that worked", () => {
    const payload = alert({ COVERAGE_RESULT: "failure", COVERAGE_REPORT: example("fail") });
    const counted =
      "1 GA operation neither covered nor allowlisted, 1 allowlisted operation whose stage " +
      "changed, 1 stale allowlist entry, 1 unexplained SDK-only request";
    assert.equal(
      payload.text,
      `:rotating_light: API coverage needs triage in permitio/permit-python: ${counted}.`,
    );
    assert.equal(
      headerText(payload),
      ":rotating_light: API coverage needs triage: permitio/permit-python",
    );
    assert.deepEqual(payload.blocks[1], {
      type: "section",
      text: { type: "mrkdwn", text: `*API coverage against the live spec*: ${counted}.` },
    });
    assert.deepEqual(fields(payload), [
      OK.tests,
      OK.fetch,
      `*Coverage report*\n:x: ${counted}. The job summary lists them.`,
      OK.upload,
    ]);
    assert.equal(payload.blocks.at(-1)?.type, "context");
  });

  it("counts in the plural", () => {
    const raw = JSON.stringify({
      result: "fail",
      exit_code: 1,
      missing: 2,
      stale: 0,
      changed: 3,
      sdk_only: 0,
    });
    assert.equal(
      fields(alert({ COVERAGE_RESULT: "failure", COVERAGE_REPORT: raw }))[2],
      "*Coverage report*\n:x: 2 GA operations neither covered nor allowlisted, 3 allowlisted " +
        "operations whose stage changed, 0 stale allowlist entries, 0 unexplained SDK-only " +
        "requests. The job summary lists them.",
    );
  });

  it("alerts when the spec download answered 500: what worked, and why the rest did not", () => {
    const payload = alert({
      COVERAGE_RESULT: "failure",
      COVERAGE_REPORT: example("did-not-run"),
      FETCH_OUTCOME: "failure",
      FETCH_STATUS: "500",
    });
    assert.equal(
      headerText(payload),
      ":rotating_light: API coverage check did not complete: permitio/permit-python",
    );
    assert.equal(
      payload.text,
      ":rotating_light: API coverage check did not complete in permitio/permit-python: the " +
        "live spec was not fetched (HTTP 500); the report did not run.",
    );
    assert.deepEqual(fields(payload), [
      OK.tests,
      "*Live control-plane spec*\n:x: Not fetched: the server answered HTTP 500.",
      "*Coverage report*\n:x: Did not run: `could not read the Control plane spec at " +
        "live/control-plane.json: [Errno 2] No such file or directory: " +
        "'live/control-plane.json'`. There is no result, which is not a clean one.",
      // No live snapshot to point at.
      "*Report artifact*\n:white_check_mark: Uploaded as `api-coverage-live`.",
    ]);
  });

  it("says when the spec download got no answer", () => {
    for (const status of ["000", ""]) {
      const payload = alert({
        COVERAGE_RESULT: "failure",
        COVERAGE_REPORT: example("did-not-run"),
        FETCH_OUTCOME: "failure",
        FETCH_STATUS: status,
      });
      assert.equal(
        fields(payload)[1],
        "*Live control-plane spec*\n:x: Not fetched: no answer from the server. The run's " +
          "log says why.",
      );
    }
  });

  it("says when the spec was fetched but could not be read", () => {
    const payload = alert({
      COVERAGE_RESULT: "failure",
      COVERAGE_REPORT: example("did-not-run"),
      FETCH_OUTCOME: "failure",
      FETCH_STATUS: "200",
    });
    assert.equal(
      fields(payload)[1],
      "*Live control-plane spec*\n:x: Fetched (HTTP 200), but its operations could not be " +
        "read. The run's log says why.",
    );
    assert.match(payload.text, /: the live spec could not be read; the report did not run\.$/);
  });

  it("alerts when the offline tests failed", () => {
    const reason = "the request record comes from a pytest session that exited 1";
    const payload = alert({
      COVERAGE_RESULT: "failure",
      COVERAGE_REPORT: JSON.stringify({ result: "did-not-run", exit_code: 2, reason }),
      TESTS_OUTCOME: "failure",
    });
    assert.deepEqual(fields(payload).slice(0, 3), [
      "*Offline tests*\n:x: Failed, so the request record is incomplete. The run's log says " +
        "which tests.",
      OK.fetch,
      `*Coverage report*\n:x: Did not run: \`${reason}\`. There is no result, which is not a ` +
        "clean one.",
    ]);
    assert.match(payload.text, /: the offline tests failed; the report did not run\.$/);
  });

  it("still posts, with every part in red, when the job stopped before anything ran", () => {
    const payload = alert({
      COVERAGE_RESULT: "failure",
      COVERAGE_REPORT: "",
      TESTS_OUTCOME: "skipped",
      FETCH_OUTCOME: "",
      FETCH_STATUS: "",
      UPLOAD_OUTCOME: "",
    });
    const notRun = "Did not run: the job stopped before this step. The run's log says why.";
    assert.deepEqual(fields(payload), [
      `*Offline tests*\n:x: ${notRun}`,
      `*Live control-plane spec*\n:x: ${notRun}`,
      "*Coverage report*\n:x: No result: the job failed before the report wrote one.",
      `*Report artifact*\n:x: ${notRun}`,
    ]);
    assert.equal(
      payload.text,
      ":rotating_light: API coverage check did not complete in permitio/permit-python: the " +
        "offline tests did not run; the live spec was not fetched; the report did not run; " +
        "the report was not uploaded.",
    );
    const context = payload.blocks.at(-1);
    assert.ok(context?.type === "context");
    assert.match(context.elements[0]?.text ?? "", new RegExp(`<${RUN_URL}\\|View the run>`));
  });

  it("says a part was cancelled, and the parts after it did not run", () => {
    const payload = alert({
      COVERAGE_RESULT: "cancelled",
      COVERAGE_REPORT: "",
      TESTS_OUTCOME: "cancelled",
      FETCH_OUTCOME: "",
      FETCH_STATUS: "",
      UPLOAD_OUTCOME: "",
    });
    assert.deepEqual(fields(payload), [
      "*Offline tests*\n:x: Cancelled.",
      "*Live control-plane spec*\n:x: Did not run: the job stopped before this step. The " +
        "run's log says why.",
      "*Coverage report*\n:x: No result: the job was cancelled before the report wrote one.",
      "*Report artifact*\n:x: Did not run: the job stopped before this step. The run's log " +
        "says why.",
    ]);
  });

  it("reads an outcome the runner never gives as a step that did not run", () => {
    const payload = alert({ COVERAGE_RESULT: "failure", UPLOAD_OUTCOME: "neutral" });
    assert.equal(
      fields(payload)[3],
      "*Report artifact*\n:x: Did not run: the job stopped before this step. The run's log " +
        "says why.",
    );
  });

  it("alerts when the upload failed after the report passed", () => {
    const payload = alert({ COVERAGE_RESULT: "failure", UPLOAD_OUTCOME: "failure" });
    assert.equal(
      headerText(payload),
      ":rotating_light: API coverage check did not complete: permitio/permit-python",
    );
    assert.deepEqual(fields(payload), [
      OK.tests,
      OK.fetch,
      OK.report,
      "*Report artifact*\n:x: `api-coverage-live` was not uploaded. The run's log says why.",
    ]);
  });

  it("alerts when the job failed outside the parts it marks", () => {
    const payload = alert({ COVERAGE_RESULT: "failure" });
    assert.deepEqual(fields(payload), [
      OK.tests,
      OK.fetch,
      OK.report,
      OK.upload,
      "*Coverage job*\n:x: The job failed after every part above worked. The run's log says why.",
    ]);
  });

  it("alerts when the report's result cannot be read", () => {
    const payload = alert({ COVERAGE_RESULT: "failure", COVERAGE_REPORT: '{"result": "pass"}' });
    assert.equal(
      fields(payload)[2],
      "*Coverage report*\n:x: Its result could not be read: its exit code does not match its " +
        "result, pass.",
    );
  });

  it("keeps a reason from pinging or linking", () => {
    const reason = "<!here> <https://evil.test|x> @channel";
    const payload = alert({
      COVERAGE_RESULT: "failure",
      COVERAGE_REPORT: JSON.stringify({ result: "did-not-run", exit_code: 2, reason }),
    });
    const report = fields(payload)[2] ?? "";
    assert.doesNotMatch(report, /<!here>|<https:/);
    assert.match(report, /&lt;!here&gt; &lt;https:\/\/evil\.test\|x&gt; @​channel/);
  });
});

describe("main", () => {
  it("posts nothing, and says so, for a scheduled run that passed", async () => {
    const { io, recorded } = recordingIo(SCHEDULED);
    assert.equal(await main(io), 0);
    assert.deepEqual(recorded.calls, []);
    assert.deepEqual(recorded.lines, [
      "The scheduled coverage report ran and passed, so nothing is posted.",
    ]);
  });

  it("posts the alert of a scheduled run whose spec download failed", async () => {
    const { io, recorded } = recordingIo({
      ...SCHEDULED,
      COVERAGE_RESULT: "failure",
      COVERAGE_REPORT: example("did-not-run"),
      FETCH_OUTCOME: "failure",
      FETCH_STATUS: "500",
    });
    assert.equal(await main(io), 0);
    assert.equal(recorded.calls[0]?.url, WEBHOOK);
    assert.equal(posted(recorded)[0]?.blocks[0]?.type, "header");
    assert.deepEqual(recorded.lines, ["Posted the API coverage alert to Slack."]);
  });

  it("posts the pass of a manual run", async () => {
    const { io, recorded } = recordingIo(MANUAL);
    assert.equal(await main(io), 0);
    assert.equal(posted(recorded).length, 1);
    assert.deepEqual(recorded.lines, ["Posted the API coverage pass to Slack."]);
  });

  it("fails the step when Slack refuses the post", async () => {
    const { io, recorded } = recordingIo({ ...SCHEDULED, COVERAGE_RESULT: "failure" }, [
      new Response("no_service", { status: 404 }),
    ]);
    assert.equal(await main(io), 1);
    assert.match(recorded.lines.join("\n"), /::error title=Slack post failed::Slack answered 404/);
  });

  it("fails the step when Slack keeps answering 500", async () => {
    const { io, recorded } = recordingIo({ ...SCHEDULED, COVERAGE_RESULT: "failure" }, [
      new Response("", { status: 500 }),
    ]);
    assert.equal(await main(io), 1);
    assert.equal(recorded.calls.length, 3);
  });
});
