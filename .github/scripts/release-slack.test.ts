// Tests for release-slack.ts: `node --test .github/scripts/release-slack.test.ts`.
import assert from "node:assert/strict";
import { describe, it } from "node:test";

import {
  buildFailurePayload,
  buildReleasePayload,
  main,
  readFailedRelease,
  readRelease,
  RELEASE_JOBS,
} from "./release-slack.ts";
import { type Block, InputError, type SlackPayload } from "./slack.ts";
import { posted, recordingIo, RUNNER_ENV, WEBHOOK } from "./slack-testing.ts";

const RELEASE_URL = "https://github.com/permitio/permit-python/releases/tag/v4.1.0";

const PASSED = {
  BRANCH_CHECK_RESULT: "success",
  TESTS_RESULT: "success",
  BUILD_RESULT: "success",
  SCAN_RESULT: "success",
  PUBLISH_RESULT: "success",
};

const ENV = {
  ...RUNNER_ENV,
  ...PASSED,
  GITHUB_REF_NAME: "v4.1.0",
  GITHUB_EVENT_NAME: "release",
  PERMITIO_RND_SLACK_WEBHOOK_URL: WEBHOOK,
  RELEASE_TAG: "v4.1.0",
  RELEASE_NAME: "permit 4.1.0",
  RELEASE_URL,
  RELEASE_BRANCH: "main",
  RELEASE_PRERELEASE: "false",
  LATEST_TAG: "v4.1.0",
};

function announcement(env: Readonly<Record<string, string>>): string {
  const payload = buildReleasePayload(readRelease(env));
  return payload.text;
}

function blockTexts(payload: SlackPayload): string[] {
  return payload.blocks.flatMap((block: Block) => {
    switch (block.type) {
      case "header":
        return [block.text.text];
      case "context":
        return block.elements.map((element) => element.text);
      case "section":
        return "fields" in block ? block.fields.map((field) => field.text) : [block.text.text];
    }
  });
}

const RUN_LINK = "<https://github.com/permitio/permit-python/actions/runs/42|View the run>";

describe("buildReleasePayload", () => {
  it("gives the version, the release, PyPI, and that it is Latest", () => {
    const payload = buildReleasePayload(readRelease(ENV));
    assert.equal(
      payload.text,
      ":rocket: permit 4.1.0 is on PyPI: the Latest release, from `main`.",
    );
    assert.deepEqual(payload.blocks.slice(0, 2), [
      {
        type: "section",
        text: {
          type: "mrkdwn",
          text: ":rocket: *permit 4.1.0 is on PyPI*: the Latest release, from `main`.",
        },
      },
      {
        type: "section",
        fields: [
          { type: "mrkdwn", text: `*Release*\n<${RELEASE_URL}|permit 4.1.0>` },
          {
            type: "mrkdwn",
            text: "*PyPI*\n<https://pypi.org/project/permit/4.1.0/|permit 4.1.0>",
          },
        ],
      },
    ]);
    const context = payload.blocks[2];
    assert.ok(context?.type === "context");
    assert.ok(context.elements[0]?.text.startsWith("Branch `main` · Commit <"));
    assert.equal(payload.unfurl_links, false);
  });

  it("names a release from release/3.x a 3.x security release", () => {
    assert.equal(
      announcement({
        ...ENV,
        RELEASE_TAG: "v3.0.4",
        RELEASE_URL: RELEASE_URL.replace("v4.1.0", "v3.0.4"),
        RELEASE_BRANCH: "release/3.x",
      }),
      ":rocket: permit 3.0.4 is on PyPI: a 3.x security release, from `release/3.x`.",
    );
  });

  for (const [what, changes, kind] of [
    [
      "a pre-release",
      { RELEASE_PRERELEASE: "true", LATEST_TAG: "v4.0.0" },
      "a pre-release, from `main`",
    ],
    [
      "a release not marked Latest",
      { LATEST_TAG: "v4.2.0" },
      "a release from `main` that is not marked Latest",
    ],
    [
      "a release whose Latest could not be read",
      { LATEST_TAG: "" },
      "a release from `main`; whether it is Latest could not be read",
    ],
  ] as const) {
    it(`says when it is ${what}`, () => {
      assert.equal(
        announcement({ ...ENV, ...changes }),
        `:rocket: permit 4.1.0 is on PyPI: ${kind}.`,
      );
    });
  }

  for (const [name, link] of [
    ["", `*Release*\n<${RELEASE_URL}|v4.1.0>`],
    ["<!here> *4.1*", `*Release*\n<${RELEASE_URL}|&lt;!here&gt; \u22174.1\u2217>`],
  ] as const) {
    it(`links the release named ${JSON.stringify(name)}`, () => {
      const payload = buildReleasePayload(readRelease({ ...ENV, RELEASE_NAME: name }));
      const fields = payload.blocks[1];
      assert.ok(fields?.type === "section" && "fields" in fields);
      assert.equal(fields.fields[0]?.text, link);
    });
  }
});

