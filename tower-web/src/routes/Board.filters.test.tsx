// The Board's filters and the order of its cards.
import { fireEvent, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import {
  FakeTower,
  flowRow,
  flush,
  openApp,
  resetTower,
  snapshotOf,
  ticketRow,
} from "../test-tower";
import type { TicketRow } from "../types";

beforeEach(() => {
  vi.useFakeTimers();
  vi.setSystemTime(new Date("2026-12-04T12:00:00Z"));
});

afterEach(resetTower);

const launched = (over: Partial<TicketRow> & { issue: number }) =>
  ticketRow({ state: "launched", needs_you: false, ...over });

// 1: priority 10 raised to 80. 2: 65, needs you. 3: 30, blocking and needs you. 4: 90, blocked. 5: 30, blocking.
const snapshot = snapshotOf({
  flows: {
    alpha: [
      flowRow({ issue: 1, priority: 10, epic: "#100 Walls" }),
      flowRow({ issue: 2, priority: 65, status: "waiting_human" }),
      flowRow({ issue: 3, priority: 30, status: "waiting_human" }),
      flowRow({ issue: 4, priority: 90 }),
      flowRow({
        issue: 5,
        priority: 30,
        created: "2026-11-30T10:00:00+00:00",
      }),
    ],
  },
  tickets: {
    alpha: [
      launched({
        issue: 1,
        priority: 10,
        priority_reason: { own: 10, effective: 80, inherited_from: [4] },
      }),
      launched({
        issue: 2,
        priority: 65,
        needs_you: true,
        needs_you_kind: "decision",
      }),
      launched({
        issue: 3,
        needs_you: true,
        needs_you_kind: "decision",
        blocking: true,
        blocks: [4],
      }),
      launched({
        issue: 4,
        priority: 90,
        blocked: true,
        requires: [{ issue: 3, met: false, why: "open" }],
      }),
      launched({ issue: 5, blocking: true, blocks: [4] }),
    ],
  },
});

const show = (url = "/board") => openApp(new FakeTower(snapshot), url);
const filters = () => within(screen.getByTestId("filters"));
const slider = () => filters().getByLabelText("Minimum priority");
const box = () => filters().getByLabelText("Minimum priority number");

/** The issues on the Board, top to bottom; every card here is in implement. */
const issues = () =>
  screen
    .queryAllByTestId(/^card-/)
    .map((e) => Number(e.dataset.testid?.replace("card-alpha-", "")));

async function toggle(label: string) {
  fireEvent.click(filters().getByLabelText(label));
  await flush();
}

test("cards are in order of effective priority, ties oldest first", async () => {
  await show();
  expect(issues()).toEqual([4, 1, 2, 5, 3]);
});

test("the minimum priority uses the effective value and lands in the URL", async () => {
  const app = await show();
  fireEvent.change(slider(), { target: { value: "70" } });
  expect(issues()).toEqual([4, 1]);
  await flush(400);
  expect(app.at()).toBe("/board?minPriority=70");
  expect(box()).toHaveValue(70);
});

test("the number box can be cleared and retyped, and applies on Enter or on leaving it", async () => {
  await show("/board?minPriority=70");
  expect(issues()).toEqual([4, 1]);

  fireEvent.change(box(), { target: { value: "" } });
  expect(box()).toHaveValue(null);
  expect(issues()).toEqual([4, 1]);
  fireEvent.change(box(), { target: { value: "85" } });
  expect(issues()).toEqual([4, 1]);
  fireEvent.keyDown(box(), { key: "Enter" });
  await flush();
  expect(issues()).toEqual([4]);
  expect(slider()).toHaveValue("85");

  fireEvent.change(box(), { target: { value: "" } });
  fireEvent.blur(box());
  await flush();
  expect(issues()).toHaveLength(5);
  expect(slider()).toHaveValue("0");
});

test("the toggles combine", async () => {
  await show();
  await toggle("Needs me only");
  expect(issues()).toEqual([2, 3]);
  await toggle("Blocking");
  expect(issues()).toEqual([3]);
  await toggle("Needs me only");
  expect(issues()).toEqual([5, 3]);
  await toggle("Blocking");
  await toggle("Blocked");
  expect(issues()).toEqual([4]);
  expect(screen.queryByTestId("board-empty")).toBeNull();
});

test.each([
  ["Needs me only", /not listed as needing you/],
  ["Blocking", /never listed as blocking/],
])("%s with Blocked shows nothing and says why", async (label, why) => {
  await show();
  await toggle("Blocked");
  await toggle(label);
  expect(issues()).toEqual([]);
  const empty = screen.getByTestId("board-empty");
  expect(empty).toHaveTextContent(`No tickets match: ${label}, Blocked.`);
  expect(empty).toHaveTextContent(why);
});

test("Clear filters resets every filter", async () => {
  const app = await show(
    "/board?q=ticket&epic=%23100+Walls&minPriority=70&needsMe=true&blocking=true&blocked=true",
  );
  expect(issues()).toEqual([]);
  fireEvent.click(filters().getByRole("button", { name: "Clear filters" }));
  await flush(400);
  expect(issues()).toHaveLength(5);
  expect(app.at()).toBe("/board");
  expect(filters().getByRole("searchbox", { name: "Search" })).toHaveValue("");
  expect(filters().getByLabelText("Epic")).toHaveValue("");
  expect(slider()).toHaveValue("0");
  expect(box()).toHaveValue(null);
  for (const label of ["Needs me only", "Blocking", "Blocked"])
    expect(filters().getByLabelText(label)).not.toBeChecked();
  expect(filters().queryByRole("button", { name: "Clear filters" })).toBeNull();
});

test("there is no Order control and no Add ticket form", async () => {
  await show();
  expect(screen.queryByLabelText("Order")).toBeNull();
  expect(screen.queryByRole("button", { name: /add/i })).toBeNull();
  expect(screen.getByText(/ask Claude to add it to Tower/)).toBeInTheDocument();
});
