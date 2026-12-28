// needsCount beyond the four flow and ticket kinds: open human steps, and a snapshot with no entries.
import { expect, test } from "vitest";
import { needsCount } from "./notify";
import type { Snapshot } from "./types";

function snap(needs: Record<string, unknown>): Snapshot {
  return {
    repos: ["alpha"],
    view: { repos: {} },
    flows: {},
    needs,
    counts: {},
  } as unknown as Snapshot;
}

const steps = {
  repo: "alpha",
  issue: 12,
  kind: "your_steps",
  status: "human_steps",
  priority: 30,
};

test("an open human steps entry is counted", () => {
  expect(needsCount(snap({ top: [], rest: {}, entries: [steps] }))).toBe(1);
});

test("without the full entry list the count is top plus rest", () => {
  const needs = { top: [steps], rest: { alpha: { decision: 2 } } };
  expect(needsCount(snap(needs))).toBe(3);
});