describe("readRelease", () => {
  for (const [name, value] of [
    ["RELEASE_TAG", "4.1.0"],
    ["RELEASE_TAG", "v4.1"],
    ["RELEASE_TAG", "v4.1.0-beta"],
    ["RELEASE_TAG", "v4.01.0"],
    ["RELEASE_TAG", "v4.1.0rc01"],
    ["RELEASE_URL", "https://evil.example/permitio/permit-python/releases/tag/v4.1.0"],
    ["RELEASE_URL", "https://github.com/other/permit-python/releases/tag/v4.1.0"],
    ["RELEASE_BRANCH", ""],
    ["RELEASE_BRANCH", "main; rm"],
    ["RELEASE_PRERELEASE", "yes"],
  ] as const) {
    it(`refuses ${name}=${JSON.stringify(value)}`, () => {
      assert.throws(() => readRelease({ ...ENV, [name]: value }), InputError);
    });
  }

  it("takes pre-release and post-release tags", () => {
    for (const tag of ["v4.1.0rc1", "v4.1.0.post1", "v4.1.0a2.dev3"]) {
      assert.equal(readRelease({ ...ENV, RELEASE_TAG: tag }).version, tag.slice(1));
    }
  });
});

describe("buildFailurePayload", () => {
  const jobs = (results: readonly string[]) =>
    RELEASE_JOBS.map((job, index) => ({
      name: job.name,
      result: (results[index] ?? "success") as "success" | "failure" | "cancelled" | "skipped",
    }));

  it("names the version, the job that failed, and marks each job that did not pass", () => {
    const payload = buildFailurePayload(
      readFailedRelease(ENV),
      jobs(["success", "success", "success", "failure", "skipped"]),
    );
    assert.deepEqual(blockTexts(payload), [
      ":x: Release failed: permit 4.1.0",
      "*permit 4.1.0 was not released*: Security Gate failed. The run's log says why.",
      `*Release*\n<${RELEASE_URL}|permit 4.1.0>`,
      "*Jobs*\n" +
        ":white_check_mark: Tagged commit is on its release branch\n" +
        ":white_check_mark: Tests\n" +
        ":white_check_mark: Build distribution\n" +
        ":x: Security Gate failed\n" +
        ":x: Publish to PyPI did not run",
      "Branch `v4.1.0` · Commit " +
        `<https://github.com/permitio/permit-python/commit/${RUNNER_ENV.GITHUB_SHA}|0123456> · ` +
        RUN_LINK,
    ]);
    assert.equal(payload.text, ":x: Release failed: permit 4.1.0. Security Gate failed.");
  });

  it("names every job that failed or was cancelled", () => {
    const payload = buildFailurePayload(
      readFailedRelease(ENV),
      jobs(["failure", "cancelled", "skipped", "skipped", "skipped"]),
    );
    assert.equal(
      payload.text,
      ":x: Release failed: permit 4.1.0. Tagged commit is on its release branch failed; " +
        "Tests was cancelled.",
    );
  });

  it("says no job ran when each was skipped", () => {
    const payload = buildFailurePayload(
      readFailedRelease(ENV),
      jobs(["skipped", "skipped", "skipped", "skipped", "skipped"]),
    );
    assert.equal(payload.text, ":x: Release failed: permit 4.1.0. No job ran.");
  });

  it("shows a tag that is not a release tag as it is, inert", () => {
    const payload = buildFailurePayload(
      readFailedRelease({ ...ENV, RELEASE_TAG: "<!here> *v9*", RELEASE_NAME: "" }),
      jobs(["success", "success", "failure"]),
    );
    assert.equal(blockTexts(payload)[0], ":x: Release failed: permit <!here> *v9*");
    assert.equal(
      payload.text,
      ":x: Release failed: permit &lt;!here&gt; ∗v9∗. Build distribution failed.",
    );
    assert.equal(
      blockTexts(payload)[2],
      `*Release*\n<${RELEASE_URL}|&lt;!here&gt; ∗v9∗>`,
    );
  });
});

