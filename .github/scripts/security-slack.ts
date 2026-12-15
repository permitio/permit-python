// Posts the Slack messages of the Security workflow (.github/workflows/security.yml) to
// the security channel, through slack.ts. `node .github/scripts/security-slack.ts`.
//
// SLACK_NOTICE picks the message:
// - weekly: the weekly or manual run's results, as an alert, a notice or nothing.
//   - An alert for a HIGH or CRITICAL advisory, a verified secret, or any part of the run
//     that failed, was cancelled or did not run: the audit, a scanner report, pip-audit,
//     the exception list, TruffleHog, gitleaks, its upload to code scanning, the
//     Dependabot count, or the start of the release/3.x scan. Each such part is marked
//     :x: with what happened. When no scan produced a result, the alert says the run
//     failed.
//   - A notice for anything else found: advisories below HIGH, gitleaks findings to
//     review, and advisories the exception list accepts.
//   - Nothing only when every part ran and found nothing.
//   Either message carries the dependency audit's findings (packages, advisory counts,
//   worst severity, the fix), the scanner reports that could not be read, the exception
//   list's problems and accepted advisories, the trees pip-audit did not fully check,
//   TruffleHog's and gitleaks' results, the release/3.x scan's start, the open Dependabot
//   pull requests, and the repository, branch, commit and run.
// - verified-secrets: where each secret TruffleHog verified is (detector, file, line,
//   commit, never the secret). The public log leaves that out, so Slack is the only
//   place it goes.
//
// Input, through the environment:
// - SLACK_NOTICE: weekly or verified-secrets.
// - PERMITIO_SECURITY_ALERTS_SLACK_WEBHOOK_URL: the incoming webhook,
//   https://hooks.slack.com/services/... When it is not set, slack.ts's runStep fails the
//   step on a run of the upstream repository, and skips the post with a notice on a fork's.
// - GITHUB_SERVER_URL, GITHUB_REPOSITORY, GITHUB_RUN_ID, GITHUB_SHA, GITHUB_REF_NAME and
//   GITHUB_EVENT_NAME come from the runner.
// - weekly: AUDIT_SUMMARY, the file `format_audit.py --json` wrote from the audit job's
//   reports (missing when there were none to read); AUDIT_DOWNLOAD and AUDIT_SUMMARISE,
//   how the notify job's steps that download and summarise those reports ended;
//   AUDIT_RESULT, GITLEAKS_RESULT and TRUFFLEHOG_RESULT, each job's result;
//   GITLEAKS_FINDINGS, the gitleaks job's finding count; TRUFFLEHOG_VERIFIED, how many
//   secrets the trufflehog job verified; TRUFFLEHOG_LOCATIONS_POST, how its post of where
//   they are ended (empty when the job did not get that far); RELEASE_3X_RESULT, the
//   release-3x job's result, on a run that has that job; and DEPENDABOT_OPEN and
//   DEPENDABOT_OLDEST_DAYS, the open Dependabot pull requests and the oldest one's age in
//   days (dependabot-queue.sh). A count is empty when its job or step stopped before it
//   counted.
// - verified-secrets: LOCATIONS_FILE, which trufflehog-verified.sh writes.
//
// Exit codes: 0 posted, nothing to post, or no webhook on a fork (a notice); 1 Slack did
// not take the message, PERMITIO_SECURITY_ALERTS_SLACK_WEBHOOK_URL is not a Slack webhook,
// or it is not set on the upstream repository; 2 an input is missing or invalid. On 1 or 2, for the
// weekly message the notify job's last step posts that the run failed, without this
// script; for where the verified secrets are, the weekly message says that post failed.

import { readFile } from "node:fs/promises";

import {
  type Block,
  codeSpan,
  contextBlock,
  ended,
  type Env,
  escapeMrkdwn,
  fitLines,
  header,
  InputError,
  type Io,
  type JobResult,
  jobResult,
  type Message,
  optionalCount,
  plural,
  processIo,
  required,
  type RunContext,
  runContext,
  runStep,
  section,
  type SlackPayload,
} from "./slack.ts";

