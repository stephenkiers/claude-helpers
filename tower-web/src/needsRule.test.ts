// The one needs-you rule: the board column, the card badge and the notifications all read it.
import { expect, test } from "vitest";
import {
  finishedCount,
  hasOpenSteps,
  needKey,
  stepsOfFlow,
  stepsOnCard,
  stepsSummary,
  waitsOnHuman,
} from "./needsRule";
import type {
  HumanStepsView,
  NeedsEntry,
  NeedsYouKind,
  Snapshot,
} from "./types";

function view(over: Partial<HumanStepsView> = {}): HumanStepsView {
  return {
    gate: "before_build",
    total: 3,
    done: 1,
    dropped: 1,
    open: 1,
    steps_only: false,
    notes: [],
    proposal: null,
    steps: [],
    ...over,
  };
}

test("open steps wait on the person, unless a hold covers the ticket", () => {
  expect(hasOpenSteps({ steps: view() })).toBe(true);
  expect(hasOpenSteps({ steps: view(), held: true })).toBe(false);
  expect(hasOpenSteps({ steps: view({ open: 0 }) })).toBe(false);
  expect(hasOpenSteps({ steps: null })).toBe(false);
});

test("a ticket waits on the human by the server's kind or by open steps", () => {
  expect(waitsOnHuman({ needsYou: "decision" })).toBe(true);
  expect(waitsOnHuman({ needsYou: null, steps: view() })).toBe(true);
  expect(waitsOnHuman({ needsYou: null, steps: view(), held: true })).toBe(
    false,
  );
  expect(waitsOnHuman({ needsYou: null })).toBe(false);
  // The server's kind still counts on a held ticket.
  expect(waitsOnHuman({ needsYou: "problem", held: true })).toBe(true);
});

test("a card shows its steps with a waiting kind or open steps, not for information alone", () => {
  const v = view({ open: 0, done: 2 });
  expect(stepsOnCard({ needsYou: "merge", steps: v })).toBe(v);
  expect(stepsOnCard({ needsYou: "problem", steps: v })).toBe(v);
  expect(stepsOnCard({ needsYou: "information", steps: v })).toBeNull();
  expect(stepsOnCard({ needsYou: null, steps: v })).toBeNull();
  const open = view();
  expect(stepsOnCard({ needsYou: null, steps: open })).toBe(open);
  expect(stepsOnCard({ needsYou: null, steps: open, held: true })).toBeNull();
});

test("done and dropped both count as finished, in the one summary and the one count", () => {
  expect(finishedCount(view())).toBe(2);
  expect(stepsSummary(view())).toBe("3 things for you to do, 2 done");
  expect(stepsSummary(view({ total: 1, done: 1, dropped: 0 }))).toBe(
    "1 thing for you to do, 1 done",
  );
});

test("every kind maps to the one key notifications and search use", () => {
  const kinds: [NeedsYouKind, string][] = [
    ["decision", "question"],
    ["merge", "merge_gate"],
    ["problem", "stop"],
    ["information", "information"],
    ["your_steps", "human_steps"],
  ];
  for (const [kind, key] of kinds) expect(needKey(kind)).toBe(key);
});

test("the steps of a flow come from its own needs entry", () => {
  const entry = (flow: string, steps: HumanStepsView | null): NeedsEntry =>
    ({
      repo: "alpha",
      issue: 12,
      kind: "human_steps",
      flow,
      steps,
    }) as unknown as NeedsEntry;
  const mine = view();
  const snap = {
    needs: {
      top: [],
      rest: {},
      entries: [entry("12-a", null), entry("12-b", mine)],
    },
  } as unknown as Snapshot;
  expect(stepsOfFlow(snap, "alpha", 12, "12-b")).toBe(mine);
  expect(stepsOfFlow(snap, "alpha", 12, "12-a")).toBeNull();
  expect(stepsOfFlow(snap, "beta", 12, "12-b")).toBeNull();
});
