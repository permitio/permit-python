// Tests for release-slack.ts: `node --test .github/scripts/release-slack.test.ts`.
import assert from "node:assert/strict";
import { describe, it } from "node:test";

import { buildReleasePayload, main, readRelease } from "./release-slack.ts";
import { InputError } from "./slack.ts";
import { posted, recordingIo, RUNNER_ENV, WEBHOOK } from "./slack-testing.ts";

const RELEASE_URL = "https://github.com/permitio/permit-python/releases/tag/v4.1.0";

const ENV = {
  ...RUNNER_ENV,
  GITHUB_REF_NAME: "v4.1.0",
  SLACK_WEBHOOK_URL: WEBHOOK,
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

describe("main", () => {
  it("posts the announcement to SLACK_WEBHOOK_URL", async () => {
    const { io, recorded } = recordingIo({
      ...ENV,
      SECURITY_SLACK_WEBHOOK_URL: "https://hooks.slack.com/services/T000/B000/security",
    });
    assert.equal(await main(io), 0);
    assert.equal(recorded.calls.length, 1);
    assert.equal(recorded.calls[0]?.url, WEBHOOK);
    assert.ok(posted(recorded)[0]?.text.startsWith(":rocket: permit 4.1.0 is on PyPI"));
    assert.deepEqual(recorded.lines, ["Posted the release announcement to Slack."]);
  });

  it("warns and passes without a webhook", async () => {
    const { io, recorded } = recordingIo({ ...ENV, SLACK_WEBHOOK_URL: "" });
    assert.equal(await main(io), 0);
    assert.equal(recorded.calls.length, 0);
    assert.match(
      recorded.lines[0] ?? "",
      /^::warning title=Slack not configured::SLACK_WEBHOOK_URL is not set/,
    );
  });

  it("fails when Slack refuses the post", async () => {
    const { io } = recordingIo(ENV, [new Response("channel_not_found", { status: 404 })]);
    assert.equal(await main(io), 1);
  });

  it("exits 2 on a tag it cannot read, posting nothing", async () => {
    const { io, recorded } = recordingIo({ ...ENV, RELEASE_TAG: "latest" });
    assert.equal(await main(io), 2);
    assert.equal(recorded.calls.length, 0);
  });
});