export const SECRET_NAME = "PERMITIO_SECURITY_ALERTS_SLACK_WEBHOOK_URL";
const MAX_PACKAGE_LINES = 10;
const MAX_LIST_LINES = 10;
// A Dependabot pull request older than this many days is overdue.
const DEPENDABOT_OVERDUE_DAYS = 7;

// format_audit.py's severities, worst first.
const SEVERITIES = ["CRITICAL", "HIGH", "MEDIUM", "LOW", "UNKNOWN"] as const;
export type Severity = (typeof SEVERITIES)[number];

const FIX_ACTIONS = ["raise-floor", "add-requirement", "upgrade", "none"] as const;
type FixAction = (typeof FIX_ACTIONS)[number];

// What `format_audit.py --json` writes, as render_json() there describes it.
export interface Finding {
  readonly id: string;
  readonly package: string;
  readonly installed: string;
  readonly severity: Severity;
  readonly fixed: string | null;
  /** HIGH or CRITICAL with a fix: the audit gate fails on it. */
  readonly blocking: boolean;
}

export interface PackageSummary {
  readonly package: string;
  readonly installed: readonly string[];
  readonly advisories: number;
  /** How many of its advisories are HIGH or CRITICAL. */
  readonly severe: number;
  readonly worst: Severity;
  /** How many of its advisories have no fix. */
  readonly unfixed: number;
  readonly fix: { readonly action: FixAction; readonly version: string | null };
}

export interface AcceptedAdvisory {
  readonly id: string;
  readonly package: string;
  readonly installed: string;
  readonly python: string;
  readonly severity: Severity;
  readonly ticket: string;
  readonly expires: string;
  readonly reason: string;
}

export interface AuditSummary {
  readonly findings: readonly Finding[];
  readonly packages: readonly PackageSummary[];
  /** The scanner reports that could not be read. */
  readonly errors: readonly string[];
  /** The trees pip-audit did not fully check. */
  readonly pipAuditIncomplete: readonly string[];
  readonly accepted: readonly AcceptedAdvisory[];
  readonly exceptionProblems: readonly string[];
}

export type AuditReport =
  | { readonly state: "missing" }
  | { readonly state: "unreadable"; readonly reason: string }
  | { readonly state: "read"; readonly summary: AuditSummary };

export interface WeeklyRun {
  readonly context: RunContext;
  readonly audit: {
    readonly result: JobResult;
    /** How the notify job's download of the audit's reports ended. */
    readonly download: JobResult;
    /** How the notify job's summary of those reports (format_audit.py --json) ended. */
    readonly summarise: JobResult;
    readonly report: AuditReport;
  };
  readonly gitleaks: { readonly result: JobResult; readonly findings: number | null };
  readonly trufflehog: {
    readonly result: JobResult;
    /** How many secrets the scan verified; null when it did not count them. */
    readonly verified: number | null;
    /** How the post of where they are ended; null when the job did not get that far. */
    readonly locationsPost: JobResult | null;
  };
  /** The release-3x job's result; null on a run that has no such job. */
  readonly release3x: JobResult | null;
  /** Open Dependabot pull requests, and the oldest one's age; null when not counted. */
  readonly dependabot: { readonly open: number | null; readonly oldestDays: number | null };
}

// ---------------------------------------------------------------------------
// The audit summary

type Json = Readonly<Record<string, unknown>>;

function object(value: unknown, what: string): Json {
  if (typeof value !== "object" || value === null || Array.isArray(value)) {
    throw new InputError(`${what} is not a JSON object.`);
  }
  return value as Json;
}

function list(value: Json, key: string, what: string): readonly unknown[] {
  const item = value[key];
  if (!Array.isArray(item)) {
    throw new InputError(`${what} has no list ${key}.`);
  }
  return item;
}

function string(value: Json, key: string, what: string): string {
  const item = value[key];
  if (typeof item !== "string") {
    throw new InputError(`${what} has no text ${key}.`);
  }
  return item;
}

function stringOrNull(value: Json, key: string, what: string): string | null {
  return value[key] === null ? null : string(value, key, what);
}

function strings(value: Json, key: string, what: string): string[] {
  const items = list(value, key, what);
  if (!items.every((item) => typeof item === "string")) {
    throw new InputError(`${what} has a ${key} that is not all text.`);
  }
  return items as string[];
}

