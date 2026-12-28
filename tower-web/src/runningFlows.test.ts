// runningFlows / unreadableFlows: which flow rows of the snapshot the Running tab lists.
import { expect, test } from "vitest";
import { runningFlows, unreadableFlows } from "./runningFlows";
import type {
  FlowStatus,
  ReadableFlowRow,
  Snapshot,
  UnreadableFlowRow,
} from "./types";

function flow(
  issue: number,
  status: FlowStatus,
  over: Partial<ReadableFlowRow> = {},
): ReadableFlowRow {
  return {
    name: `flow-${issue}`,
    repo: "alpha",
    issue,
    title: `Ticket ${issue}`,
    stage: "implement",
    status,
    in_state_secs: 60,
    ...over,
  };
}

function unreadable(repo: string): UnreadableFlowRow {
  return {
    name: `broken-${repo}`,
    repo,
    status: "unreadable",
    error: "state.json is not valid JSON",
  };
}

const snapshot: Snapshot = {
  repos: ["alpha", "beta"],
  view: { repos: { beta: { shown: false } } },
  flows: {
    alpha: [
      flow(1, "running", { in_state_secs: 30 }),
      flow(2, "waiting_human"),
      flow(3, "merge_gate"),
      flow(4, "stopped"),
      flow(5, "done"),
      flow(6, "running", { split_into: [61, 62], in_state_secs: 9000 }),
      unreadable("alpha"),
      flow(7, "running", { in_state_secs: 4000 }),
      flow(8, "running", { in_state_secs: 500 }),
    ],
    beta: [
      flow(9, "running", { repo: "beta", in_state_secs: 8000 }),
      unreadable("beta"),
    ],
  },
  needs: { top: [], rest: {} },
  counts: {},
};

test("runningFlows lists shown, unsplit running flows, longest in state first", () => {
  expect(runningFlows(snapshot).map((r) => r.name)).toEqual([
    "flow-7",
    "flow-8",
    "flow-1",
  ]);
});

test("unreadableFlows returns the unreadable rows of shown repos only", () => {
  expect(unreadableFlows(snapshot)).toEqual([unreadable("alpha")]);
});
