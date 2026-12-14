// Reads the result a weekly check hands to its Slack script. check_schema_drift.py and
// api_coverage.py each write `report=` to GITHUB_OUTPUT: one line of JSON with
// - `result`: pass, fail or did-not-run;
// - `exit_code`: 0, 1 or 2, to match;
// - on pass or fail, a count for each kind of failure;
// - on did-not-run, the `reason`.
// schema-drift-slack.ts and api-coverage-slack.ts read it from the job's output. A
// report that is empty or cannot be read is a state of its own, so the message can say
// so: it never stops the post.

/** What the check's job output held. */
export type CheckReport<Count extends string> =
  | { readonly state: "missing" }
  | { readonly state: "unreadable"; readonly reason: string }
  | { readonly state: "did-not-run"; readonly reason: string }
  | {
      readonly state: "ran";
      readonly passed: boolean;
      readonly counts: Readonly<Record<Count, number>>;
    };

const EXIT_CODES = { pass: 0, fail: 1, "did-not-run": 2 } as const;
type Result = keyof typeof EXIT_CODES;

function isResult(value: unknown): value is Result {
  return typeof value === "string" && Object.hasOwn(EXIT_CODES, value);
}

function isCount(value: unknown): value is number {
  return typeof value === "number" && Number.isInteger(value) && value >= 0;
}

/**
 * The report in `raw`, the job output: missing when it is empty, unreadable when it is
 * not the JSON the check writes, with each count in `counts` when the check ran.
 */
export function parseCheckReport<Count extends string>(
  raw: string,
  counts: readonly Count[],
): CheckReport<Count> {
  if (raw.trim() === "") {
    return { state: "missing" };
  }
  let value: unknown;
  try {
    value = JSON.parse(raw);
  } catch {
    return { state: "unreadable", reason: "it is not JSON" };
  }
  if (typeof value !== "object" || value === null || Array.isArray(value)) {
    return { state: "unreadable", reason: "it is not a JSON object" };
  }
  const report = value as Readonly<Record<string, unknown>>;
  const result = report["result"];
  if (!isResult(result)) {
    return { state: "unreadable", reason: "its result is not pass, fail or did-not-run" };
  }
  if (report["exit_code"] !== EXIT_CODES[result]) {
    return { state: "unreadable", reason: `its exit code does not match its result, ${result}` };
  }
  if (result === "did-not-run") {
    const reason = report["reason"];
    if (typeof reason !== "string") {
      return { state: "unreadable", reason: "it says the check did not run, but not why" };
    }
    return { state: "did-not-run", reason };
  }
  const read: Partial<Record<Count, number>> = {};
  for (const name of counts) {
    const count = report[name];
    if (!isCount(count)) {
      return { state: "unreadable", reason: `it has no count ${name}` };
    }
    read[name] = count;
  }
  return { state: "ran", passed: result === "pass", counts: read as Record<Count, number> };
}

/** The first line of a reason, which can hold a tool's whole error output. */
export function firstLine(reason: string): string {
  return reason.split("\n", 1)[0]?.trim() ?? "";
}
