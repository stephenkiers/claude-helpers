// When a dismissal of an error inside a successful answer ends (#1564).
import { beforeEach, expect, test } from "vitest";
import {
  clearAfterSuccess,
  dismissError,
  isDismissed,
  resetDismissed,
} from "./dismissStore";
import { embeddedErrors } from "./embeddedErrors";
import { qk } from "./queries";
import { flowDetail, flowRow, snapshotOf, ticketRow } from "./test-tower";
import type { Snapshot } from "./types";
import { PLAIN_DEFAULT } from "./windowView";

beforeEach(resetDismissed);

const FAILED = [{ id: "f1", error: "gh said no" }];

/** Dismisses the one error the answer carries. */
function dismissOnly(queryKey: readonly unknown[], data: unknown) {
  const errors = embeddedErrors(queryKey, data);
  expect(errors).toHaveLength(1);
  const [error] = errors;
  if (!error) throw new Error("no error");
  dismissError(error.id, error.message);
  return () => isDismissed(error.id, error.message);
}

test.each<[string, readonly unknown[], unknown, unknown]>([
  [
    "views",
    qk.views,
    { state: "unreadable", filters: [PLAIN_DEFAULT], error: "bad JSON" },
    { state: "ok", filters: [PLAIN_DEFAULT] },
  ],
  [
    "disk",
    qk.disk("alpha"),
    [{ worktree: "/tmp/x/wt", du_error: "du failed" }],
    [{ worktree: "/tmp/x/wt" }],
  ],
  [
    "flow",
    qk.flow("alpha", "12-thing-aaaa"),
    { ...flowDetail(), stop: { followups: FAILED } },
    flowDetail(),
  ],
  [
    "merge-recap",
    qk.mergeRecap("alpha", "12-thing-aaaa"),
    { followups: FAILED },
    { followups: [] },
  ],
])(
  "a dismissed error in a %s answer stays away until an answer without it",
  (_name, queryKey, bad, good) => {
    const dismissed = dismissOnly(queryKey, bad);
    clearAfterSuccess(queryKey, bad);
    expect(dismissed()).toBe(true);
    clearAfterSuccess(queryKey, good);
    expect(dismissed()).toBe(false);
  },
);

const BROKEN_ROW = {
  name: "12-thing-aaaa",
  repo: "alpha",
  status: "unreadable",
  error: "bad flow.json",
};

test.each<[string, Partial<Snapshot>]>([
  ["flow", { flows: { alpha: [BROKEN_ROW] } } as unknown as Partial<Snapshot>],
  [
    "launch",
    { tickets: { alpha: [ticketRow({ issue: 12, last_error: "no base" })] } },
  ],
  [
    "follow-up",
    {
      needs: {
        top: [],
        rest: {},
        finished: [{ repo: "alpha", flow: "12-thing-aaaa", followups: FAILED }],
      },
    } as unknown as Partial<Snapshot>,
  ],
])(
  "a dismissed %s error outlives a snapshot that could not read its repo",
  (_name, bad) => {
    const dismissed = dismissOnly(qk.snapshot, snapshotOf(bad));
    clearAfterSuccess(
      qk.snapshot,
      snapshotOf({ repo_errors: { alpha: "PermissionError" } }),
    );
    expect(dismissed()).toBe(true);
    clearAfterSuccess(qk.snapshot, snapshotOf(bad));
    expect(dismissed()).toBe(true);
    // Another repo's trouble says nothing about this one, whose rows are now fine.
    clearAfterSuccess(
      qk.snapshot,
      snapshotOf({
        flows: { alpha: [flowRow({ issue: 12 })] },
        repo_errors: { alph: "PermissionError" },
      }),
    );
    expect(dismissed()).toBe(false);
  },
);