function count(value: Json, key: string, what: string): number {
  const item = value[key];
  if (typeof item !== "number" || !Number.isInteger(item) || item < 0) {
    throw new InputError(`${what} has no count ${key}.`);
  }
  return item;
}

function severity(value: Json, key: string, what: string): Severity {
  const item = value[key];
  const found = SEVERITIES.find((known) => known === item);
  if (found === undefined) {
    throw new InputError(`${what} has no severity ${key}.`);
  }
  return found;
}

function parseFinding(value: unknown, index: number): Finding {
  const what = `findings[${index}]`;
  const item = object(value, what);
  if (typeof item["blocking"] !== "boolean") {
    throw new InputError(`${what} has no true or false blocking.`);
  }
  return {
    id: string(item, "id", what),
    package: string(item, "package", what),
    installed: string(item, "installed", what),
    severity: severity(item, "severity", what),
    fixed: stringOrNull(item, "fixed", what),
    blocking: item["blocking"],
  };
}

function parsePackage(value: unknown, index: number): PackageSummary {
  const what = `packages[${index}]`;
  const item = object(value, what);
  const fix = object(item["fix"], `${what}.fix`);
  const action = FIX_ACTIONS.find((known) => known === fix["action"]);
  if (action === undefined) {
    throw new InputError(`${what}.fix has no action.`);
  }
  return {
    package: string(item, "package", what),
    installed: strings(item, "installed", what),
    advisories: count(item, "advisories", what),
    severe: count(item, "severe", what),
    worst: severity(item, "worst", what),
    unfixed: count(item, "unfixed", what),
    fix: { action, version: stringOrNull(fix, "version", `${what}.fix`) },
  };
}

function parseAccepted(value: unknown, index: number): AcceptedAdvisory {
  const what = `accepted[${index}]`;
  const item = object(value, what);
  return {
    id: string(item, "id", what),
    package: string(item, "package", what),
    installed: string(item, "installed", what),
    python: string(item, "python", what),
    severity: severity(item, "severity", what),
    ticket: string(item, "ticket", what),
    expires: string(item, "expires", what),
    reason: string(item, "reason", what),
  };
}

/** The summary `format_audit.py --json` writes; an InputError says what does not fit. */
export function parseAuditSummary(value: unknown): AuditSummary {
  const summary = object(value, "The audit summary");
  const what = "The audit summary";
  return {
    findings: list(summary, "findings", what).map(parseFinding),
    packages: list(summary, "packages", what).map(parsePackage),
    errors: strings(summary, "errors", what),
    pipAuditIncomplete: strings(summary, "pip_audit_incomplete", what),
    accepted: list(summary, "accepted", what).map(parseAccepted),
    exceptionProblems: strings(summary, "exception_problems", what),
  };
}

function isMissing(error: unknown): boolean {
  return typeof error === "object" && error !== null && "code" in error && error.code === "ENOENT";
}

/** The audit summary at `path`: missing when the workflow wrote none. */
export async function readAuditReport(path: string): Promise<AuditReport> {
  let raw: string;
  try {
    raw = await readFile(path, "utf8");
  } catch (error) {
    if (isMissing(error)) {
      return { state: "missing" };
    }
    throw error;
  }
  try {
    return { state: "read", summary: parseAuditSummary(JSON.parse(raw)) };
  } catch (error) {
    if (error instanceof SyntaxError) {
      return { state: "unreadable", reason: "it is not JSON" };
    }
    if (error instanceof InputError) {
      return { state: "unreadable", reason: error.message };
    }
    throw error;
  }
}

// ---------------------------------------------------------------------------
// What the run found

const isSevere = (value: Severity) => value === "CRITICAL" || value === "HIGH";

/** Whether the audit's own report says why its job did not succeed. */
function auditFailureExplained(summary: AuditSummary): boolean {
  return (
    summary.findings.some((finding) => finding.blocking) ||
    summary.errors.length > 0 ||
    summary.exceptionProblems.length > 0
  );
}

/** Whether TruffleHog's result can be trusted: a count from a scan that finished. */
function trufflehogScanned(trufflehog: WeeklyRun["trufflehog"]): boolean {
  const { result, verified } = trufflehog;
  return verified !== null && (result === "success" || verified > 0);
}

