// Tests for schema-drift-slack.ts: `node --test .github/scripts/schema-drift-slack.test.ts`.
// testdata/schema-drift-slack holds the results check_schema_drift.py writes for a pass,
// drift found and a schema download that answered 500; test_check_schema_drift.py checks
// that it still writes them.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, it } from "node:test";

import { parseCheckReport } from "./check-report.ts";
import {
  buildDriftMessage,
  type DriftCount,
  type DriftRun,
  GUIDE_ANCHOR,
  main,
  readDriftRun,
} from "./schema-drift-slack.ts";
import { runContext, type SlackPayload } from "./slack.ts";
import { posted, recordingIo, RUNNER_ENV, WEBHOOK } from "./slack-testing.ts";

const TESTDATA = join(import.meta.dirname, "testdata", "schema-drift-slack");
const REPO_ROOT = join(import.meta.dirname, "..", "..");
const RUN_URL = "https://github.com/permitio/permit-python/actions/runs/42";
const GUIDE =
  "https://github.com/permitio/permit-python/blob/main/CONTRIBUTING.md" +
  "#when-the-schema-drift-job-fails";
const OWNER_LINE =
  "The SDK maintainers own this run and fix it before the next scheduled run: " +
  `<${GUIDE}|When the schema drift job fails>.`;

/** A `report=` value as the step writes it: one line of JSON. */
function example(name: "pass" | "fail" | "did-not-run"): string {
  return JSON.stringify(JSON.parse(readFileSync(join(TESTDATA, `${name}.json`), "utf8")));
}

const SCHEDULED = {
  ...RUNNER_ENV,
  GITHUB_EVENT_NAME: "schedule",
  PERMITIO_RND_SLACK_WEBHOOK_URL: WEBHOOK,
  DRIFT_RESULT: "success",
  DRIFT_REPORT: example("pass"),
};
const MANUAL = { ...SCHEDULED, GITHUB_EVENT_NAME: "workflow_dispatch" };

function run(changes: Partial<DriftRun> = {}): DriftRun {
  return { ...readDriftRun(SCHEDULED), ...changes };
}

function report(raw: string): DriftRun["report"] {
  return parseCheckReport<DriftCount>(raw, ["failing", "informational", "stale", "allowlisted"]);
}

function alert(changes: Partial<DriftRun>): SlackPayload {
  const message = buildDriftMessage(run(changes));
  assert.equal(message?.level, "alert");
  return message.payload;
}

function sectionText(payload: SlackPayload, index: number): string {
  const block = payload.blocks[index];
  assert.ok(block?.type === "section" && "text" in block, JSON.stringify(block));
  return block.text.text;
}

