// Tests for slack.ts: `node --test .github/scripts/slack.test.ts`.
import assert from "node:assert/strict";
import { describe, it } from "node:test";

import { posted, recordingIo, RUNNER_ENV, WEBHOOK } from "./slack-testing.ts";
import {
  codeSpan,
  escapeMrkdwn,
  fitLines,
  header,
  InputError,
  parseWebhookUrl,
  postToSlack,
  runContext,
  runStep,
  SLACK_MAX_RETRY_AFTER_MS,
  type SlackPayload,
  SlackPostError,
  UPSTREAM_REPOSITORY,
} from "./slack.ts";

const PAYLOAD: SlackPayload = {
  text: "hello",
  blocks: [],
  unfurl_links: false,
  unfurl_media: false,
};

function post(answers: readonly (Response | Error)[]) {
  const { io, recorded } = recordingIo({}, answers);
  const posting = postToSlack(new URL(WEBHOOK), PAYLOAD, {
    fetch: io.fetch,
    sleep: io.sleep,
    secretName: "THE_SECRET",
  });
  return { posting, recorded };
}

describe("escapeMrkdwn", () => {
  it("keeps untrusted text from pinging, linking or formatting", () => {
    assert.equal(
      escapeMrkdwn("<!channel> @here <https://x|y> a & b *bold* _it_ ~s~ `c`"),
      "&lt;!channel&gt; @\u200Bhere &lt;https://x|y&gt; a &amp; b \u2217bold\u2217 " +
        "\uFF3Fit\uFF3F \uFF5Es\uFF5E \u2019c\u2019",
    );
  });

  it("keeps the text on one line and drops invisible characters", () => {
    assert.equal(escapeMrkdwn("a\nb\r\n\tc\u2028d\u202Ee\u200Bf"), "a b c def");
  });

  it("cuts the text before escaping it", () => {
    assert.equal(escapeMrkdwn("&&&&", 2), "&amp;&amp;…");
  });
});

describe("codeSpan", () => {
  it("keeps the span closed and the name as it is spelled", () => {
    assert.equal(codeSpan("typing_extensions`<b>"), "`typing_extensions\u2019&lt;b&gt;`");
  });
});

describe("header", () => {
  it("keeps the plain text on one line and within Slack's 150 characters", () => {
    const block = header(`a\nb ${"x".repeat(300)}`);
    assert.ok(block.type === "header");
    const { text } = block.text;
    assert.ok(text.startsWith("a b x"));
    assert.equal([...text].length, 150);
    assert.ok(text.endsWith("…"));
  });
});

describe("fitLines", () => {
  it("says how many lines it left out", () => {
    assert.equal(fitLines(["a", "b", "c"], 2), "a\nb\n…and 1 more.");
    assert.equal(fitLines(["a", "b"], 2), "a\nb");
  });

  it("keeps a section within Slack's limit", () => {
    const text = fitLines(
      Array.from({ length: 10 }, () => "x".repeat(1000)),
      10,
    );
    assert.ok(text.length < 3000);
    assert.ok(text.endsWith("…and 8 more."));
  });
});

describe("parseWebhookUrl", () => {
  it("takes a Slack incoming webhook", () => {
    assert.equal(parseWebhookUrl(WEBHOOK)?.href, WEBHOOK);
  });

  for (const raw of [
    "http://hooks.slack.com/services/T000/B000/x",
    "https://hooks.slack.com.evil.example/services/T000/B000/x",
    "https://evil.example/services/T000/B000/x",
    "https://user:pass@hooks.slack.com/services/T000/B000/x",
    "https://hooks.slack.com:8443/services/T000/B000/x",
    "https://hooks.slack.com/workflows/T000/x",
    "hooks.slack.com/services/T000/B000/x",
    "not a url",
  ]) {
    it(`refuses ${raw}`, () => {
      assert.equal(parseWebhookUrl(raw), null);
    });
  }
});

describe("postToSlack", () => {
  it("posts the payload as JSON, refusing redirects", async () => {
    const { posting, recorded } = post([new Response("ok")]);
    await posting;
    const [call] = recorded.calls;
    assert.equal(call?.url, WEBHOOK);
    assert.equal(call?.init.method, "POST");
    assert.equal(call?.init.redirect, "error");
    assert.deepEqual(posted(recorded), [PAYLOAD]);
  });

  it("fails at once on a 4xx, naming the secret and Slack's code", async () => {
    const { posting, recorded } = post([new Response("invalid_token", { status: 403 })]);
    await assert.rejects(posting, {
      name: "SlackPostError",
      message: "Slack answered 403 (invalid_token). Check the THE_SECRET secret.",
    });
    assert.equal(recorded.calls.length, 1);
  });

  it("does not repeat a body that is not one of Slack's codes", async () => {
    const { posting } = post([new Response(`<html>${WEBHOOK}</html>`, { status: 404 })]);
    await assert.rejects(posting, (error: unknown) => {
      assert.ok(error instanceof SlackPostError);
      assert.ok(!error.message.includes("hooks.slack.com"));
      return true;
    });
  });

  it("tries a 5xx three times, waiting 2 s then 4 s", async () => {
    const { posting, recorded } = post([new Response("", { status: 503 })]);
    await assert.rejects(posting, { message: "Slack answered 503, after 3 attempts." });
    assert.equal(recorded.calls.length, 3);
    assert.deepEqual(recorded.sleeps, [2000, 4000]);
  });

  it("waits as long as a 429 asks, up to its cap", async () => {
    const { posting, recorded } = post([
      new Response("", { status: 429, headers: { "retry-after": "5" } }),
      new Response("", { status: 429, headers: { "retry-after": "999" } }),
      new Response("ok"),
    ]);
    await posting;
    assert.deepEqual(recorded.sleeps, [5000, SLACK_MAX_RETRY_AFTER_MS]);
  });

  it("tries a network error again, naming only the error's name and code", async () => {
    const failure = new TypeError(`fetch failed for ${WEBHOOK}`, {
      cause: { code: "ECONNRESET" },
    });
    const { posting, recorded } = post([failure]);
    await assert.rejects(posting, {
      message: "the request to Slack failed: TypeError (ECONNRESET), after 3 attempts.",
    });
    assert.equal(recorded.calls.length, 3);
  });

  it("says when Slack did not answer in time", async () => {
    const timeout = new DOMException("timed out", "TimeoutError");
    await post([timeout, new Response("ok")]).posting;
    await assert.rejects(post([timeout]).posting, {
      message: "Slack did not answer within 10 s, after 3 attempts.",
    });
  });
});

