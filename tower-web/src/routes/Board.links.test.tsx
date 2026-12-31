// The Board's cards as links to the ticket page, and the way back.
import { fireEvent, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import {
  FakeTower,
  flush,
  openApp,
  resetTower,
  snapshotOf,
  ticketRow,
} from "../test-tower";
import type { CommandRecord } from "../types";

beforeEach(() => {
  vi.useFakeTimers();
});
afterEach(resetTower);

const board = (priority = 30) =>
  snapshotOf({
    tickets: {
      alpha: [
        ticketRow({ issue: 12, title: "Walls", priority }),
        ticketRow({
          issue: 20,
          title: "House",
          kind: "epic",
          state: "ready_to_close",
          ticket_state: "ready_to_close",
          needs_you: true,
        }),
      ],
    },
  });

const card = (issue: number) =>
  within(screen.getByTestId(`card-alpha-${issue}`));
const pending = () => screen.queryByTestId("priority-pending-alpha-12");

async function click(el: HTMLElement) {
  fireEvent.click(el);
  await flush();
}

test("a card opens its ticket's page, and ‹ Board comes back to the same filters", async () => {
  const app = await openApp(new FakeTower(board()), "/board?q=wall");
  const before = app.at();
  const link = card(12).getByRole("link", { name: "#12 Walls" });
  expect(link).toHaveAttribute("href", "/ticket/alpha/12?q=wall");
  await click(link);
  expect(app.history.location.pathname).toBe("/ticket/alpha/12");
  expect(screen.queryByTestId("ticket-detail")).toBeNull();

  await click(screen.getByRole("link", { name: "‹ Board" }));
  expect(app.at()).toBe(before);
  expect(screen.getByRole("searchbox", { name: "Search" })).toHaveValue("wall");
  expect(screen.queryByTestId("ticket-detail")).toBeNull();
});

test("a card's Close and Hold buttons act without leaving the Board", async () => {
  const tower = new FakeTower(board());
  const app = await openApp(tower, "/board");
  const before = app.at();
  await click(card(20).getByRole("button", { name: "Close issue #20" }));
  expect(tower.sent).toEqual([
    { repo: "alpha", kind: "close_epic", payload: { issue: 20 } },
  ]);
  await click(card(12).getByRole("button", { name: "Hold" }));
  expect(tower.gets.some((g) => g.startsWith("/api/hold-preview?"))).toBe(true);
  expect(app.at()).toBe(before);
});

/** Sends priority 100 from #12's page, then goes back to the Board. */
async function sendFromPage() {
  const tower = new FakeTower(board());
  await openApp(tower, "/ticket/alpha/12");
  fireEvent.change(screen.getByLabelText("Priority for #12"), {
    target: { value: "100" },
  });
  await flush();
  expect(tower.sent).toEqual([
    {
      repo: "alpha",
      kind: "set_priority",
      payload: { issue: 12, priority: 100 },
    },
  ]);
  await click(screen.getByRole("link", { name: "‹ Board" }));
  expect(pending()).toBeInTheDocument();
  await flush(5001);
  expect(pending()).toBeInTheDocument();
  return tower;
}

test("a priority sent on the page is pending on the card until the snapshot agrees", async () => {
  const tower = await sendFromPage();
  tower.snapshot = board(100);
  await flush(5001);
  expect(pending()).toBeNull();
  expect(screen.getByTestId("priority-alpha-12")).toHaveTextContent("100");
});

test("a priority whose send fails stops being pending", async () => {
  const tower = await sendFromPage();
  const failed: CommandRecord = {
    id: "cmd1",
    kind: "set_priority",
    status: "error",
    detail: "no",
    submitted_at: "2026-12-01T10:00:00+00:00",
    finished_at: "2026-12-01T10:00:01+00:00",
    receipt_id: null,
    issue: 12,
  };
  tower.snapshot = { ...board(), commands: { alpha: [failed] } };
  await flush(5001);
  expect(pending()).toBeNull();
  expect(screen.getByTestId("priority-alpha-12")).toHaveTextContent("30");
});
