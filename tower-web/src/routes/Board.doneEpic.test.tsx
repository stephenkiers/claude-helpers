// A finished epic has no card on the Board.
import { screen, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import {
  FakeTower,
  openApp,
  resetTower,
  snapshotOf,
  ticketRow,
} from "../test-tower";

beforeEach(() => {
  vi.useFakeTimers();
  vi.setSystemTime(new Date("2026-12-04T12:00:00Z"));
});

afterEach(resetTower);

test("an epic shows only when it is ready to close, so a done epic has no card", async () => {
  await openApp(
    new FakeTower(
      snapshotOf({
        tickets: {
          alpha: [
            ticketRow({
              issue: 1,
              kind: "epic",
              state: "done",
              registry_state: "done",
              ticket_state: "done",
            }),
            ticketRow({ issue: 2, state: "launched", ticket_state: "done" }),
          ],
        },
      }),
    ),
    "/board",
  );

  const cards = screen.getAllByTestId(/^card-/);
  expect(cards.map((c) => c.dataset.testid)).toEqual(["card-alpha-2"]);
  expect(
    within(screen.getByTestId("column-done")).getByTestId("card-alpha-2"),
  ).toBeInTheDocument();
  expect(screen.queryByTestId("done-collapsed")).toBeNull();
});
