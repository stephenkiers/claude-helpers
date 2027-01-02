// How a card looks: dimming when blocked, the left bar, narrow tags and the priority badge's place.
import { screen, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import {
  FakeTower,
  flowRow,
  openApp,
  resetTower,
  snapshotOf,
  ticketRow,
} from "../test-tower";
import type { Hold, NeedsYouKind, Snapshot } from "../types";

beforeEach(() => {
  vi.useFakeTimers();
  vi.setSystemTime(new Date("2026-12-04T12:00:00Z"));
});

afterEach(resetTower);

const show = (snapshot: Snapshot) => openApp(new FakeTower(snapshot), "/board");
const card = (issue: number) => screen.getByTestId(`card-alpha-${issue}`);
const box = (issue: number) =>
  card(issue).querySelector<HTMLElement>("[data-marker]") as HTMLElement;

test("a blocked card dims its title and time but not its chip, and has no bar", async () => {
  const asks = { needs_you: true, needs_you_kind: "decision" } as const;
  await show(
    snapshotOf({
      flows: { alpha: [flowRow({ issue: 1 }), flowRow({ issue: 2 })] },
      tickets: {
        alpha: [
          ticketRow({
            issue: 1,
            state: "launched",
            ...asks,
            blocked: true,
            requires: [{ issue: 40, met: false, why: "open", title: "Forty" }],
          }),
          ticketRow({ issue: 2, state: "launched" }),
        ],
      },
    }),
  );
  expect(box(1)).toHaveAttribute("data-marker", "blocked");
  expect(box(1).style.borderLeftColor).toBe("transparent");
  const title = within(card(1)).getByText("Ticket 1");
  expect(title.closest(".opacity-60")).not.toBeNull();
  const time = screen.getByTestId("in-state-alpha-1");
  expect(time.closest(".opacity-60")).not.toBeNull();
  const chip = screen.getByTestId("blocked-alpha-1");
  expect(chip.closest(".opacity-60")).toBeNull();
  expect(chip.querySelector(".opacity-60")).toBeNull();
  expect(card(2).querySelector(".opacity-60")).toBeNull();
});

test("an information card has a dashed left bar in the information colour", async () => {
  await show(
    snapshotOf({
      tickets: {
        alpha: [
          ticketRow({
            issue: 30,
            state: "launched",
            needs_you: true,
            needs_you_kind: "information",
          }),
        ],
      },
    }),
  );
  expect(box(30)).toHaveAttribute("data-marker", "information");
  expect(box(30).style.borderLeftStyle).toBe("dashed");
  expect(box(30).style.borderLeftColor).toBe("var(--st-information-bar)");
});

// The decision in #1541: a split that only waits for Start is not something that needs you, so its card has no bar.
test("a startable split parent's card has no bar", async () => {
  await show(
    snapshotOf({
      flows: {
        alpha: [
          flowRow({
            issue: 30,
            stage: "plan",
            status: "stopped",
            split_into: [31],
            split: {
              parent: 30,
              flow: "30-thing-aaaa",
              started: false,
              can_start: true,
              closed: false,
              depends_unknown: false,
              parts: [
                {
                  issue: 31,
                  title: "First part",
                  state: "not_queued",
                  blocked_by: [],
                },
              ],
            },
          }),
        ],
      },
    }),
  );
  expect(box(30)).toHaveAttribute("data-marker", "none");
  expect(box(30).style.borderLeftColor).toBe("transparent");
});

test("decision, merge and your-steps cards have a solid left bar in their colour", async () => {
  const table: [number, NeedsYouKind, string][] = [
    [1, "decision", "var(--st-decision-bar)"],
    [2, "merge", "var(--st-merge-bar)"],
    [3, "your_steps", "var(--st-decision-bar)"],
  ];
  await show(
    snapshotOf({
      tickets: {
        alpha: table.map(([issue, kind]) =>
          ticketRow({ issue, needs_you: true, needs_you_kind: kind }),
        ),
      },
    }),
  );
  for (const [issue, kind, colour] of table) {
    expect(box(issue)).toHaveAttribute("data-marker", kind);
    expect(box(issue).style.borderLeftStyle).toBe("solid");
    expect(box(issue).style.borderColor).toBe("");
    expect(box(issue).style.borderLeftColor).toBe(colour);
  }
});

test("a held tag is an icon in Not started and plain text in other columns", async () => {
  const hold = (issue: number): Hold => ({
    id: `ticket-${issue}`,
    repo: "alpha",
    scope: "ticket",
    target: issue,
    reason: "waiting on a design call",
    placed_at: "2026-12-03T10:00:00Z",
    placed_by: "human",
  });
  await show(
    snapshotOf({
      flows: { alpha: [flowRow({ issue: 2, held_by: [hold(2)] })] },
      tickets: {
        alpha: [
          ticketRow({ issue: 1, held_by: [hold(1)] }),
          ticketRow({ issue: 2, state: "launched", held_by: [hold(2)] }),
        ],
      },
    }),
  );
  const columnOfCard = (key: string) =>
    within(screen.getByTestId(`column-${key}`));
  const narrow = columnOfCard("queued").getByTestId("held-alpha-1");
  expect(narrow.querySelector('[aria-hidden="true"]')).not.toBeNull();
  expect(narrow.querySelector(".sr-only")?.textContent).toBe("Held · ticket");
  expect(narrow).toHaveAttribute("title", "Held · ticket");

  const wide = columnOfCard("implement").getByTestId("held-alpha-2");
  expect(wide.children).toHaveLength(0);
  expect(wide).not.toHaveAttribute("title");
  expect(wide.textContent).toBe("Held · ticket");
});

test("the priority badge is in the card's last row, aligned to the end", async () => {
  await show(snapshotOf({ tickets: { alpha: [ticketRow({ issue: 1 })] } }));
  // jsdom has no layout: "last row, justified to the end" stands in for bottom right.
  const row = screen.getByTestId("priority-alpha-1").parentElement;
  expect(row).toHaveClass("justify-end");
  expect(box(1).lastElementChild).toBe(row);
});