describe("main", () => {
  it("posts the announcement to PERMITIO_RND_SLACK_WEBHOOK_URL", async () => {
    const { io, recorded } = recordingIo({
      ...ENV,
      PERMITIO_SECURITY_ALERTS_SLACK_WEBHOOK_URL:
        "https://hooks.slack.com/services/T000/B000/security",
    });
    assert.equal(await main(io), 0);
    assert.equal(recorded.calls.length, 1);
    assert.equal(recorded.calls[0]?.url, WEBHOOK);
    assert.ok(posted(recorded)[0]?.text.startsWith(":rocket: permit 4.1.0 is on PyPI"));
    assert.deepEqual(recorded.lines, ["Posted the release announcement to Slack."]);
  });

  for (const job of RELEASE_JOBS) {
    for (const result of ["failure", "cancelled"] as const) {
      it(`posts that the release failed when ${job.name} ended ${result}`, async () => {
        const { io, recorded } = recordingIo({ ...ENV, [job.variable]: result });
        assert.equal(await main(io), 0);
        const [payload] = posted(recorded);
        assert.ok(payload !== undefined);
        assert.ok(payload.text.startsWith(":x: Release failed: permit 4.1.0. "), payload.text);
        assert.equal(payload.blocks[0]?.type, "header");
        assert.ok(blockTexts(payload).some((text) => text.includes(RUN_LINK)));
        assert.ok(
          blockTexts(payload).some((text) =>
            text.split("\n").some((line) => line.startsWith(`:x: ${job.name} `)),
          ),
        );
        assert.deepEqual(recorded.lines, ["Posted that the release failed to Slack."]);
      });
    }
  }

  it("posts that the release failed when the branch check wrote no branch", async () => {
    const { io, recorded } = recordingIo({
      ...ENV,
      BRANCH_CHECK_RESULT: "failure",
      BUILD_RESULT: "skipped",
      SCAN_RESULT: "skipped",
      PUBLISH_RESULT: "skipped",
      RELEASE_BRANCH: "",
      LATEST_TAG: "",
    });
    assert.equal(await main(io), 0);
    assert.ok(posted(recorded)[0]?.text.startsWith(":x: Release failed: permit 4.1.0."));
  });

  it("posts that the release failed on a tag the build refused", async () => {
    const { io, recorded } = recordingIo({
      ...ENV,
      RELEASE_TAG: "latest",
      BUILD_RESULT: "failure",
      SCAN_RESULT: "skipped",
      PUBLISH_RESULT: "skipped",
    });
    assert.equal(await main(io), 0);
    assert.ok(posted(recorded)[0]?.text.startsWith(":x: Release failed: permit latest."));
  });

  it("fails without a webhook on a release of the upstream repository", async () => {
    const { io, recorded } = recordingIo({ ...ENV, PERMITIO_RND_SLACK_WEBHOOK_URL: "" });
    assert.equal(await main(io), 1);
    assert.equal(recorded.calls.length, 0);
    assert.match(
      recorded.lines[0] ?? "",
      /^::error title=Slack not configured::PERMITIO_RND_SLACK_WEBHOOK_URL is not set/,
    );
  });

  it("skips the post with a notice without a webhook on a fork", async () => {
    const { io, recorded } = recordingIo({
      ...ENV,
      GITHUB_REPOSITORY: "someone/permit-python",
      RELEASE_URL: "https://github.com/someone/permit-python/releases/tag/v4.1.0",
      PERMITIO_RND_SLACK_WEBHOOK_URL: "",
    });
    assert.equal(await main(io), 0);
    assert.equal(recorded.calls.length, 0);
    assert.match(
      recorded.lines[0] ?? "",
      /^::notice title=Slack not configured::PERMITIO_RND_SLACK_WEBHOOK_URL is not set/,
    );
  });

  it("fails when Slack refuses the post", async () => {
    const { io } = recordingIo(ENV, [new Response("channel_not_found", { status: 404 })]);
    assert.equal(await main(io), 1);
  });

  it("fails when Slack refuses the alert that the release failed", async () => {
    const { io } = recordingIo({ ...ENV, PUBLISH_RESULT: "failure" }, [
      new Response("invalid_blocks", { status: 400 }),
    ]);
    assert.equal(await main(io), 1);
  });

  it("exits 2 on a tag it cannot read, posting nothing", async () => {
    const { io, recorded } = recordingIo({ ...ENV, RELEASE_TAG: "latest" });
    assert.equal(await main(io), 2);
    assert.equal(recorded.calls.length, 0);
  });

  for (const [name, value] of [
    ["PUBLISH_RESULT", ""],
    ["SCAN_RESULT", "neutral"],
    ["RELEASE_URL", "https://evil.example/releases/v4.1.0"],
  ] as const) {
    it(`exits 2 on ${name}=${JSON.stringify(value)}, posting nothing`, async () => {
      const { io, recorded } = recordingIo({ ...ENV, PUBLISH_RESULT: "failure", [name]: value });
      assert.equal(await main(io), 2);
      assert.equal(recorded.calls.length, 0);
    });
  }
});
