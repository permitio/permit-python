// Tests for security-slack.ts: `node --test .github/scripts/security-slack.test.ts`.
// testdata/security-slack holds the audit summaries format_audit.py --json writes for an
// alert and a notice; test_format_audit.py checks that it still writes them.
import assert from "node:assert/strict";
import { mkdtemp, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { describe, it } from "node:test";

import {
  type AuditReport,
  type AuditSummary,
  buildVerifiedSecretsPayload,
  buildWeeklyMessage,
  main,
  type PackageSummary,
  readAuditReport,
  type WeeklyRun,
} from "./security-slack.ts";
import { type Block, runContext, type SlackPayload } from "./slack.ts";
import { posted, recordingIo, RUNNER_ENV, WEBHOOK } from "./slack-testing.ts";

const TESTDATA = join(import.meta.dirname, "testdata", "security-slack");
const ALERT_SUMMARY = join(TESTDATA, "alert", "audit-summary.json");
const NOTICE_SUMMARY = join(TESTDATA, "notice", "audit-summary.json");
const CONTEXT = runContext(RUNNER_ENV);

const CLEAN: AuditSummary = {
  findings: [],
  packages: [],
  errors: [],
  pipAuditIncomplete: [],
  accepted: [],
  exceptionProblems: [],
};

async function summaryOf(path: string): Promise<AuditSummary> {
  const report = await readAuditReport(path);
  assert.equal(report.state, "read");
  return report.summary;
}

type Audit = WeeklyRun["audit"];

/** The audit part of a run: its job and the notify job's steps passed, with `changes`. */
function audit(changes: Partial<Audit> = {}): Audit {
  return {
    result: "success",
    download: "success",
    summarise: "success",
    report: { state: "read", summary: CLEAN },
    ...changes,
  };
}

/** A run that found nothing, with `changes` on top. */
function run(changes: Partial<WeeklyRun> = {}, report?: AuditReport): WeeklyRun {
  return {
    context: CONTEXT,
    audit: audit(report === undefined ? {} : { report }),
    gitleaks: { result: "success", findings: 0 },
    trufflehog: { result: "success", verified: 0, locationsPost: null },
    release3x: "success",
    dependabot: { open: 2, oldestDays: 3 },
    ...changes,
  };
}

function withSummary(
  changes: Partial<AuditSummary>,
  result: WeeklyRun["audit"]["result"] = "success",
): WeeklyRun {
  const report = { state: "read", summary: { ...CLEAN, ...changes } } as const;
  return run({ audit: audit({ result, report }) });
}

/** A run in which no scan produced a result. */
const NOTHING_SCANNED = run({
  audit: audit({
    result: "failure",
    download: "failure",
    summarise: "skipped",
    report: { state: "missing" },
  }),
  gitleaks: { result: "cancelled", findings: null },
  trufflehog: { result: "failure", verified: null, locationsPost: "skipped" },
  dependabot: { open: null, oldestDays: null },
});

function message(weekly: WeeklyRun) {
  const built = buildWeeklyMessage(weekly);
  assert.ok(built !== null, "expected a message");
  return built;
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

function field(payload: SlackPayload, title: string): string {
  const found = blockTexts(payload).find((text) => text.startsWith(`*${title}*\n`));
  assert.ok(found !== undefined, `no field ${title}`);
  return found.slice(title.length + 3);
}

const FIELDS = [
  "Dependency audit",
  "TruffleHog (verified secrets)",
  "gitleaks (whole history)",
  "Dependabot queue",
  "release/3.x scan",
] as const;

/** The fields with a line marked :x:, the red mark of a part that failed or did not run. */
function redFields(payload: SlackPayload): string[] {
  return FIELDS.filter((title) =>
    field(payload, title)
      .split("\n")
      .some((line) => line.startsWith(":x:")),
  );
}

const MEDIUM_FINDING = {
  id: "CVE-1",
  package: "idna",
  installed: "3.10",
  severity: "MEDIUM",
  fixed: "3.21",
  blocking: false,
} as const;
const HIGH_FINDING = { ...MEDIUM_FINDING, severity: "HIGH", blocking: true } as const;

function pkg(changes: Partial<PackageSummary>): PackageSummary {
  return {
    package: "idna",
    installed: ["3.10"],
    advisories: 1,
    severe: 0,
    worst: "MEDIUM",
    unfixed: 0,
    fix: { action: "upgrade", version: "3.21" },
    ...changes,
  };
}

describe("readAuditReport", () => {
  it("reads the summary format_audit.py --json writes", async () => {
    const summary = await summaryOf(ALERT_SUMMARY);
    assert.equal(summary.findings.length, 3);
    assert.deepEqual(summary.pipAuditIncomplete, ["runtime-floor"]);
    assert.deepEqual(summary.packages.map((entry) => entry.fix.action).sort(), [
      "none",
      "raise-floor",
      "upgrade",
    ]);
  });

  it("says when there is no summary", async () => {
    const dir = await mkdtemp(join(tmpdir(), "security-slack-"));
    assert.deepEqual(await readAuditReport(join(dir, "absent.json")), { state: "missing" });
  });

  const unreadable: [string, string][] = [
    ["{not json", "it is not JSON"],
    ["[]", "The audit summary is not a JSON object."],
    ['{"findings": []}', "The audit summary has no list packages."],
    [
      JSON.stringify({
        findings: [{ ...MEDIUM_FINDING, severity: "SEVERE" }],
        packages: [],
        errors: [],
        pip_audit_incomplete: [],
        accepted: [],
        exception_problems: [],
      }),
      "findings[0] has no severity severity.",
    ],
    [
      JSON.stringify({
        findings: [],
        packages: [{ package: "x", fix: { action: "pin", version: "1" } }],
        errors: [],
        pip_audit_incomplete: [],
        accepted: [],
        exception_problems: [],
      }),
      "packages[0].fix has no action.",
    ],
  ];
  for (const [content, reason] of unreadable) {
    it(`calls ${JSON.stringify(content).slice(0, 40)} unreadable`, async () => {
      const dir = await mkdtemp(join(tmpdir(), "security-slack-"));
      const path = join(dir, "audit-summary.json");
      await writeFile(path, content);
      assert.deepEqual(await readAuditReport(path), { state: "unreadable", reason });
    });
  }
});

describe("buildWeeklyMessage", () => {
  it("posts nothing when the run found nothing", () => {
    assert.equal(buildWeeklyMessage(run()), null);
  });

  it("posts nothing for open Dependabot pull requests alone", () => {
    assert.equal(buildWeeklyMessage(run({ dependabot: { open: 9, oldestDays: 40 } })), null);
  });

  it("alerts on the test data's HIGH and CRITICAL advisories, with every finding", async () => {
    const summary = await summaryOf(ALERT_SUMMARY);
    const { level, payload } = message(withSummary(summary, "failure"));

    assert.equal(level, "alert");
    assert.deepEqual(payload.blocks[0], {
      type: "header",
      text: {
        type: "plain_text",
        text: ":rotating_light: Security alert: permitio/permit-python (main)",
        emoji: true,
      },
    });
    const summaryLine = "2 HIGH/CRITICAL advisories; pip-audit did not fully check 1 tree";
    assert.deepEqual(blockTexts(payload)[1], `*Weekly security scan*: ${summaryLine}.`);
    assert.equal(
      payload.text,
      ":rotating_light: Security alert: weekly security scan of permitio/permit-python (main): " +
        `${summaryLine}.`,
    );
    assert.equal(
      field(payload, "Dependency audit"),
      ":rotating_light: *2 HIGH/CRITICAL* of 3 advisories: 1 fixable, 1 with no fix available " +
        "yet.\n:x: pip-audit did not fully check runtime-floor, so an advisory only " +
        "pip-audit reports could be missing. The run's log says why.",
    );
    // The MEDIUM one's package is left out while there are HIGH/CRITICAL ones.
    assert.ok(
      blockTexts(payload).includes(
        "*Packages with a HIGH/CRITICAL advisory*\n" +
          "• `aiohttp` 3.14.5 — 1 advisory (CRITICAL worst) — no fix available\n" +
          "• `multidict` 6.7.0 — 1 advisory (HIGH worst) — raise its floor in " +
          "pyproject.toml to `7.2.1`",
      ),
    );
    assert.equal(
      blockTexts(payload).at(-1),
      "Branch `main` · Commit " +
        `<https://github.com/permitio/permit-python/commit/${RUNNER_ENV.GITHUB_SHA}|0123456> · ` +
        "<https://github.com/permitio/permit-python/actions/runs/42|View the run>",
    );
  });

  it("gives the test data's advisories below HIGH and accepted ones a notice", async () => {
    const { level, payload } = message(withSummary(await summaryOf(NOTICE_SUMMARY)));

    assert.equal(level, "notice");
    assert.ok(!payload.blocks.some((block) => block.type === "header"));
    const summaryLine = "2 advisories, none HIGH/CRITICAL; 1 advisory the exception list accepts";
    assert.equal(
      blockTexts(payload)[0],
      ":information_source: *Security notice: weekly security scan of permitio/permit-python " +
        `(main)*: ${summaryLine}.`,
    );
    assert.ok(payload.text.startsWith(":information_source: Security notice: "));
    assert.equal(
      field(payload, "Dependency audit"),
      ":large_orange_diamond: 2 advisories, none HIGH/CRITICAL.",
    );
    assert.ok(
      blockTexts(payload).includes(
        "*Packages with an advisory*\n" +
          "• `jinja2` 3.1.4 — 1 advisory (MEDIUM worst) — upgrade to `3.1.6`\n" +
          "• `pygments` 2.18.0 — 1 advisory (LOW worst) — upgrade to `2.19.1`",
      ),
    );
    assert.ok(
      blockTexts(payload).includes(
        "*Exception list* (`.github/scripts/audit_exceptions.json`)\n" +
          "• Accepted until 2999-12-31 (PER-18024): `dnspython` 2.8.0 CVE-2026-114605 (HIGH) " +
          "on Python 3.11. The fixed release does not install on this Python.",
      ),
    );
  });

  it("names every scan's result in its fields", () => {
    const { payload } = message(withSummary({ findings: [MEDIUM_FINDING] }));
    assert.equal(
      field(payload, "TruffleHog (verified secrets)"),
      ":white_check_mark: No verified secret in the history.",
    );
    assert.equal(
      field(payload, "gitleaks (whole history)"),
      ":white_check_mark: No finding in the history.",
    );
    assert.equal(
      field(payload, "Dependabot queue"),
      ":inbox_tray: 2 open pull requests, the oldest 3 days old.",
    );
    assert.equal(
      field(payload, "release/3.x scan"),
      ":white_check_mark: Started. That run posts its own results.",
    );
  });

  const alerts: [string, WeeklyRun, string][] = [
    ["a HIGH advisory", withSummary({ findings: [HIGH_FINDING] }), "1 HIGH/CRITICAL advisory"],
    [
      "a CRITICAL advisory with no fix",
      withSummary({ findings: [{ ...MEDIUM_FINDING, severity: "CRITICAL", fixed: null }] }),
      "1 HIGH/CRITICAL advisory",
    ],
    [
      "a verified secret",
      run({ trufflehog: { result: "failure", verified: 2, locationsPost: "success" } }),
      "2 verified secrets",
    ],
  ];
  for (const [what, weekly, phrase] of alerts) {
    it(`alerts on ${what}, with no part in red`, () => {
      const { level, payload } = message(weekly);
      assert.equal(level, "alert");
      assert.ok(payload.text.includes(phrase), payload.text);
      assert.equal(payload.blocks[0]?.type, "header");
      assert.deepEqual(redFields(payload), []);
    });
  }

  // Each part that failed, was cancelled or did not run: the phrase the alert gives it,
  // its field, and the line that field marks :x:.
  const failures: [string, WeeklyRun, string, (typeof FIELDS)[number], string][] = [
    [
      "an audit job that ended before uploading its reports",
      run({
        audit: audit({
          result: "cancelled",
          download: "failure",
          summarise: "skipped",
          report: { state: "missing" },
        }),
      }),
      "a dependency audit that left no report",
      "Dependency audit",
      ":x: No report: the audit job was cancelled and left no reports. The run's log says " +
        "why. A quiet run is not evidence of a clean tree.",
    ],
    [
      "audit reports that could not be downloaded",
      run({
        audit: audit({ download: "failure", summarise: "skipped", report: { state: "missing" } }),
      }),
      "a dependency audit that left no report",
      "Dependency audit",
      ":x: No report: the audit's reports could not be downloaded. The run's log says why. A " +
        "quiet run is not evidence of a clean tree.",
    ],
    [
      "audit reports format_audit.py could not summarise",
      run({ audit: audit({ summarise: "failure", report: { state: "missing" } }) }),
      "a dependency audit that left no report",
      "Dependency audit",
      ":x: No report: format_audit.py did not summarise the audit's reports (the step " +
        "failed). The run's log says why. A quiet run is not evidence of a clean tree.",
    ],
    [
      "an audit summary that is not JSON",
      run({}, { state: "unreadable", reason: "it is not JSON" }),
      "a dependency audit summary that could not be read",
      "Dependency audit",
      ":x: Its summary could not be read: it is not JSON",
    ],
    [
      "a scanner report that could not be read",
      withSummary({ errors: ["trivy:runtime-floor: /tmp/audit/x.json is empty"] }, "failure"),
      "1 scanner report that could not be read",
      "Dependency audit",
      ":x: 1 scanner report could not be read, so the trees were not fully scanned.",
    ],
    [
      "a tree pip-audit did not check",
      withSummary({ pipAuditIncomplete: ["dev-ceiling"] }),
      "pip-audit did not fully check 1 tree",
      "Dependency audit",
      ":x: pip-audit did not fully check dev-ceiling, so an advisory only pip-audit reports " +
        "could be missing. The run's log says why.",
    ],
    [
      "a problem with the exception list, which fails the audit job",
      withSummary({ exceptionProblems: ["The exception for X matched no finding."] }, "failure"),
      "1 problem with the exception list, which fails the audit",
      "Dependency audit",
      ":x: No advisory blocks, but the audit fails until the exception list is fixed.",
    ],
    [
      "an audit job that failed with a clean report",
      withSummary({}, "failure"),
      "a dependency audit job that failed",
      "Dependency audit",
      ":x: The job failed, and its report says nothing that fails it; the run's log " +
        "says why.",
    ],
    [
      "a TruffleHog scan that did not complete",
      run({ trufflehog: { result: "failure", verified: 0, locationsPost: "skipped" } }),
      "a TruffleHog scan that did not complete",
      "TruffleHog (verified secrets)",
      ":x: Did not complete, so the history was not fully scanned. The run's log says why.",
    ],
    [
      "a TruffleHog scan that was cancelled",
      run({ trufflehog: { result: "cancelled", verified: null, locationsPost: null } }),
      "a TruffleHog scan that did not complete",
      "TruffleHog (verified secrets)",
      ":x: Cancelled, so the history was not fully scanned. The run's log says why.",
    ],
    [
      "a TruffleHog job that did not run",
      run({ trufflehog: { result: "skipped", verified: null, locationsPost: null } }),
      "a TruffleHog scan that did not complete",
      "TruffleHog (verified secrets)",
      ":x: Did not run, so the history was not scanned. The run's log says why.",
    ],
    [
      "a TruffleHog job that passed without a count",
      run({ trufflehog: { result: "success", verified: null, locationsPost: "skipped" } }),
      "a TruffleHog scan that did not complete",
      "TruffleHog (verified secrets)",
      ":x: The job passed but gave no count, so its result is unknown. The run's log says why.",
    ],
    [
      "a verified secret whose locations were not posted",
      run({ trufflehog: { result: "failure", verified: 1, locationsPost: "failure" } }),
      "1 verified secret",
      "TruffleHog (verified secrets)",
      ":x: Where each one is was not posted: that step failed. Run " +
        "`LOCATIONS_FILE=/dev/stdout .github/scripts/trufflehog-verified.sh` in a clone to " +
        "see it.",
    ],
    [
      "a gitleaks scan that did not count",
      run({ gitleaks: { result: "failure", findings: null } }),
      "a gitleaks scan that did not complete",
      "gitleaks (whole history)",
      ":x: Did not complete, so the history was not fully scanned. The run's log says why.",
    ],
    [
      "a gitleaks job that was cancelled",
      run({ gitleaks: { result: "cancelled", findings: null } }),
      "a gitleaks scan that did not complete",
      "gitleaks (whole history)",
      ":x: Cancelled, so the history was not fully scanned. The run's log says why.",
    ],
    [
      "a gitleaks upload that failed",
      run({ gitleaks: { result: "failure", findings: 0 } }),
      "a gitleaks upload to code scanning that did not finish",
      "gitleaks (whole history)",
      ":x: No finding in the history, but the upload to code scanning did not finish (the " +
        "job failed), so its alerts are not up to date.",
    ],
    [
      "a Dependabot queue that was not counted",
      run({ dependabot: { open: null, oldestDays: null } }),
      "a Dependabot queue that was not counted",
      "Dependabot queue",
      ":x: Not counted: dependabot-queue.sh failed. The run's log says why.",
    ],
    [
      "a release/3.x scan that did not start",
      run({ release3x: "failure" }),
      "a release/3.x scan that did not start",
      "release/3.x scan",
      ":x: Not started, so release/3.x was not scanned. The run's log says why.",
    ],
    [
      "a release/3.x scan that was cancelled",
      run({ release3x: "cancelled" }),
      "a release/3.x scan that did not start",
      "release/3.x scan",
      ":x: Cancelled, so release/3.x was not scanned.",
    ],
  ];
  for (const [what, weekly, phrase, title, line] of failures) {
    it(`alerts on ${what}, marking that part alone in red`, () => {
      const { level, payload } = message(weekly);
      assert.equal(level, "alert");
      assert.equal(payload.blocks[0]?.type, "header");
      assert.ok(payload.text.includes(phrase), payload.text);
      assert.deepEqual(redFields(payload), [title]);
      assert.ok(field(payload, title).split("\n").includes(line), field(payload, title));
      // The parts that ran are shown as they are.
      const [other, clean] =
        title === "gitleaks (whole history)"
          ? [
              "TruffleHog (verified secrets)",
              ":white_check_mark: No verified secret in the history.",
            ]
          : ["gitleaks (whole history)", ":white_check_mark: No finding in the history."];
      assert.equal(field(payload, other), clean);
    });
  }

  it("alerts when only the Dependabot count failed, though nothing else was found", () => {
    const { level } = message(run({ dependabot: { open: null, oldestDays: null } }));
    assert.equal(level, "alert");
  });

  it("marks every part that failed in one alert", () => {
    const { payload } = message(
      run({
        gitleaks: { result: "failure", findings: null },
        dependabot: { open: null, oldestDays: null },
        release3x: "failure",
      }),
    );
    assert.deepEqual(redFields(payload), [
      "gitleaks (whole history)",
      "Dependabot queue",
      "release/3.x scan",
    ]);
    assert.equal(
      field(payload, "TruffleHog (verified secrets)"),
      ":white_check_mark: No verified secret in the history.",
    );
    assert.equal(
      blockTexts(payload)[0],
      ":rotating_light: Security alert: permitio/permit-python (main)",
    );
  });

  it("says the run failed, with its link, when no scan produced a result", () => {
    const { level, payload } = message(NOTHING_SCANNED);
    assert.equal(level, "alert");
    const runUrl = "https://github.com/permitio/permit-python/actions/runs/42";
    assert.deepEqual(blockTexts(payload).slice(0, 2), [
      ":rotating_light: Security alert: the weekly security scan of permitio/permit-python " +
        "(main) failed",
      `*<${runUrl}|The run> failed: no scan produced a result*, so nothing is known about the ` +
        "dependencies or the history this week: a dependency audit that left no report; a " +
        "TruffleHog scan that did not complete; a gitleaks scan that did not complete; a " +
        "Dependabot queue that was not counted.",
    ]);
    assert.ok(
      payload.text.startsWith(
        ":rotating_light: Security alert: the weekly security scan of permitio/permit-python " +
          "(main) failed: ",
      ),
      payload.text,
    );
    assert.deepEqual(redFields(payload), [
      "Dependency audit",
      "TruffleHog (verified secrets)",
      "gitleaks (whole history)",
      "Dependabot queue",
    ]);
    assert.ok(blockTexts(payload).at(-1)?.includes(`<${runUrl}|View the run>`));
  });

  it("does not say the run failed while one scan produced a result", () => {
    for (const weekly of [
      { ...NOTHING_SCANNED, gitleaks: { result: "success", findings: 0 } } as const,
      {
        ...NOTHING_SCANNED,
        trufflehog: { result: "success", verified: 0, locationsPost: null },
      } as const,
      { ...NOTHING_SCANNED, audit: audit() },
    ]) {
      const { payload } = message(weekly);
      assert.equal(
        blockTexts(payload)[0],
        ":rotating_light: Security alert: permitio/permit-python (main)",
      );
    }
  });

  const notices: [string, WeeklyRun, string][] = [
    [
      "an advisory below HIGH",
      withSummary({ findings: [MEDIUM_FINDING] }),
      "1 advisory, none HIGH/CRITICAL",
    ],
    [
      "gitleaks findings to review",
      run({ gitleaks: { result: "success", findings: 3 } }),
      "3 gitleaks findings to review",
    ],
    [
      "an accepted advisory",
      withSummary({
        accepted: [
          {
            id: "CVE-9",
            package: "dnspython",
            installed: "2.8.0",
            python: "3.11",
            severity: "CRITICAL",
            ticket: "PER-1",
            expires: "2999-12-31",
            reason: "No fix installs there.",
          },
        ],
      }),
      "1 advisory the exception list accepts",
    ],
  ];
  for (const [what, weekly, phrase] of notices) {
    it(`gives ${what} a notice`, () => {
      const { level, payload } = message(weekly);
      assert.equal(level, "notice");
      assert.ok(payload.text.includes(phrase), payload.text);
      assert.deepEqual(redFields(payload), []);
    });
  }

  it("does not blame the audit job for a failure its report explains", () => {
    const { payload } = message(withSummary({ findings: [HIGH_FINDING] }, "failure"));
    assert.ok(!payload.text.includes("audit job that failed"), payload.text);
  });

  it("lists the scanner reports that could not be read", () => {
    const { payload } = message(withSummary({ errors: ["trivy:runtime-floor: <x> is empty"] }));
    assert.ok(
      blockTexts(payload).includes(
        "*Scanner reports that could not be read*\n• trivy:runtime-floor: &lt;x&gt; is empty",
      ),
    );
  });

  it("lists the exception list's problems, which fail the audit", () => {
    const { payload } = message(
      withSummary(
        { exceptionProblems: ["The exception for CVE-1 (PER-1) expired on 2000-01-01."] },
        "failure",
      ),
    );
    assert.equal(
      field(payload, "Dependency audit"),
      ":x: No advisory blocks, but the audit fails until the exception list is fixed.",
    );
    assert.ok(
      blockTexts(payload).some((text) =>
        text.endsWith("\n:x: The exception for CVE-1 (PER-1) expired on 2000-01-01."),
      ),
    );
  });

  it("words each fix, with the advisories that have none", () => {
    const packages = [
      pkg({ package: "a", fix: { action: "upgrade", version: "2.0" }, advisories: 3, unfixed: 1 }),
      pkg({ package: "b", fix: { action: "raise-floor", version: "7.2.1" } }),
      pkg({ package: "c", fix: { action: "add-requirement", version: "22.2.0" } }),
      pkg({ package: "d", fix: { action: "none", version: null }, installed: ["1.0", "1.1"] }),
    ];
    const { payload } = message(withSummary({ findings: [MEDIUM_FINDING], packages }));
    assert.ok(
      blockTexts(payload).includes(
        "*Packages with an advisory*\n" +
          "• `a` 3.10 — 3 advisories (MEDIUM worst) — upgrade to `2.0` (1 advisory with no fix " +
          "available)\n" +
          "• `b` 3.10 — 1 advisory (MEDIUM worst) — raise its floor in pyproject.toml to " +
          "`7.2.1`\n" +
          "• `c` 3.10 — 1 advisory (MEDIUM worst) — add `c&gt;=22.2.0` to " +
          "[project].dependencies\n" +
          "• `d` 1.0, 1.1 — 1 advisory (MEDIUM worst) — no fix available",
      ),
    );
  });

  it("lists ten packages and says how many more there are", () => {
    const packages = Array.from({ length: 12 }, (_, index) => pkg({ package: `p${index}` }));
    const { payload } = message(withSummary({ findings: [MEDIUM_FINDING], packages }));
    const list = blockTexts(payload).find((text) => text.startsWith("*Packages"));
    assert.ok(list?.endsWith("\n…and 2 more."));
    assert.equal(list?.split("\n").length, 12);
  });

  it("keeps untrusted text from pinging or formatting", () => {
    const packages = [pkg({ package: "<!channel>`x", installed: ["*1*"] })];
    const { payload } = message(withSummary({ findings: [MEDIUM_FINDING], packages }));
    const list = blockTexts(payload).find((text) => text.startsWith("*Packages")) ?? "";
    assert.ok(list.includes("`&lt;!channel&gt;\u2019x` \u22171\u2217"), list);
  });

  it("leaves out the release/3.x field where the run has no such scan", () => {
    for (const release3x of ["skipped", null] as const) {
      const { payload } = message(run({ release3x, gitleaks: { result: "success", findings: 1 } }));
      assert.ok(!blockTexts(payload).some((text) => text.startsWith("*release/3.x scan*")));
    }
  });

  it("says a Dependabot pull request opened today is less than a day old", () => {
    const { payload } = message(
      run({ gitleaks: { result: "success", findings: 1 }, dependabot: { open: 1, oldestDays: 0 } }),
    );
    assert.equal(
      field(payload, "Dependabot queue"),
      ":inbox_tray: 1 open pull request, the oldest less than a day old.",
    );
  });

  it("flags a Dependabot pull request older than a week", () => {
    const { payload } = message(
      run({ gitleaks: { result: "success", findings: 1 }, dependabot: { open: 1, oldestDays: 8 } }),
    );
    assert.equal(
      field(payload, "Dependabot queue"),
      ":warning: 1 open pull request, the oldest 8 days old.",
    );
  });
});

describe("buildVerifiedSecretsPayload", () => {
  it("alerts with where each secret is, as written", () => {
    const payload = buildVerifiedSecretsPayload(
      { ...CONTEXT, branch: "release/3.x" },
      ["• Github: tests/conftest_x.py, line 7, commit fedcba987654", "• Stripe: a <b>.py, line 2"],
    );
    assert.equal(payload.blocks[0]?.type, "header");
    assert.deepEqual(blockTexts(payload).slice(0, 3), [
      ":rotating_light: Security alert: verified secrets in permitio/permit-python (release/3.x)",
      "*TruffleHog verified 2 secrets that still work.* Revoke each one where it was issued: " +
        "removing it from the code does not, as it stays in the history.",
      "• `Github: tests/conftest_x.py, line 7, commit fedcba987654`\n" +
        "• `Stripe: a &lt;b&gt;.py, line 2`",
    ]);
  });
});

describe("main", () => {
  const WEEKLY_ENV = {
    ...RUNNER_ENV,
    GITHUB_EVENT_NAME: "schedule",
    SLACK_NOTICE: "weekly",
    PERMITIO_SECURITY_ALERTS_SLACK_WEBHOOK_URL: WEBHOOK,
    AUDIT_SUMMARY: ALERT_SUMMARY,
    AUDIT_DOWNLOAD: "success",
    AUDIT_SUMMARISE: "success",
    AUDIT_RESULT: "failure",
    GITLEAKS_RESULT: "success",
    GITLEAKS_FINDINGS: "0",
    TRUFFLEHOG_RESULT: "success",
    TRUFFLEHOG_VERIFIED: "0",
    TRUFFLEHOG_LOCATIONS_POST: "skipped",
    RELEASE_3X_RESULT: "success",
    DEPENDABOT_OPEN: "1",
    DEPENDABOT_OLDEST_DAYS: "2",
  };

  async function cleanSummary(): Promise<string> {
    const dir = await mkdtemp(join(tmpdir(), "security-slack-"));
    const clean = join(dir, "audit-summary.json");
    await writeFile(
      clean,
      JSON.stringify({
        findings: [],
        packages: [],
        errors: [],
        pip_audit_incomplete: [],
        accepted: [],
        exception_problems: [],
      }),
    );
    return clean;
  }

  it("posts the weekly alert to PERMITIO_SECURITY_ALERTS_SLACK_WEBHOOK_URL", async () => {
    const { io, recorded } = recordingIo({
      ...WEEKLY_ENV,
      PERMITIO_RND_SLACK_WEBHOOK_URL: "https://x",
    });
    assert.equal(await main(io), 0);
    assert.equal(recorded.calls[0]?.url, WEBHOOK);
    const [payload] = posted(recorded);
    assert.ok(payload?.text.startsWith(":rotating_light: Security alert: weekly security scan"));
    assert.deepEqual(recorded.lines, ["Posted the weekly security alert to Slack."]);
  });

  it("posts the weekly notice", async () => {
    const { io, recorded } = recordingIo({
      ...WEEKLY_ENV,
      AUDIT_SUMMARY: NOTICE_SUMMARY,
      AUDIT_RESULT: "success",
    });
    assert.equal(await main(io), 0);
    assert.deepEqual(recorded.lines, ["Posted the weekly security notice to Slack."]);
  });

  it("posts nothing when every part ran and found nothing", async () => {
    const { io, recorded } = recordingIo({
      ...WEEKLY_ENV,
      AUDIT_SUMMARY: await cleanSummary(),
      AUDIT_RESULT: "success",
    });
    assert.equal(await main(io), 0);
    assert.equal(recorded.calls.length, 0);
    assert.deepEqual(recorded.lines, ["The weekly scan found nothing, so nothing is posted."]);
  });

  // The workflow's failures as the notify job's environment gives them, each from a run
  // that would otherwise post nothing: the post still runs, and alerts.
  const failedEnv: [string, Record<string, string>, string][] = [
    [
      "the audit job failed and left no reports",
      {
        AUDIT_RESULT: "failure",
        AUDIT_DOWNLOAD: "failure",
        AUDIT_SUMMARISE: "skipped",
        AUDIT_SUMMARY: join(TESTDATA, "absent.json"),
      },
      "a dependency audit that left no report",
    ],
    [
      "the summary is not JSON",
      { AUDIT_SUMMARY: join(TESTDATA, "..", "..", "security-slack.ts") },
      "a dependency audit summary that could not be read",
    ],
    [
      "gitleaks was cancelled before it counted",
      { GITLEAKS_RESULT: "cancelled", GITLEAKS_FINDINGS: "" },
      "a gitleaks scan that did not complete",
    ],
    [
      "TruffleHog did not complete",
      { TRUFFLEHOG_RESULT: "failure", TRUFFLEHOG_VERIFIED: "" },
      "a TruffleHog scan that did not complete",
    ],
    [
      "the Dependabot count failed",
      { DEPENDABOT_OPEN: "", DEPENDABOT_OLDEST_DAYS: "" },
      "a Dependabot queue that was not counted",
    ],
    [
      "the release/3.x dispatch failed",
      { RELEASE_3X_RESULT: "failure" },
      "a release/3.x scan that did not start",
    ],
  ];
  for (const [what, changes, phrase] of failedEnv) {
    it(`posts an alert when ${what}`, async () => {
      const { io, recorded } = recordingIo({
        ...WEEKLY_ENV,
        AUDIT_SUMMARY: await cleanSummary(),
        AUDIT_RESULT: "success",
        ...changes,
      });
      assert.equal(await main(io), 0);
      const [payload] = posted(recorded);
      assert.ok(payload?.text.includes(phrase), payload?.text);
      assert.equal(payload?.blocks[0]?.type, "header");
    });
  }

  it("posts that the run failed when every job failed or was cancelled", async () => {
    const { io, recorded } = recordingIo({
      ...WEEKLY_ENV,
      AUDIT_SUMMARY: join(TESTDATA, "absent.json"),
      AUDIT_RESULT: "cancelled",
      AUDIT_DOWNLOAD: "failure",
      AUDIT_SUMMARISE: "skipped",
      GITLEAKS_RESULT: "cancelled",
      GITLEAKS_FINDINGS: "",
      TRUFFLEHOG_RESULT: "cancelled",
      TRUFFLEHOG_VERIFIED: "",
      TRUFFLEHOG_LOCATIONS_POST: "",
      RELEASE_3X_RESULT: "cancelled",
      DEPENDABOT_OPEN: "",
      DEPENDABOT_OLDEST_DAYS: "",
    });
    assert.equal(await main(io), 0);
    const [payload] = posted(recorded);
    assert.ok(
      payload?.text.startsWith(
        ":rotating_light: Security alert: the weekly security scan of permitio/permit-python " +
          "(main) failed: ",
      ),
      payload?.text,
    );
  });

  it("fails without a webhook on a run of the upstream repository", async () => {
    const { io, recorded } = recordingIo({
      ...WEEKLY_ENV,
      PERMITIO_SECURITY_ALERTS_SLACK_WEBHOOK_URL: "",
    });
    assert.equal(await main(io), 1);
    assert.equal(recorded.calls.length, 0);
    assert.match(
      recorded.lines[0] ?? "",
      /^::error title=Slack not configured::PERMITIO_SECURITY_ALERTS_SLACK_WEBHOOK_URL is not set/,
    );
  });

  it("skips the post with a notice without a webhook on a fork", async () => {
    const { io, recorded } = recordingIo({
      ...WEEKLY_ENV,
      GITHUB_REPOSITORY: "someone/permit-python",
      PERMITIO_SECURITY_ALERTS_SLACK_WEBHOOK_URL: "",
    });
    assert.equal(await main(io), 0);
    assert.equal(recorded.calls.length, 0);
    assert.match(
      recorded.lines[0] ?? "",
      /^::notice title=Slack not configured::PERMITIO_SECURITY_ALERTS_SLACK_WEBHOOK_URL is not set/,
    );
  });

  it("fails when Slack refuses the post", async () => {
    const { io } = recordingIo(WEEKLY_ENV, [new Response("invalid_token", { status: 403 })]);
    assert.equal(await main(io), 1);
  });

  it("fails when Slack cannot be reached", async () => {
    const { io, recorded } = recordingIo(WEEKLY_ENV, [new TypeError("fetch failed")]);
    assert.equal(await main(io), 1);
    assert.equal(recorded.calls.length, 3);
    assert.match(recorded.lines[0] ?? "", /^::error title=Slack post failed::/);
  });

  for (const [name, value] of [
    ["SLACK_NOTICE", "daily"],
    ["AUDIT_RESULT", "neutral"],
    ["AUDIT_DOWNLOAD", ""],
    ["AUDIT_SUMMARISE", "done"],
    ["GITLEAKS_FINDINGS", "three"],
    ["TRUFFLEHOG_LOCATIONS_POST", "maybe"],
    ["RELEASE_3X_RESULT", ""],
    ["AUDIT_SUMMARY", ""],
  ] as const) {
    it(`exits 2 on ${name}=${JSON.stringify(value)}`, async () => {
      const { io, recorded } = recordingIo({ ...WEEKLY_ENV, [name]: value });
      assert.equal(await main(io), 2);
      assert.equal(recorded.calls.length, 0);
    });
  }

  it("posts where the verified secrets are", async () => {
    const dir = await mkdtemp(join(tmpdir(), "security-slack-"));
    const locations = join(dir, "locations.txt");
    await writeFile(locations, "• Github: a.py, line 1, commit 0123456789ab\n");
    const { io, recorded } = recordingIo({
      ...RUNNER_ENV,
      GITHUB_EVENT_NAME: "schedule",
      SLACK_NOTICE: "verified-secrets",
      LOCATIONS_FILE: locations,
      PERMITIO_SECURITY_ALERTS_SLACK_WEBHOOK_URL: WEBHOOK,
    });
    assert.equal(await main(io), 0);
    assert.ok(posted(recorded)[0]?.text.includes("TruffleHog verified 1 secret that still works"));
  });

  it("fails to post where the verified secrets are without a webhook upstream", async () => {
    const dir = await mkdtemp(join(tmpdir(), "security-slack-"));
    const locations = join(dir, "locations.txt");
    await writeFile(locations, "• Github: a.py, line 1, commit 0123456789ab\n");
    const { io, recorded } = recordingIo({
      ...RUNNER_ENV,
      GITHUB_EVENT_NAME: "schedule",
      SLACK_NOTICE: "verified-secrets",
      LOCATIONS_FILE: locations,
    });
    assert.equal(await main(io), 1);
    assert.equal(recorded.calls.length, 0);
  });

  it("posts nothing when the scan wrote no location", async () => {
    const { io, recorded } = recordingIo({
      ...RUNNER_ENV,
      SLACK_NOTICE: "verified-secrets",
      LOCATIONS_FILE: join(TESTDATA, "absent.txt"),
      PERMITIO_SECURITY_ALERTS_SLACK_WEBHOOK_URL: WEBHOOK,
    });
    assert.equal(await main(io), 0);
    assert.equal(recorded.calls.length, 0);
  });
});