/**
 * Whether any scan produced a result to report: the audit's summary, gitleaks' count or
 * TruffleHog's. When none did, the message says the run failed.
 */
export function anyScanned(run: WeeklyRun): boolean {
  return (
    run.audit.report.state === "read" ||
    run.gitleaks.findings !== null ||
    trufflehogScanned(run.trufflehog)
  );
}

/**
 * What the run found: the phrases that make it an alert, and those that make a notice.
 * Every part that failed, was cancelled or did not run is an alert.
 */
export function assess(run: WeeklyRun): { alerts: string[]; notices: string[] } {
  const alerts: string[] = [];
  const notices: string[] = [];
  const { report, result } = run.audit;
  if (report.state === "missing") {
    alerts.push("a dependency audit that left no report");
  } else if (report.state === "unreadable") {
    alerts.push("a dependency audit summary that could not be read");
  } else {
    const { summary } = report;
    const severe = summary.findings.filter((finding) => isSevere(finding.severity)).length;
    if (severe > 0) {
      alerts.push(plural(severe, "HIGH/CRITICAL advisory", "HIGH/CRITICAL advisories"));
    } else if (summary.findings.length > 0) {
      notices.push(
        `${plural(summary.findings.length, "advisory", "advisories")}, none HIGH/CRITICAL`,
      );
    }
    if (summary.errors.length > 0) {
      alerts.push(
        plural(
          summary.errors.length,
          "scanner report that could not be read",
          "scanner reports that could not be read",
        ),
      );
    }
    if (summary.pipAuditIncomplete.length > 0) {
      alerts.push(`pip-audit did not fully check ${plural(
        summary.pipAuditIncomplete.length,
        "tree",
        "trees",
      )}`);
    }
    if (summary.exceptionProblems.length > 0) {
      alerts.push(
        plural(
          summary.exceptionProblems.length,
          "problem with the exception list, which fails the audit",
          "problems with the exception list, which fail the audit",
        ),
      );
    }
    if (result !== "success" && !auditFailureExplained(summary)) {
      alerts.push(`a dependency audit job that ${ended(result)}`);
    }
    if (summary.accepted.length > 0) {
      notices.push(
        plural(
          summary.accepted.length,
          "advisory the exception list accepts",
          "advisories the exception list accepts",
        ),
      );
    }
  }

  const verified = run.trufflehog.verified ?? 0;
  if (verified > 0) {
    alerts.push(plural(verified, "verified secret", "verified secrets"));
  } else if (!trufflehogScanned(run.trufflehog)) {
    alerts.push("a TruffleHog scan that did not complete");
  }

  const gitleaks = run.gitleaks.findings;
  if (gitleaks === null) {
    alerts.push("a gitleaks scan that did not complete");
  } else if (run.gitleaks.result !== "success") {
    alerts.push("a gitleaks upload to code scanning that did not finish");
  }
  if (gitleaks !== null && gitleaks > 0) {
    notices.push(`${plural(gitleaks, "gitleaks finding", "gitleaks findings")} to review`);
  }

  if (run.dependabot.open === null) {
    alerts.push("a Dependabot queue that was not counted");
  }

  if (run.release3x === "failure" || run.release3x === "cancelled") {
    alerts.push("a release/3.x scan that did not start");
  }
  return { alerts, notices };
}

// ---------------------------------------------------------------------------
// The weekly message

/** What happened to a history scan that gave no usable count, by its job's result. */
const NOT_SCANNED: Readonly<Record<JobResult, string>> = {
  success: "The job passed but gave no count, so its result is unknown.",
  failure: "Did not complete, so the history was not fully scanned.",
  cancelled: "Cancelled, so the history was not fully scanned.",
  skipped: "Did not run, so the history was not scanned.",
};

