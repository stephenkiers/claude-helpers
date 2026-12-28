// T14: which repos count as slow, and the one status each repo row reads as.
import { describe, expect, test } from "vitest";
import { readStatus, slowRepos } from "./slowReads";
import type { RepoTimings, Timings } from "./types";

const fast: RepoTimings = {
  tick_ms: 50,
  read_ms: 41,
  poll_secs: 5,
  threshold_ms: 500,
  slow: false,
};
const flagged: RepoTimings = { ...fast, read_ms: 640, slow: true };

function timings(repos: Record<string, RepoTimings>): Timings {
  return { snapshot_ms: 38, repos };
}

describe("slowRepos", () => {
  test("returns only the flagged repos, sorted by name", () => {
    const given = timings({ gamma: flagged, beta: fast, alpha: flagged });
    expect(slowRepos(given)).toEqual(["alpha", "gamma"]);
  });

  test.each([
    ["timings are undefined", undefined],
    [
      "no repo is flagged, even with a read above the limit",
      timings({ alpha: { ...fast, read_ms: 640 } }),
    ],
  ])("is empty when %s", (_name, given) => {
    expect(slowRepos(given)).toEqual([]);
  });
});

test.each([
  ["a flagged repo", flagged, true, "slow"],
  ["flagged beats stopped", flagged, false, "slow"],
  ["flagged beats unmeasured", { ...flagged, read_ms: null }, true, "slow"],
  ["a dead orchestrator", fast, false, "stopped"],
  ["stopped beats unmeasured", { ...fast, read_ms: null }, false, "stopped"],
  ["no read yet", { ...fast, read_ms: null }, true, "unmeasured"],
  ["no limit yet", { ...fast, threshold_ms: null }, true, "unmeasured"],
  ["a measured, unflagged read", fast, true, "ok"],
  ["a zero ms read", { ...fast, read_ms: 0 }, true, "ok"],
  ["above the limit but unflagged", { ...fast, read_ms: 640 }, true, "ok"],
] as const)("readStatus: %s", (_name, row, alive, expected) => {
  expect(readStatus(row, alive)).toBe(expected);
});
