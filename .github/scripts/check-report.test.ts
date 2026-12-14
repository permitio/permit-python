// Tests for check-report.ts: `node --test .github/scripts/check-report.test.ts`.
import assert from "node:assert/strict";
import { describe, it } from "node:test";

import { firstLine, parseCheckReport } from "./check-report.ts";

const COUNTS = ["failing", "stale"] as const;

describe("parseCheckReport", () => {
  it("reads a pass and a failure with their counts", () => {
    assert.deepEqual(
      parseCheckReport('{"result": "pass", "exit_code": 0, "failing": 0, "stale": 0}', COUNTS),
      { state: "ran", passed: true, counts: { failing: 0, stale: 0 } },
    );
    assert.deepEqual(
      parseCheckReport(
        '{"result": "fail", "exit_code": 1, "failing": 3, "stale": 1, "extra": 9}',
        COUNTS,
      ),
      { state: "ran", passed: false, counts: { failing: 3, stale: 1 } },
    );
  });

  it("reads why a check did not run", () => {
    assert.deepEqual(
      parseCheckReport('{"result": "did-not-run", "exit_code": 2, "reason": "HTTP 500"}', COUNTS),
      { state: "did-not-run", reason: "HTTP 500" },
    );
  });

  it("calls an empty output missing: the job stopped before the check wrote it", () => {
    assert.deepEqual(parseCheckReport("", COUNTS), { state: "missing" });
    assert.deepEqual(parseCheckReport("  \n", COUNTS), { state: "missing" });
  });

  for (const [raw, reason] of [
    ["report=", "it is not JSON"],
    ['{"result": "pass"', "it is not JSON"],
    ["[]", "it is not a JSON object"],
    ["null", "it is not a JSON object"],
    ['"pass"', "it is not a JSON object"],
    ['{"exit_code": 0}', "its result is not pass, fail or did-not-run"],
    ['{"result": "clean", "exit_code": 0}', "its result is not pass, fail or did-not-run"],
    ['{"result": "toString", "exit_code": 0}', "its result is not pass, fail or did-not-run"],
    [
      '{"result": "pass", "failing": 0, "stale": 0}',
      "its exit code does not match its result, pass",
    ],
    [
      '{"result": "pass", "exit_code": 1, "failing": 0, "stale": 0}',
      "its exit code does not match its result, pass",
    ],
    [
      '{"result": "fail", "exit_code": "1", "failing": 0, "stale": 0}',
      "its exit code does not match its result, fail",
    ],
    ['{"result": "did-not-run", "exit_code": 2}', "it says the check did not run, but not why"],
    [
      '{"result": "did-not-run", "exit_code": 2, "reason": 5}',
      "it says the check did not run, but not why",
    ],
    ['{"result": "fail", "exit_code": 1, "failing": 1}', "it has no count stale"],
    ['{"result": "fail", "exit_code": 1, "failing": -1, "stale": 0}', "it has no count failing"],
    ['{"result": "fail", "exit_code": 1, "failing": 1.5, "stale": 0}', "it has no count failing"],
    ['{"result": "fail", "exit_code": 1, "failing": "1", "stale": 0}', "it has no count failing"],
  ] as const) {
    it(`calls ${raw} unreadable: ${reason}`, () => {
      assert.deepEqual(parseCheckReport(raw, COUNTS), { state: "unreadable", reason });
    });
  }
});

describe("firstLine", () => {
  it("keeps the first line of a reason, trimmed", () => {
    assert.equal(
      firstLine("the generator failed (exit 1):\nTraceback ...\n  x"),
      "the generator failed (exit 1):",
    );
    assert.equal(firstLine("  one line  "), "one line");
    assert.equal(firstLine(""), "");
  });
});