function auditHeadline(summary: AuditSummary): string {
  const total = summary.findings.length;
  const severe = summary.findings.filter((finding) => isSevere(finding.severity));
  const fixable = severe.filter((finding) => finding.blocking).length;
  const unfixable = severe.length - fixable;
  const advisories = plural(total, "advisory", "advisories");
  if (severe.length > 0) {
    if (unfixable === 0) {
      return `:rotating_light: *${fixable} fixable HIGH/CRITICAL* of ${advisories}.`;
    }
    if (fixable === 0) {
      return (
        `:rotating_light: *${severe.length} HIGH/CRITICAL* of ${advisories}, with no fix ` +
        "available yet."
      );
    }
    return (
      `:rotating_light: *${severe.length} HIGH/CRITICAL* of ${advisories}: ${fixable} ` +
      `fixable, ${unfixable} with no fix available yet.`
    );
  }
  if (total > 0) {
    return `:large_orange_diamond: ${advisories}, none HIGH/CRITICAL.`;
  }
  if (summary.exceptionProblems.length > 0) {
    return ":x: No advisory blocks, but the audit fails until the exception list is fixed.";
  }
  if (summary.accepted.length > 0) {
    return ":white_check_mark: Nothing blocks: the exception list accepts every advisory found.";
  }
  if (summary.errors.length > 0) {
    return ":warning: No advisory in the reports that could be read.";
  }
  return (
    ":white_check_mark: No known advisory in the newest or the lowest versions " +
    "pyproject.toml allows."
  );
}

/** Why there is no audit summary, from the audit job's result and the notify job's steps. */
function missingReportLine(audit: WeeklyRun["audit"]): string {
  if (audit.download !== "success") {
    return audit.result === "success"
      ? ":x: No report: the audit's reports could not be downloaded. The run's log says why."
      : `:x: No report: the audit job ${ended(audit.result)} and left no reports. The run's ` +
          "log says why.";
  }
  if (audit.summarise !== "success") {
    return (
      `:x: No report: format_audit.py did not summarise the audit's reports (the step ` +
      `${ended(audit.summarise)}). The run's log says why.`
    );
  }
  return ":x: No report: the summary was not written. The run's log says why.";
}

function auditField(audit: WeeklyRun["audit"]): string {
  const { report, result } = audit;
  if (report.state === "missing") {
    return `${missingReportLine(audit)} A quiet run is not evidence of a clean tree.`;
  }
  if (report.state === "unreadable") {
    return `:x: Its summary could not be read: ${escapeMrkdwn(report.reason, 200)}`;
  }
  const { summary } = report;
  const lines = [auditHeadline(summary)];
  if (summary.errors.length > 0) {
    lines.push(
      `:x: ${plural(summary.errors.length, "scanner report", "scanner reports")} ` +
        "could not be read, so the trees were not fully scanned.",
    );
  }
  if (result !== "success" && !auditFailureExplained(summary)) {
    lines.push(
      `:x: The job ${ended(result)}, and its report says nothing that fails it; the run's ` +
        "log says why.",
    );
  }
  if (summary.pipAuditIncomplete.length > 0) {
    const trees = summary.pipAuditIncomplete.map((tree) => escapeMrkdwn(tree)).join(", ");
    lines.push(
      `:x: pip-audit did not fully check ${trees}, so an advisory only pip-audit ` +
        "reports could be missing. The run's log says why.",
    );
  }
  return lines.join("\n");
}

function trufflehogField(trufflehog: WeeklyRun["trufflehog"]): string {
  const verified = trufflehog.verified ?? 0;
  if (verified > 0) {
    const secrets =
      `:rotating_light: ${plural(verified, "secret", "secrets")} in the history still ` +
      `${verified === 1 ? "works" : "work"}. Revoke each one where it was issued.`;
    const post = trufflehog.locationsPost;
    if (post === "success") {
      return `${secrets} Where each one is was posted before this message.`;
    }
    return (
      `${secrets}\n:x: Where each one is was not posted: that step ` +
      `${post === null ? "did not run" : ended(post)}. Run ` +
      "`LOCATIONS_FILE=/dev/stdout .github/scripts/trufflehog-verified.sh` in a clone to see it."
    );
  }
  if (trufflehogScanned(trufflehog)) {
    return ":white_check_mark: No verified secret in the history.";
  }
  return `:x: ${NOT_SCANNED[trufflehog.result]} The run's log says why.`;
}

/**
 * The scan step sets the finding count; only the upload to code scanning runs after it,
 * so a job that failed with a count is an upload that did not finish.
 */