describe("runContext", () => {
  it("links the commit and the run", () => {
    assert.deepEqual(runContext(RUNNER_ENV), {
      repo: "permitio/permit-python",
      branch: "main",
      sha: RUNNER_ENV.GITHUB_SHA,
      repoUrl: "https://github.com/permitio/permit-python",
      runUrl: "https://github.com/permitio/permit-python/actions/runs/42",
      commitUrl: `https://github.com/permitio/permit-python/commit/${RUNNER_ENV.GITHUB_SHA}`,
    });
  });

  for (const [name, value] of [
    ["GITHUB_SERVER_URL", "http://github.com"],
    ["GITHUB_REPOSITORY", "permitio/permit-python/../x"],
    ["GITHUB_RUN_ID", "42; rm"],
    ["GITHUB_SHA", "HEAD"],
    ["GITHUB_REF_NAME", ""],
  ] as const) {
    it(`refuses ${name}=${JSON.stringify(value)}`, () => {
      assert.throws(() => runContext({ ...RUNNER_ENV, [name]: value }), InputError);
    });
  }
});

describe("runStep", () => {
  const message = {
    payload: PAYLOAD,
    what: "the test message",
    secretName: "THE_SECRET",
    notConfigured: "THE_SECRET is not set.",
  };

  it("posts the message to the secret's webhook", async () => {
    const { io, recorded } = recordingIo({ THE_SECRET: ` ${WEBHOOK} ` });
    assert.equal(await runStep(io, async () => message), 0);
    assert.equal(recorded.calls.length, 1);
    assert.deepEqual(recorded.lines, ["Posted the test message to Slack."]);
  });

  for (const [what, env] of [
    ["a fork's run", { GITHUB_REPOSITORY: "someone/permit-python", GITHUB_EVENT_NAME: "schedule" }],
    [
      "a pull request's run",
      { GITHUB_REPOSITORY: UPSTREAM_REPOSITORY, GITHUB_EVENT_NAME: "pull_request" },
    ],
  ] as const) {
    it(`skips the post with a notice on ${what} without a webhook`, async () => {
      const { io, recorded } = recordingIo(env);
      assert.equal(await runStep(io, async () => message), 0);
      assert.deepEqual(recorded.lines, [
        "::notice title=Slack not configured::THE_SECRET is not set.",
      ]);
      assert.equal(recorded.calls.length, 0);
    });
  }

  for (const event of ["schedule", "workflow_dispatch", "release", ""]) {
    const name = event === "" ? "unnamed" : event;
    it(`fails without a webhook on the upstream repository's ${name} run`, async () => {
      const { io, recorded } = recordingIo({
        GITHUB_REPOSITORY: UPSTREAM_REPOSITORY,
        GITHUB_EVENT_NAME: event,
        THE_SECRET: " ",
      });
      assert.equal(await runStep(io, async () => message), 1);
      assert.deepEqual(recorded.lines, [
        "::error title=Slack not configured::THE_SECRET is not set.",
      ]);
      assert.equal(recorded.calls.length, 0);
    });
  }

  it("fails on a webhook that is not Slack's, without printing it", async () => {
    const elsewhere = "https://evil.example/services/T000/B000/planted";
    const { io, recorded } = recordingIo({ THE_SECRET: elsewhere });
    assert.equal(await runStep(io, async () => message), 1);
    assert.equal(recorded.calls.length, 0);
    assert.ok(!recorded.lines.join("\n").includes("evil.example"));
    assert.match(recorded.lines[0] ?? "", /^::error title=Slack post failed::THE_SECRET is not/);
  });

  it("fails when Slack refuses the post, without printing the webhook", async () => {
    const { io, recorded } = recordingIo({ THE_SECRET: WEBHOOK }, [
      new Response("no_service", { status: 404 }),
    ]);
    assert.equal(await runStep(io, async () => message), 1);
    assert.deepEqual(recorded.lines, [
      "::error title=Slack post failed::Slack answered 404 (no_service). " +
        "Check the THE_SECRET secret.",
    ]);
  });

  it("exits 2 on an input it cannot use", async () => {
    const { io, recorded } = recordingIo({ THE_SECRET: WEBHOOK });
    const status = await runStep(io, async () => {
      throw new InputError("X is not set.\nsecond line");
    });
    assert.equal(status, 2);
    assert.deepEqual(recorded.lines, [
      "::error title=Slack message not built::X is not set.%0Asecond line",
    ]);
    assert.equal(recorded.calls.length, 0);
  });

  it("logs why there is nothing to post, and posts nothing", async () => {
    const { io, recorded } = recordingIo({ THE_SECRET: WEBHOOK });
    assert.equal(await runStep(io, async () => ({ nothing: "Nothing found." })), 0);
    assert.deepEqual(recorded.lines, ["Nothing found."]);
    assert.equal(recorded.calls.length, 0);
  });
});
