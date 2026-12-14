// Announces a release to the R&D channel once PyPI has it: the notify job of
// .github/workflows/python-sdk-publish.yml runs `node .github/scripts/release-slack.ts`
// after the publish job, and posts through slack.ts. The message gives the version, the
// release's name and link, the PyPI link, and whether it is the Latest release from main
// or a security release from a maintenance branch such as release/3.x.
//
// Input, through the environment:
// - SLACK_WEBHOOK_URL: the R&D channel's incoming webhook,
//   https://hooks.slack.com/services/... When it is not set the release is not
//   announced, with a warning, and the step passes.
// - RELEASE_TAG, RELEASE_NAME (empty when the release has none) and RELEASE_URL, from the
//   release event; RELEASE_PRERELEASE, `true` or `false`.
// - RELEASE_BRANCH: the branch the release is from, which the branch-check job wrote.
// - LATEST_TAG: the tag of the repository's Latest release; empty when it could not be read.
// - GITHUB_SERVER_URL, GITHUB_REPOSITORY, GITHUB_RUN_ID, GITHUB_SHA and GITHUB_REF_NAME
//   come from the runner.
//
// Exit codes: 0 posted, or no webhook (a warning); 1 Slack did not take the message, or
// SLACK_WEBHOOK_URL is not a Slack webhook; 2 an input is missing or invalid. The job runs
// after PyPI took the release, so none of these can stop it.

import {
  codeSpan,
  contextBlock,
  type Env,
  escapeMrkdwn,
  InputError,
  type Io,
  matching,
  processIo,
  required,
  type RunContext,
  runContext,
  runStep,
  section,
  type SlackPayload,
} from "./slack.ts";

export const SECRET_NAME = "SLACK_WEBHOOK_URL";
const MAIN = "main";
const PYPI_PROJECT = "https://pypi.org/project/permit";

export interface Release {
  readonly context: RunContext;
  readonly tag: string;
  /** The tag without its `v`: the version PyPI publishes. */
  readonly version: string;
  readonly major: string;
  readonly name: string;
  readonly url: string;
  readonly branch: string;
  readonly prerelease: boolean;
  /** Whether it is the repository's Latest release; null when that could not be read. */
  readonly latest: boolean | null;
}

/** Which release it is: the Latest one from main, or one from a maintenance branch. */
function kind(release: Release): string {
  if (release.branch !== MAIN) {
    return (
      `a ${escapeMrkdwn(release.major)}.x security release, from ` +
      codeSpan(release.branch)
    );
  }
  if (release.latest === true) {
    return `the Latest release, from ${codeSpan(MAIN)}`;
  }
  if (release.prerelease) {
    return `a pre-release, from ${codeSpan(MAIN)}`;
  }
  if (release.latest === null) {
    return `a release from ${codeSpan(MAIN)}; whether it is Latest could not be read`;
  }
  return `a release from ${codeSpan(MAIN)} that is not marked Latest`;
}

export function buildReleasePayload(release: Release): SlackPayload {
  const version = escapeMrkdwn(release.version);
  const name = escapeMrkdwn(release.name === "" ? release.tag : release.name, 150);
  const pypi = `${PYPI_PROJECT}/${release.version}/`;
  const what = kind(release);
  return {
    text: `:rocket: permit ${version} is on PyPI: ${what}.`,
    blocks: [
      section(`:rocket: *permit ${version} is on PyPI*: ${what}.`),
      {
        type: "section",
        fields: [
          { type: "mrkdwn", text: `*Release*\n<${release.url}|${name}>` },
          { type: "mrkdwn", text: `*PyPI*\n<${pypi}|permit ${version}>` },
        ],
      },
      contextBlock(release.context),
    ],
    unfurl_links: false,
    unfurl_media: false,
  };
}

// A release tag as the build job accepts it (TAG_VERSION in check_release_version.py):
// vX.Y.Z, then optionally aN, bN or rcN, .postN and .devN, with no leading zero.
const NUMBER = "(?:0|[1-9][0-9]*)";
const TAG = new RegExp(
  String.raw`^v(?<major>${NUMBER})\.${NUMBER}\.${NUMBER}` +
    String.raw`(?:(?:a|b|rc)${NUMBER})?(?:\.post${NUMBER})?(?:\.dev${NUMBER})?$`,
);

function readBoolean(env: Env, name: string): boolean {
  const value = required(env, name);
  if (value !== "true" && value !== "false") {
    throw new InputError(`${name} is "${value}", not true or false.`);
  }
  return value === "true";
}

export function readRelease(env: Env): Release {
  const branch = matching(env, "RELEASE_BRANCH", /^[\w./-]+$/);
  // The run's ref is the tag; the message names the branch the release is from.
  const context = { ...runContext(env), branch };
  const tag = required(env, "RELEASE_TAG");
  const major = TAG.exec(tag)?.groups?.["major"];
  if (major === undefined) {
    throw new InputError(`RELEASE_TAG is "${tag}", not a release tag such as v4.0.1.`);
  }
  const url = required(env, "RELEASE_URL");
  if (!url.startsWith(`${context.repoUrl}/releases/`)) {
    throw new InputError(`RELEASE_URL is not a release of ${context.repo}.`);
  }
  const latestTag = env["LATEST_TAG"] ?? "";
  return {
    context,
    tag,
    version: tag.slice(1),
    major,
    name: env["RELEASE_NAME"] ?? "",
    url,
    branch,
    prerelease: readBoolean(env, "RELEASE_PRERELEASE"),
    latest: latestTag === "" ? null : latestTag === tag,
  };
}

/** Builds the announcement and posts it. Returns the exit code. */
export async function main(io: Io): Promise<number> {
  return runStep(io, async () => ({
    payload: buildReleasePayload(readRelease(io.env)),
    what: "the release announcement",
    secretName: SECRET_NAME,
    notConfigured:
      `${SECRET_NAME} is not set on this repository, so the release was not announced. ` +
      "Add the secret to announce releases.",
  }));
}

if (import.meta.main) {
  process.exitCode = await main(processIo());
}
