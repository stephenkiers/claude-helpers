// The Not started column folds, and remembers it.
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

const KEY = "tower:board:not-started-collapsed";

beforeEach(() => {
  vi.useFakeTimers();
  vi.setSystemTime(new Date("2026-12-04T12:00:00Z"));
});

afterEach(resetTower);

const show = () =>
  openApp(
    new FakeTower(
      snapshotOf({
        tickets: {
          alpha: [
            ticketRow({ issue: 1, title: "Paint walls", needs_you: false }),
            ticketRow({ issue: 2, title: "Fix roof", needs_you: false }),
          ],
        },
      }),
    ),
    "/board",
  );

const column = () => within(screen.getByTestId("column-queued"));
const heading = () => column().getByRole("button", { name: /^Not started/ });
const cards = () =>
  column()
    .queryAllByTestId(/^card-/)
    .map((e) => e.dataset.testid);

async function search(text: string) {
  fireEvent.change(screen.getByRole("searchbox", { name: "Search" }), {
    target: { value: text },
  });
  await flush(400);
}

test("folding hides the cards, keeps the count and survives a remount", async () => {
  const first = await show();
  expect(heading()).toHaveAttribute("aria-expanded", "true");
  expect(cards()).toHaveLength(2);

  fireEvent.click(heading());
  expect(cards()).toEqual([]);
  expect(heading()).toHaveAttribute("aria-expanded", "false");
  expect(heading()).toHaveAccessibleName("Not started (2)");

  first.unmount();
  await show();
  expect(cards()).toEqual([]);
  expect(heading()).toHaveAccessibleName("Not started (2)");

  fireEvent.click(heading());
  expect(cards()).toHaveLength(2);
});

test("a filter that matches opens a folded column without storing that", async () => {
  await show();
  fireEvent.click(heading());
  expect(localStorage.getItem(KEY)).toBe("true");

  await search("walls");
  expect(cards()).toEqual(["card-alpha-1"]);
  expect(heading()).toHaveAttribute("aria-expanded", "true");
  // Folding does nothing while the filter holds the column open.
  fireEvent.click(heading());
  expect(cards()).toEqual(["card-alpha-1"]);
  expect(localStorage.getItem(KEY)).toBe("true");

  await search("nothing like this");
  expect(heading()).toHaveAttribute("aria-expanded", "false");
  expect(heading()).toHaveAccessibleName("Not started (0)");

  await search("");
  expect(cards()).toEqual([]);
  expect(heading()).toHaveAttribute("aria-expanded", "false");
});