function gitleaksField(gitleaks: WeeklyRun["gitleaks"]): string {
  const { result, findings: found } = gitleaks;
  if (found === null) {
    return `:x: ${NOT_SCANNED[result]} The run's log says why.`;
  }
  if (result !== "success") {
    const what = found === 0 ? "No finding" : plural(found, "finding", "findings");
    return (
      `:x: ${what} in the history, but the upload to code scanning did not ` +
      `finish (the job ${ended(result)}), so its alerts are not up to date.`
    );
  }
  return found === 0
    ? ":white_check_mark: No finding in the history."
    : `:mag: ${plural(found, "finding", "findings")} in code scanning to review.`;
}

function dependabotField(dependabot: WeeklyRun["dependabot"]): string {
  const { open, oldestDays } = dependabot;
  if (open === null) {
    return ":x: Not counted: dependabot-queue.sh failed. The run's log says why.";
  }
  if (open === 0) {
    return ":white_check_mark: No open pull request.";
  }
  const queue = plural(open, "open pull request", "open pull requests");
  let age = "";
  if (oldestDays === 0) {
    age = ", the oldest less than a day old";
  } else if (oldestDays !== null) {
    age = `, the oldest ${plural(oldestDays, "day", "days")} old`;
  }
  const overdue = oldestDays !== null && oldestDays > DEPENDABOT_OVERDUE_DAYS;
  return `${overdue ? ":warning:" : ":inbox_tray:"} ${queue}${age}.`;
}

function release3xField(result: JobResult): string {
  switch (result) {
    case "success": {
      return ":white_check_mark: Started. That run posts its own results.";
    }
    case "failure": {
      return ":x: Not started, so release/3.x was not scanned. The run's log says why.";
    }
    case "cancelled": {
      return ":x: Cancelled, so release/3.x was not scanned.";
    }
    case "skipped": {
      return ":warning: Skipped.";
    }
  }
}

function fixText(pkg: PackageSummary): string {
  const { action, version } = pkg.fix;
  if (action === "none" || version === null) {
    return "no fix available";
  }
  const unfixed =
    pkg.unfixed > 0
      ? ` (${plural(pkg.unfixed, "advisory", "advisories")} with no fix available)`
      : "";
  switch (action) {
    case "upgrade": {
      return `upgrade to ${codeSpan(version)}${unfixed}`;
    }
    case "raise-floor": {
      return `raise its floor in pyproject.toml to ${codeSpan(version)}${unfixed}`;
    }
    case "add-requirement": {
      return `add ${codeSpan(`${pkg.package}>=${version}`)} to [project].dependencies${unfixed}`;
    }
  }
}

/** One line per package: its versions, advisory count, worst severity and fix. */
function packageLine(pkg: PackageSummary): string {
  const installed = pkg.installed.map((version) => escapeMrkdwn(version)).join(", ");
  return (
    `• ${codeSpan(pkg.package)} ${installed} — ` +
    `${plural(pkg.advisories, "advisory", "advisories")} (${pkg.worst} worst) — ${fixText(pkg)}`
  );
}

/** The sections that list the audit's packages, unreadable reports and exception list. */
function auditSections(summary: AuditSummary): Block[] {
  const blocks: Block[] = [];
  if (summary.packages.length > 0) {
    // Only the packages with a HIGH/CRITICAL advisory, when there are any: they are what
    // to fix first, and a long list would hide them.
    const severe = summary.packages.filter((pkg) => pkg.severe > 0);
    const shown = severe.length > 0 ? severe : summary.packages;
    const title =
      severe.length > 0
        ? "*Packages with a HIGH/CRITICAL advisory*"
        : "*Packages with an advisory*";
    blocks.push(section(`${title}\n${fitLines(shown.map(packageLine), MAX_PACKAGE_LINES)}`));
  }
  if (summary.errors.length > 0) {
    const lines = summary.errors.map((error) => `• ${escapeMrkdwn(error, 300)}`);
    blocks.push(
      section(`*Scanner reports that could not be read*\n${fitLines(lines, MAX_LIST_LINES)}`),
    );
  }
  const exceptionLines = [
    ...summary.exceptionProblems.map((problem) => `:x: ${escapeMrkdwn(problem, 400)}`),
    ...summary.accepted.map(
      (entry) =>
        `• Accepted until ${escapeMrkdwn(entry.expires)} (${escapeMrkdwn(entry.ticket)}): ` +
        `${codeSpan(entry.package)} ${escapeMrkdwn(entry.installed)} ${escapeMrkdwn(entry.id)} ` +
        `(${entry.severity}) on Python ${escapeMrkdwn(entry.python)}. ` +
        escapeMrkdwn(entry.reason, 200),
    ),
  ];
  if (exceptionLines.length > 0) {
    blocks.push(
      section(
        `*Exception list* (${codeSpan(".github/scripts/audit_exceptions.json")})\n` +
          fitLines(exceptionLines, MAX_LIST_LINES),
      ),
    );
  }
  return blocks;
}

