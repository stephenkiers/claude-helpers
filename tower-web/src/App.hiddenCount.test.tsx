// The app gives each repo chip its own count of hidden tickets that need you.
import { screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import {
  FakeTower,
  openApp,
  resetTower,
  snapshotOf,
  ticketRow,
} from "./test-tower";

beforeEach(() => {
  vi.useFakeTimers();
  vi.setSystemTime(new Date("2026-12-04T12:00:00Z"));
});

afterEach(resetTower);

// Must fail if App stops passing hiddenCounts to RepoChips.
test("a hidden repo's chip counts its tickets that need you", async () => {
  const asks = {
    state: "launched",
    needs_you: true,
    needs_you_kind: "decision",
  } as const;
  await openApp(
    new FakeTower(
      snapshotOf({
        repos: ["alpha", "beta", "gamma"],
        view: {
          repos: { beta: { shown: false }, gamma: { shown: false } },
        },
        tickets: {
          beta: [
            ticketRow({ issue: 1, ...asks }),
            ticketRow({ issue: 2, ...asks }),
            ticketRow({ issue: 3, ...asks, blocked: true }),
            ticketRow({ issue: 4, ...asks, state: "removed" }),
            ticketRow({ issue: 5, state: "launched", needs_you: false }),
          ],
          gamma: [ticketRow({ issue: 6, ...asks })],
        },
      }),
    ),
    "/board",
  );

  expect(screen.getByTestId("hidden-count-beta")).toHaveAttribute(
    "title",
    "2 tickets need you in this hidden repo",
  );
  expect(screen.getByTestId("hidden-count-gamma")).toHaveAttribute(
    "title",
    "1 ticket needs you in this hidden repo",
  );
  expect(screen.queryByTestId("hidden-count-alpha")).toBeNull();
});
