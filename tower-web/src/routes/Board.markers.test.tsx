// What a card says about its ticket: the one marker, the neutral tags, and the count above the columns.
import { fireEvent, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import {
  asking,
  FakeTower,
  flowRow,
  flush,
  needsEntry,
  openApp,
  resetTower,
  snapshotOf,
  ticketRow,
} from "../test-tower";
import type { Hold, RequirementLink, Snapshot } from "../types";

beforeEach(() => {
  vi.useFakeTimers();
  vi.setSystemTime(new Date("2026-12-04T12:00:00Z"));
});

afterEach(resetTower);

const show = (snapshot: Snapshot) => openApp(new FakeTower(snapshot), "/board");
const box = (issue: number) =>
  screen
    .getByTestId(`card-alpha-${issue}`)
    .querySelector<HTMLElement>("[data-marker]") as HTMLElement;
const unmet = (issue: number, title: string): RequirementLink => ({
  issue,
  met: false,
  why: "open",
  title,
});
const cards = () =>
  screen.queryAllByTestId(/^card-/).map((e) => e.dataset.testid);

test("N need you leaves out blocked tickets, ignores the filters and matches Needs me only", async () => {
  const asks = { state: "launched", needs_you: true } as const;
  await show(
    asking([needsEntry({ issue: 1 }), needsEntry({ issue: 2 })], {
      flows: {
        alpha: [
          flowRow({ issue: 1, status: "waiting_human" }),
          flowRow({ issue: 2, status: "waiting_human" }),
          flowRow({ issue: 4 }),
        ],
      },
      tickets: {
        alpha: [
          ticketRow({ issue: 1, ...asks, needs_you_kind: "decision" }),
          ticketRow({
            issue: 2,
            ...asks,
            needs_you_kind: "decision",
            blocked: true,
            requires: [unmet(4, "Four")],
          }),
          ticketRow({
            issue: 3,
            needs_you: true,
            needs_you_kind: "problem",
            state: "launch_failed",
          }),
          ticketRow({ issue: 4, state: "launched", needs_you: false }),
        ],
      },
    }),
  );
  const count = screen.getByTestId("needs-you-count");
  expect(count).toHaveTextContent("2 need you");

  fireEvent.click(screen.getByLabelText("Needs me only"));
  await flush();
  expect(cards().sort()).toEqual(["card-alpha-1", "card-alpha-3"]);

  fireEvent.change(screen.getByRole("searchbox", { name: "Search" }), {
    target: { value: "nothing like this" },
  });
  await flush();
  expect(cards()).toEqual([]);
  expect(count).toHaveTextContent("2 need you");
});

test("a ticket that is not for flow3 asks for a decision and is not shown as a problem", async () => {
  await show(
    snapshotOf({
      flows: {
        alpha: [
          flowRow({
            issue: 1,
            status: "stopped",
            suitability: {
              state: "declined",
              reason: "an experiment",
              copy_prompt: "",
              text_sha: "abc",
            },
          }),
          flowRow({ issue: 2, status: "stopped" }),
        ],
      },
      tickets: {
        alpha: [1, 2].map((issue) =>
          ticketRow({
            issue,
            state: "launched",
            needs_you: true,
            needs_you_kind: "problem",
          }),
        ),
      },
    }),
  );
  const need = screen.getByTestId("need-alpha-1");
  expect(need).toHaveTextContent("?");
  expect(need).toHaveTextContent("Decide");
  expect(need).not.toHaveTextContent("Problem");
  expect(screen.getByTestId("not-fit-alpha-1")).toHaveTextContent(
    "not for flow3",
  );
  expect(box(1)).toHaveAttribute("data-marker", "decision");
  expect(box(1).getAttribute("style")).not.toContain("problem");

  // An ordinary stop is the problem one, with the border all round.
  expect(screen.getByTestId("need-alpha-2")).toHaveTextContent("Problem");
  expect(box(2)).toHaveAttribute("data-marker", "problem");
  // The full border, not just the left bar. jsdom keeps a var() colour only on
  // the border-color shorthand, so do not check borderTopColor.
  expect(box(2).style.borderColor).toBe("var(--st-problem-bar)");
  expect(box(2)).toHaveClass("border");
  // A decision card has only its left bar, so it has no border colour at all.
  expect(box(1).style.borderColor).toBe("");
});

test("the neutral tags render, and the epic tag links to the epic's page", async () => {
  const hold: Hold = {
    id: "ticket-1",
    repo: "alpha",
    scope: "ticket",
    target: 1,
    reason: "waiting on a design call",
    placed_at: "2026-12-03T10:00:00Z",
    placed_by: "human",
  };
  await show(
    snapshotOf({
      flows: {
        alpha: [flowRow({ issue: 1, epic: "#100 Walls", held_by: [hold] })],
      },
      tickets: {
        alpha: [
          ticketRow({
            issue: 1,
            state: "launched",
            epic: "#100 Walls",
            blocking: true,
            blocks: [7, 8],
          }),
          ticketRow({ issue: 2 }),
        ],
      },
    }),
  );
  expect(screen.getByTestId("blocks-alpha-1")).toHaveTextContent("Blocks 2");
  expect(screen.getByTestId("blocks-alpha-1")).toHaveAttribute(
    "title",
    "Blocks #7, #8",
  );
  expect(screen.getByTestId("held-alpha-1")).toHaveTextContent("Held · ticket");
  const epic = screen.getByTestId("epic-alpha-1");
  expect(epic).toHaveTextContent("epic #100");
  expect(epic).toHaveAttribute("href", "/ticket/alpha/100");
  for (const tag of ["blocks", "held", "epic", "set-aside", "not-fit"])
    expect(screen.queryByTestId(`${tag}-alpha-2`)).toBeNull();
});

test("a stop that needs nobody says so in a neutral tag and has no marker", async () => {
  const stopped = (issue: number) =>
    flowRow({ issue, status: "stopped", stage: "fix" });
  await show(
    snapshotOf({
      needs: {
        top: [],
        rest: {},
        entries: [],
        finished: [
          needsEntry({
            issue: 1,
            kind: "problem",
            status: "stopped",
            flow: "1-thing-aaaa",
          }),
        ],
        waiting: [
          needsEntry({
            issue: 2,
            kind: "problem",
            status: "stopped",
            flow: "2-thing-aaaa",
            waiting_on: 44,
          }),
        ],
      },
      flows: { alpha: [stopped(1), stopped(2)] },
      tickets: {
        alpha: [1, 2].map((issue) => ticketRow({ issue, state: "launched" })),
      },
    }),
  );
  expect(screen.getByTestId("set-aside-alpha-1")).toHaveTextContent(
    "Stopped, already finished",
  );
  expect(screen.getByTestId("set-aside-alpha-2")).toHaveTextContent(
    "Stopped, waiting on #44",
  );
  for (const issue of [1, 2]) {
    expect(screen.queryByTestId(`need-alpha-${issue}`)).toBeNull();
    expect(box(issue)).toHaveAttribute("data-marker", "none");
  }
  expect(screen.getByTestId("needs-you-count")).toHaveTextContent("0 need you");
});

test("the Blocked chip links to one blocker and lists several", async () => {
  await show(
    snapshotOf({
      flows: { alpha: [flowRow({ issue: 1 }), flowRow({ issue: 2 })] },
      tickets: {
        alpha: [
          ticketRow({
            issue: 1,
            state: "launched",
            blocked: true,
            requires: [unmet(40, "Forty")],
          }),
          ticketRow({
            issue: 2,
            state: "launched",
            blocked: true,
            // The blocked marker wins over the one that asks for you.
            needs_you: true,
            needs_you_kind: "decision",
            requires: [unmet(40, "Forty"), unmet(41, "Forty-one")],
          }),
          ticketRow({ issue: 40 }),
          ticketRow({ issue: 41 }),
        ],
      },
    }),
  );
  const one = screen.getByRole("link", { name: "Blocked by #40" });
  expect(one).toHaveAttribute("href", "/ticket/alpha/40");

  expect(screen.queryByTestId("need-alpha-2")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Blocked by 2 tickets" }));
  const list = within(screen.getByTestId("blocked-list-alpha-2"));
  expect(list.getAllByRole("link").map((a) => a.getAttribute("href"))).toEqual([
    "/ticket/alpha/40",
    "/ticket/alpha/41",
  ]);
});

test("a repo whose rows have no read-model fields shows a notice", async () => {
  await show(
    snapshotOf({
      repos: ["alpha", "beta"],
      tickets: {
        alpha: [ticketRow({ issue: 1 })],
        beta: [ticketRow({ issue: 2, needs_you: false })],
      },
    }),
  );
  const notices = screen.getAllByTestId("read-model-missing");
  expect(notices).toHaveLength(1);
  expect(notices[0]).toHaveTextContent("alpha");
});