export type Level = "alert" | "notice";

/**
 * The weekly message: an alert, a notice, or null when every part ran and found nothing.
 * The alert opens with a header, :rotating_light: and "Security alert"; the notice with a
 * line, :information_source: and "Security notice". When no scan produced a result, the
 * alert's header says the scan failed.
 */
export function buildWeeklyMessage(
  run: WeeklyRun,
): { readonly level: Level; readonly payload: SlackPayload } | null {
  const { alerts, notices } = assess(run);
  if (alerts.length === 0 && notices.length === 0) {
    return null;
  }
  const isAlert = alerts.length > 0;
  const failed = !anyScanned(run);
  const summary = [...alerts, ...notices].join("; ");
  const scanned = `${run.context.repo} (${run.context.branch})`;
  const scannedMrkdwn = `${escapeMrkdwn(run.context.repo)} (${escapeMrkdwn(run.context.branch)})`;
  let opening: Block[];
  let text: string;
  if (failed) {
    opening = [
      header(`:rotating_light: Security alert: the weekly security scan of ${scanned} failed`),
      section(
        `*<${run.context.runUrl}|The run> failed: no scan produced a result*, so nothing is ` +
          `known about the dependencies or the history this week: ${summary}.`,
      ),
    ];
    text =
      `:rotating_light: Security alert: the weekly security scan of ${scannedMrkdwn} ` +
      `failed: ${summary}.`;
  } else if (isAlert) {
    opening = [
      header(`:rotating_light: Security alert: ${scanned}`),
      section(`*Weekly security scan*: ${summary}.`),
    ];
    text = `:rotating_light: Security alert: weekly security scan of ${scannedMrkdwn}: ${summary}.`;
  } else {
    opening = [
      section(
        `:information_source: *Security notice: weekly security scan of ${scannedMrkdwn}*: ` +
          `${summary}.`,
      ),
    ];
    text =
      `:information_source: Security notice: weekly security scan of ${scannedMrkdwn}: ` +
      `${summary}.`;
  }
  const fields = [
    `*Dependency audit*\n${auditField(run.audit)}`,
    `*TruffleHog (verified secrets)*\n${trufflehogField(run.trufflehog)}`,
    `*gitleaks (whole history)*\n${gitleaksField(run.gitleaks)}`,
    `*Dependabot queue*\n${dependabotField(run.dependabot)}`,
  ];
  // A run of release/3.x's own copy skips the job that starts it.
  if (run.release3x !== null && run.release3x !== "skipped") {
    fields.push(`*release/3.x scan*\n${release3xField(run.release3x)}`);
  }
  const { report } = run.audit;
  const blocks: Block[] = [
    ...opening,
    { type: "section", fields: fields.map((text) => ({ type: "mrkdwn", text })) },
    ...(report.state === "read" ? auditSections(report.summary) : []),
    contextBlock(run.context),
  ];
  return {
    level: isAlert ? "alert" : "notice",
    payload: {
      text,
      blocks,
      unfurl_links: false,
      unfurl_media: false,
    },
  };
}

// ---------------------------------------------------------------------------
// The verified secrets