describe("buildDriftMessage", () => {
  it("posts nothing for a scheduled run whose comparison ran and passed", () => {
    assert.equal(buildDriftMessage(run()), null);
  });

  it("posts a pass for a manual run that passed, with the informational count", () => {
    const message = buildDriftMessage(readDriftRun(MANUAL));
    assert.equal(message?.level, "passed");
    const context = runContext(RUNNER_ENV);
    assert.deepEqual(message.payload, {
      text: ":white_check_mark: API schema drift check passed in permitio/permit-python.",
      blocks: [
        {
          type: "section",
          text: {
            type: "mrkdwn",
            text:
              ":white_check_mark: *API schema drift check passed: permitio/permit-python*. " +
              "permit/api/models.py matches the API schema apart from allowlisted " +
              "differences; 1 new informational.",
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

  it("alerts on drift found, with the counts, the owner, the guide and the run", () => {
    const payload = alert({ job: "failure", report: report(example("fail")) });
    assert.equal(
      payload.text,
      ":rotating_light: API schema drift found in permitio/permit-python: 1 new failing " +
        "difference, 1 stale allowlist entry, 1 new informational.",
    );
    assert.deepEqual(payload.blocks.slice(0, 3), [
      {
        type: "header",
        text: {
          type: "plain_text",
          text: ":rotating_light: API schema drift found: permitio/permit-python",
          emoji: true,
        },
      },
      {
        type: "section",
        text: {
          type: "mrkdwn",
          text:
            ":x: *permit/api/models.py differs from the API schema*: 1 new failing " +
            "difference, 1 stale allowlist entry, 1 new informational. The job summary " +
            "lists them.",
        },
      },
      { type: "section", text: { type: "mrkdwn", text: OWNER_LINE } },
    ]);
    assert.equal(payload.blocks[3]?.type, "context");
    assert.equal(payload.blocks.length, 4);
  });

  it("counts in the plural", () => {
    const raw = JSON.stringify({
      result: "fail",
      exit_code: 1,
      failing: 3,
      informational: 2,
      stale: 0,
      allowlisted: 4,
    });
    assert.match(
      sectionText(alert({ job: "failure", report: report(raw) }), 1),
      /: 3 new failing differences, 0 stale allowlist entries, 2 new informational\./,
    );
  });

  it("alerts when the schema download answered 500, quoting why", () => {
    const payload = alert({ job: "failure", report: report(example("did-not-run")) });
    assert.equal(
      payload.text,
      ":rotating_light: API schema drift check did not complete in permitio/permit-python: " +
        "the comparison did not run.",
    );
    assert.equal(payload.blocks[0]?.type, "header");
    assert.equal(
      sectionText(payload, 1),
      ":x: *The comparison did not run* (the drift job failed): `could not fetch the API " +
        "schema from https://api.permit.io/v2/openapi.json in 3 attempts: HTTP Error 500: " +
        "Internal Server Error`. There is no result, which is not a clean one. Read the log " +
        "and run the workflow again.",
    );
    assert.equal(sectionText(payload, 2), OWNER_LINE);
  });

  it("quotes only the first line of a long reason, cut to fit", () => {
    const reason = `the model generator failed (exit 1):\n${"Traceback line\n".repeat(20)}`;
    const raw = JSON.stringify({ result: "did-not-run", exit_code: 2, reason });
    const line = sectionText(alert({ job: "failure", report: report(raw) }), 1);
    assert.match(line, /: `the model generator failed \(exit 1\):`\. There is no result/);
    assert.doesNotMatch(line, /Traceback/);

    const long = JSON.stringify({ result: "did-not-run", exit_code: 2, reason: "x".repeat(900) });
    assert.match(sectionText(alert({ job: "failure", report: report(long) }), 1), /x{300}…`/);
  });

  it("keeps a reason from pinging, linking or formatting", () => {
    const raw = JSON.stringify({
      result: "did-not-run",
      exit_code: 2,
      reason: "<!channel> @here <https://evil.test|click> `code` *bold*",
    });
    const line = sectionText(alert({ job: "failure", report: report(raw) }), 1);
    assert.doesNotMatch(line, /<!channel>|<https:\/\/evil/);
    assert.match(line, /&lt;!channel&gt; @​here &lt;https:\/\/evil\.test\|click&gt;/);
    assert.doesNotMatch(line, /`code`/);
  });

  for (const [job, words] of [
    ["failure", "failed"],
    ["cancelled", "was cancelled"],
  ] as const) {
    it(`alerts when the drift job ${words} before the comparison wrote a result`, () => {
      const payload = alert({ job, report: report("") });
      assert.equal(payload.blocks[0]?.type, "header");
      assert.equal(
        sectionText(payload, 1),
        `:x: *The comparison did not run* (the drift job ${words}): the drift job stopped before ` +
          "the comparison wrote a result. There is no result, which is not a clean one. Read " +
          "the log and run the workflow again.",
      );
      assert.equal(sectionText(payload, 2), OWNER_LINE);
    });
  }

  it("alerts when the job failed after the comparison passed, showing both", () => {
    const payload = alert({ job: "failure", report: report(example("pass")) });
    assert.match(payload.text, /did not complete .*: the drift job failed after the/);
    assert.equal(
      sectionText(payload, 1),
      ":white_check_mark: permit/api/models.py matches the API schema apart from " +
        "allowlisted differences.\n:x: *The drift job then failed*, so the run is " +
        "not clean. The run's log says why.",
    );
  });

  it("alerts when the result cannot be read", () => {
    const payload = alert({ job: "failure", report: report("{not json") });
    assert.equal(
      sectionText(payload, 1),
      ":x: *The comparison's result could not be read* (the drift job failed): it is not " +
        "JSON. There is no result, which is not a clean one. Read the log and run the " +
        "workflow again.",
    );
  });

  it("alerts a manual run that did not pass, as a scheduled one", () => {
    const message = buildDriftMessage(
      run({ scheduled: false, job: "failure", report: report(example("fail")) }),
    );
    assert.equal(message?.level, "alert");
  });

  it("links a guide heading that CONTRIBUTING.md has", () => {
    const contributing = readFileSync(join(REPO_ROOT, "CONTRIBUTING.md"), "utf8");
    // GitHub's anchor: lower case, punctuation other than - and _ dropped, spaces as -.
    const anchors = [...contributing.matchAll(/^#+ (.+)$/gm)].map((match) =>
      (match[1] ?? "")
        .trim()
        .toLowerCase()
        .replaceAll(/[^\w\- ]/g, "")
        .replaceAll(" ", "-"),
    );
    assert.ok(anchors.includes(GUIDE_ANCHOR), `CONTRIBUTING.md has no #${GUIDE_ANCHOR}`);
  });
});

describe("main", () => {
  it("posts nothing, and says so, for a scheduled run that passed", async () => {
    const { io, recorded } = recordingIo(SCHEDULED);
    assert.equal(await main(io), 0);
    assert.deepEqual(recorded.calls, []);
    assert.deepEqual(recorded.lines, [
      "The scheduled comparison ran and passed, so nothing is posted.",
    ]);
  });

  it("posts the alert for a scheduled run whose job failed before it compared", async () => {
    const { io, recorded } = recordingIo({
      ...SCHEDULED,
      DRIFT_RESULT: "failure",
      DRIFT_REPORT: "",
    });
    assert.equal(await main(io), 0);
    assert.equal(recorded.calls[0]?.url, WEBHOOK);
    const [payload] = posted(recorded);
    assert.equal(payload?.blocks[0]?.type, "header");
    assert.deepEqual(recorded.lines, ["Posted the schema drift alert to Slack."]);
  });

  it("posts the pass of a manual run", async () => {
    const { io, recorded } = recordingIo(MANUAL);
    assert.equal(await main(io), 0);
    assert.equal(posted(recorded).length, 1);
    assert.deepEqual(recorded.lines, ["Posted the schema drift pass to Slack."]);
  });

  it("fails the step when Slack refuses the post", async () => {
    const { io, recorded } = recordingIo({ ...SCHEDULED, DRIFT_RESULT: "failure" }, [
      new Response("invalid_payload", { status: 400 }),
    ]);
    assert.equal(await main(io), 1);
    assert.equal(recorded.calls.length, 1);
    assert.match(recorded.lines.join("\n"), /::error title=Slack post failed::Slack answered 400/);
  });

  it("fails the step when the webhook is not a Slack one", async () => {
    const { io, recorded } = recordingIo({
      ...SCHEDULED,
      DRIFT_RESULT: "failure",
      PERMITIO_RND_SLACK_WEBHOOK_URL: "https://example.test/hook",
    });
    assert.equal(await main(io), 1);
    assert.deepEqual(recorded.calls, []);
  });

  it("fails the step on a job result the runner never gives", async () => {
    const { io, recorded } = recordingIo({ ...SCHEDULED, DRIFT_RESULT: "neutral" });
    assert.equal(await main(io), 2);
    assert.deepEqual(recorded.calls, []);
  });
});
