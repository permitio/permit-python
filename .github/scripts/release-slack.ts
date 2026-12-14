// Posts a release's outcome to the R&D channel: the notify job of
// .github/workflows/python-sdk-publish.yml runs `node .github/scripts/release-slack.ts`
// once every other job has ended, whatever their results, and posts through slack.ts.
// - When every job passed, PyPI has the release, and the announcement gives the version,
//   the release's name and link, the PyPI link, and whether it is the Latest release from
//   main or a security release from a maintenance branch such as release/3.x.
// - Otherwise the release failed, and the alert names the version, links the release and
//   the run, and marks each job that failed, was cancelled or did not run with :x:.
//
// Input, through the environment:
// - SLACK_WEBHOOK_URL: the R&D channel's incoming webhook,
//   https://hooks.slack.com/services/... When it is not set, slack.ts's runStep fails the
//   step on the upstream repository, and skips the post with a notice on a fork.
// - BRANCH_CHECK_RESULT, TESTS_RESULT, BUILD_RESULT, SCAN_RESULT and PUBLISH_RESULT: the
//   result of each job before this one.
// - RELEASE_TAG, RELEASE_NAME (empty when the release has none) and RELEASE_URL, from the
//   release event; RELEASE_PRERELEASE, `true` or `false`.
// - RELEASE_BRANCH: the branch the release is from, which the branch-check job wrote;
//   empty when that job failed.
// - LATEST_TAG: the tag of the repository's Latest release; empty when it could not be read.
// - GITHUB_SERVER_URL, GITHUB_REPOSITORY, GITHUB_RUN_ID, GITHUB_SHA, GITHUB_REF_NAME and
//   GITHUB_EVENT_NAME come from the runner.
//
// Exit codes: 0 posted, or no webhook on a fork (a notice); 1 Slack did not take the
// message, SLACK_WEBHOOK_URL is not a Slack webhook, or it is not set on the upstream
// repository; 2 an input is missing or invalid. On 1 or 2 the workflow's next step posts
// that the release workflow failed, without this script. No job needs the notify job, so
// none of these can stop the release.

import {
  codeSpan,
  contextBlock,
  type Env,
  escapeMrkdwn,
  header,
  InputError,
  type Io,
  type JobResult,
  jobResult,
  matching,
  type Message,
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

/** The jobs before notify in python-sdk-publish.yml, in order, as the run's page names them. */
export const RELEASE_JOBS = [
  { variable: "BRANCH_CHECK_RESULT", name: "Tagged commit is on its release branch" },
  { variable: "TESTS_RESULT", name: "Tests" },
  { variable: "BUILD_RESULT", name: "Build distribution" },
  { variable: "SCAN_RESULT", name: "Security Gate" },
  { variable: "PUBLISH_RESULT", name: "Publish to PyPI" },
] as const;

export interface JobOutcome {
  readonly name: string;
  readonly result: JobResult;
}

/** What a job that did not pass did, by its result. */
const NOT_PASSED: Readonly<Record<Exclude<JobResult, "success">, string>> = {
  failure: "failed",
  cancelled: "was cancelled",
  skipped: "did not run",
};

/** A release whose run did not pass: what the alert can say even when its inputs are odd. */
export interface FailedRelease {
  readonly context: RunContext;
  readonly tag: string;
  readonly name: string;
  readonly url: string;
}

/** The version a tag names, or the tag itself when it is not a release tag. */
function versionOf(tag: string): string {
  return TAG.test(tag) ? tag.slice(1) : tag;
}

/**
 * The alert for a release that did not reach PyPI, or did not finish: a header naming the
 * version, the jobs that failed or were cancelled, and each job's result, :x: for every one
 * that did not pass.
 */
export function buildFailurePayload(
  release: FailedRelease,
  jobs: readonly JobOutcome[],
): SlackPayload {
  const version = escapeMrkdwn(versionOf(release.tag));
  const stopped = jobs.flatMap((job) =>
    job.result === "failure" || job.result === "cancelled"
      ? [`${job.name} ${NOT_PASSED[job.result]}`]
      : [],
  );
  const why = stopped.length === 0 ? "No job ran" : stopped.join("; ");
  const lines = jobs.map((job) =>
    job.result === "success"
      ? `:white_check_mark: ${job.name}`
      : `:x: ${job.name} ${NOT_PASSED[job.result]}`,
  );
  const name = escapeMrkdwn(release.name === "" ? release.tag : release.name, 150);
  return {
    text: `:x: Release failed: permit ${version}. ${why}.`,
    blocks: [
      header(`:x: Release failed: permit ${versionOf(release.tag)}`),
      section(`*permit ${version} was not released*: ${why}. The run's log says why.`),
      {
        type: "section",
        fields: [
          { type: "mrkdwn", text: `*Release*\n<${release.url}|${name}>` },
          { type: "mrkdwn", text: `*Jobs*\n${lines.join("\n")}` },
        ],
      },
      contextBlock(release.context),
    ],
    unfurl_links: false,
    unfurl_media: false,
  };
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

/** The release's tag, name and link, which the event gives whether or not the run passed. */
export function readFailedRelease(env: Env): FailedRelease {
  const context = runContext(env);
  const url = required(env, "RELEASE_URL");
  if (!url.startsWith(`${context.repoUrl}/releases/`)) {
    throw new InputError(`RELEASE_URL is not a release of ${context.repo}.`);
  }
  return { context, tag: required(env, "RELEASE_TAG"), name: env["RELEASE_NAME"] ?? "", url };
}

export function readRelease(env: Env): Release {
  const branch = matching(env, "RELEASE_BRANCH", /^[\w./-]+$/);
  const { context: run, tag, name, url } = readFailedRelease(env);
  // The run's ref is the tag; the message names the branch the release is from.
  const context = { ...run, branch };
  const major = TAG.exec(tag)?.groups?.["major"];
  if (major === undefined) {
    throw new InputError(`RELEASE_TAG is "${tag}", not a release tag such as v4.0.1.`);
  }
  const latestTag = env["LATEST_TAG"] ?? "";
  return {
    context,
    tag,
    version: tag.slice(1),
    major,
    name,
    url,
    branch,
    prerelease: readBoolean(env, "RELEASE_PRERELEASE"),
    latest: latestTag === "" ? null : latestTag === tag,
  };
}

export function readJobs(env: Env): JobOutcome[] {
  return RELEASE_JOBS.map((job) => ({ name: job.name, result: jobResult(env, job.variable) }));
}

/** The announcement when every job passed; the alert that the release failed otherwise. */
export function buildMessage(env: Env): Message {
  const jobs = readJobs(env);
  const common = {
    secretName: SECRET_NAME,
    notConfigured:
      `${SECRET_NAME} is not set on this repository, so the release's outcome was not ` +
      "posted. Add the secret to post it.",
  };
  if (jobs.every((job) => job.result === "success")) {
    return {
      ...common,
      payload: buildReleasePayload(readRelease(env)),
      what: "the release announcement",
    };
  }
  return {
    ...common,
    payload: buildFailurePayload(readFailedRelease(env), jobs),
    what: "that the release failed",
  };
}

/** Builds the announcement or the alert and posts it. Returns the exit code. */
export async function main(io: Io): Promise<number> {
  return runStep(io, async () => buildMessage(io.env));
}

if (import.meta.main) {
  process.exitCode = await main(processIo());
}