export function buildVerifiedSecretsPayload(
  context: RunContext,
  locations: readonly string[],
): SlackPayload {
  const scanned = `${context.repo} (${context.branch})`;
  const secrets = plural(locations.length, "secret that still works", "secrets that still work");
  // A location line names its detector, file, line and commit; a file name is untrusted.
  const lines = locations.map((line) => `• ${codeSpan(line.replace(/^•\s*/, ""), 300)}`);
  return {
    text:
      `:rotating_light: Security alert: TruffleHog verified ${secrets} in ` +
      `${escapeMrkdwn(context.repo)} (${escapeMrkdwn(context.branch)}). Revoke each one ` +
      "where it was issued.",
    blocks: [
      header(`:rotating_light: Security alert: verified secrets in ${scanned}`),
      section(
        `*TruffleHog verified ${secrets}.* Revoke each one where it was issued: removing ` +
          "it from the code does not, as it stays in the history.",
      ),
      section(fitLines(lines, 20)),
      contextBlock(context),
    ],
    unfurl_links: false,
    unfurl_media: false,
  };
}

// ---------------------------------------------------------------------------
// The step

async function weeklyRun(env: Env, context: RunContext): Promise<WeeklyRun> {
  const release3x =
    env["RELEASE_3X_RESULT"] === undefined ? null : jobResult(env, "RELEASE_3X_RESULT");
  return {
    context,
    audit: {
      result: jobResult(env, "AUDIT_RESULT"),
      download: jobResult(env, "AUDIT_DOWNLOAD"),
      summarise: jobResult(env, "AUDIT_SUMMARISE"),
      report: await readAuditReport(required(env, "AUDIT_SUMMARY")),
    },
    gitleaks: {
      result: jobResult(env, "GITLEAKS_RESULT"),
      findings: optionalCount(env, "GITLEAKS_FINDINGS"),
    },
    trufflehog: {
      result: jobResult(env, "TRUFFLEHOG_RESULT"),
      verified: optionalCount(env, "TRUFFLEHOG_VERIFIED"),
      locationsPost:
        (env["TRUFFLEHOG_LOCATIONS_POST"] ?? "") === ""
          ? null
          : jobResult(env, "TRUFFLEHOG_LOCATIONS_POST"),
    },
    release3x,
    dependabot: {
      open: optionalCount(env, "DEPENDABOT_OPEN"),
      oldestDays: optionalCount(env, "DEPENDABOT_OLDEST_DAYS"),
    },
  };
}

async function readLocations(path: string): Promise<string[]> {
  try {
    const content = await readFile(path, "utf8");
    return content.split("\n").filter((line) => line.trim() !== "");
  } catch (error) {
    if (isMissing(error)) {
      return [];
    }
    throw error;
  }
}

const NOTICES = ["weekly", "verified-secrets"] as const;

async function build(env: Env): Promise<Message | { readonly nothing: string }> {
  const notice = NOTICES.find((known) => known === env["SLACK_NOTICE"]);
  if (notice === undefined) {
    throw new InputError(`SLACK_NOTICE is not one of ${NOTICES.join(", ")}.`);
  }
  const context = runContext(env);
  if (notice === "weekly") {
    const message = buildWeeklyMessage(await weeklyRun(env, context));
    if (message === null) {
      return { nothing: "The weekly scan found nothing, so nothing is posted." };
    }
    return {
      payload: message.payload,
      what: `the weekly security ${message.level}`,
      secretName: SECRET_NAME,
      notConfigured:
        `${SECRET_NAME} is not set for this repository, so the weekly security scan's ` +
        "results were not posted. Share the organization secret with the repository to post them.",
    };
  }
  const locations = await readLocations(required(env, "LOCATIONS_FILE"));
  if (locations.length === 0) {
    return { nothing: "The scan wrote no location of a verified secret, so nothing is posted." };
  }
  return {
    payload: buildVerifiedSecretsPayload(context, locations),
    what: "where the verified secrets are",
    secretName: SECRET_NAME,
    notConfigured:
      `${SECRET_NAME} is not set, so where each verified secret is was not posted. Run ` +
      "LOCATIONS_FILE=/dev/stdout .github/scripts/trufflehog-verified.sh in a clone to see it.",
  };
}

/** Builds the message SLACK_NOTICE names and posts it. Returns the exit code. */
export async function main(io: Io): Promise<number> {
  return runStep(io, () => build(io.env));
}

if (import.meta.main) {
  process.exitCode = await main(processIo());
}
