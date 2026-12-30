// `stage:` searches the card's column, not the flow's own stage.
import { fireEvent, screen } from "@testing-library/react";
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

beforeEach(() => {
  vi.useFakeTimers();
  vi.setSystemTime(new Date("2026-12-04T12:00:00Z"));
});

afterEach(resetTower);

const cards = () =>
  screen
    .queryAllByTestId(/^card-/)
    .map((e) => e.dataset.testid)
    .sort();

async function search(text: string) {
  fireEvent.change(screen.getByRole("searchbox", { name: "Search" }), {
    target: { value: text },
  });
  await flush(400);
}

test("stage: finds the cards of a column, by either name of Not started", async () => {
  await openApp(
    new FakeTower(
      snapshotOf({
        tickets: {
          alpha: [
            // Not started.
            ticketRow({ issue: 1, needs_you: false }),
            // A failed launch with no flow.
            ticketRow({
              issue: 2,
              state: "launch_failed",
              registry_state: "launch_failed",
              ticket_state: "not_started",
              needs_you: true,
              needs_you_kind: "problem",
            }),
            // Declined as not for flow3.
            ticketRow({
              issue: 3,
              state: "launched",
              needs_you: true,
              needs_you_kind: "decision",
            }),
            // An ordinary stop.
            ticketRow({
              issue: 4,
              state: "launched",
              needs_you: true,
              needs_you_kind: "problem",
            }),
            // Running.
            ticketRow({ issue: 5, state: "launched", needs_you: false }),
          ],
        },
        flows: {
          alpha: [
            flowRow({
              issue: 3,
              stage: "worktree",
              status: "stopped",
              suitability: {
                state: "declined",
                reason: "it is an experiment",
                copy_prompt: "",
                text_sha: "abc",
              },
            }),
            flowRow({ issue: 4, stage: "fix", status: "stopped" }),
            flowRow({ issue: 5, stage: "worktree", status: "running" }),
          ],
        },
      }),
    ),
    "/board",
  );
  expect(cards()).toEqual([
    "card-alpha-1",
    "card-alpha-2",
    "card-alpha-3",
    "card-alpha-4",
    "card-alpha-5",
  ]);

  await search("stage:not_started");
  expect(cards()).toEqual(["card-alpha-1"]);

  await search("stage:queued");
  expect(cards()).toEqual(["card-alpha-1"]);

  await search("stage:error");
  expect(cards()).toEqual(["card-alpha-2", "card-alpha-3"]);
});
