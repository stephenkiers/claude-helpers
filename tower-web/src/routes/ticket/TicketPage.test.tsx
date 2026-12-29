// The ticket page for each kind of ticket: what it says, its header, and its Overview.
import { fireEvent, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import {
  asking,
  FakeTower,
  flowDetail,
  flowRow,
  flush,
  needsEntry,
  openApp,
  resetTower,
  snapshotOf,
  ticketRow,
} from "../../test-tower";
import type { LineupTicket, TicketRow } from "../../types";

beforeEach(() => {
  vi.useFakeTimers();
});
afterEach(resetTower);

const FLOW = "12-thing-aaaa";
const one = (row: Partial<TicketRow> = {}) => ({
  alpha: [ticketRow({ issue: 12, ...row })],
});
const state = () => screen.getByTestId("ticket-state");
const tab = (name: RegExp) => screen.getByRole("tab", { name });

test("a not-started ticket says so and has no run", async () => {
  const tower = new FakeTower(
    snapshotOf({ tickets: one({ ticket_state: "not_started" }) }),
  );
  await openApp(tower, "/ticket/alpha/12");
  expect(state()).toHaveTextContent("Not started");
  expect(screen.getByText("This ticket has no run yet.")).toBeInTheDocument();
  expect(screen.queryByTestId("ticket-cost")).toBeNull();
  fireEvent.click(tab(/Needs you/));
  await flush();
  expect(
    screen.getByText("This ticket has not started. Nothing is waiting on you."),
  ).toBeInTheDocument();
});

test("a launch-failed ticket shows the error and that it needs a requeue", async () => {
  const tower = new FakeTower(
    snapshotOf({
      tickets: one({
        state: "launch_failed",
        registry_state: "launch_failed",
        ticket_state: "not_started",
        needs_you: true,
        needs_you_kind: "problem",
        last_error: "worktree already exists",
      }),
    }),
  );
  await openApp(tower, "/ticket/alpha/12");
  expect(state()).toHaveTextContent("Launch failed");
  expect(tab(/Needs you/)).toHaveAttribute("aria-selected", "true");
  expect(screen.getByText(/It needs a requeue/)).toBeInTheDocument();
  expect(screen.getByText("worktree already exists")).toBeInTheDocument();
});

test("a running ticket's Overview has its run's state, times, cost, tests and shutdown lines", async () => {
  const tower = new FakeTower(
    snapshotOf({
      tickets: one({ ticket_state: "running", stage: "implement" }),
      flows: { alpha: [flowRow({ issue: 12, cost_usd: 0.75 })] },
    }),
  );
  tower.flows[FLOW] = flowDetail({ shutdown_skip: "its worktree is gone" });
  tower.queue = [
    {
      repo: "o.alpha",
      label: "check",
      worktree: null,
      state: "running",
      position: null,
      priority: "normal",
      limit: 1,
      waiting_secs: null,
      running_secs: 60,
      flow: { repo: "alpha", name: FLOW },
      behind: null,
    } as unknown as LineupTicket,
  ];
  await openApp(tower, "/ticket/alpha/12");
  expect(state()).toHaveTextContent("Running · implement");
  expect(tab(/Overview/)).toHaveAttribute("aria-selected", "true");
  expect(screen.getByTestId("detail-state")).toHaveTextContent(
    "implement / running",
  );
  expect(screen.getByTestId("detail-in-state")).toHaveTextContent("5m");
  expect(screen.getByTestId("detail-total")).toHaveTextContent("1h 55m");
  expect(screen.getByTestId("detail-cost")).toHaveTextContent("$0.75");
  expect(screen.getByTestId("detail-tests")).toHaveTextContent(
    "Tests: running",
  );
  expect(screen.getByTestId("detail-shutdown-skip")).toHaveTextContent(
    "its worktree is gone",
  );

  // Its check is over: the line goes.
  tower.queue = [];
  await flush(5001);
  expect(screen.queryByTestId("detail-tests")).toBeNull();
});

test("a done ticket says Done, offers no hold and no shutdown line", async () => {
  const tower = new FakeTower(
    snapshotOf({
      tickets: one({ ticket_state: "done", state: "done" }),
      flows: { alpha: [flowRow({ issue: 12, status: "done", stage: "done" })] },
    }),
  );
  tower.flows[FLOW] = flowDetail({
    status: "done",
    stage: "done",
    shutdown_skip: "its worktree is gone",
  });
  await openApp(tower, "/ticket/alpha/12");
  expect(state()).toHaveTextContent("Done");
  expect(screen.getByTestId("detail-state")).toHaveTextContent("done / done");
  expect(screen.queryByTestId("detail-shutdown-skip")).toBeNull();
  // The layout has a hold for the whole repo; the ticket's own is in its header.
  expect(
    within(screen.getByTestId("ticket-head")).queryByRole("button", {
      name: "Hold",
    }),
  ).toBeNull();
});

test("an epic lists its members; one that is ready can be closed", async () => {
  const tower = new FakeTower(
    snapshotOf({
      tickets: one({
        kind: "epic",
        ticket_state: "ready_to_close",
        needs_you: true,
        requires: [
          { issue: 13, title: "Walls", met: true, why: "closed", queued: true },
        ],
      }),
    }),
  );
  await openApp(tower, "/ticket/alpha/12");
  expect(state()).toHaveTextContent("Ready to close");
  const members = screen.getByTestId("head-requires");
  expect(members).toHaveTextContent("Members");
  expect(
    within(members).getByRole("link", { name: "#13 Walls" }),
  ).toHaveAttribute("href", "/ticket/alpha/13");
  fireEvent.click(screen.getByRole("button", { name: "Close issue #12" }));
  await flush();
  expect(tower.sent).toEqual([
    { repo: "alpha", kind: "close_epic", payload: { issue: 12 } },
  ]);
});

test("a hidden repo's cards stay off the page until Show this repo is used", async () => {
  const entries = [needsEntry()];
  const tower = new FakeTower(
    asking(entries, {
      view: { repos: { alpha: { shown: false } } },
      tickets: one({ ticket_state: "running", needs_you: true }),
    }),
  );
  await openApp(tower, "/ticket/alpha/12?tab=needs");
  expect(tab(/Needs you/)).toHaveTextContent(/^Needs you$/);
  expect(
    screen.getByText("This repo is hidden, so its cards are not shown."),
  ).toBeInTheDocument();
  expect(screen.queryByText("Question q1?")).toBeNull();

  fireEvent.click(screen.getByRole("button", { name: "Show this repo" }));
  tower.snapshot = { ...tower.snapshot, view: { repos: {} } };
  await flush(5001);
  expect(tower.posts).toEqual([
    { path: "/api/view", body: { repo: "alpha", shown: true } },
  ]);
  expect(screen.getByText("Question q1?")).toBeInTheDocument();
});

test("a flow with no ticket row still has a page", async () => {
  const tower = new FakeTower(
    snapshotOf({
      flows: { alpha: [flowRow({ issue: 12, title: "Adopted" })] },
    }),
  );
  tower.flows[FLOW] = flowDetail();
  await openApp(tower, "/ticket/alpha/12");
  expect(
    screen.getByRole("heading", { name: "#12 Adopted" }),
  ).toBeInTheDocument();
  expect(state()).toHaveTextContent("Running · implement");
  expect(screen.getByTestId("detail-state")).toBeInTheDocument();
});

test("an unknown ticket is said to be untracked, with its GitHub link", async () => {
  const tower = new FakeTower(
    snapshotOf({
      repo_meta: {
        alpha: { issue_url_base: "https://github.com/o/alpha/issues/" },
      } as never,
    }),
  );
  await openApp(tower, "/ticket/alpha/99");
  expect(
    screen.getByText("Tower does not track #99 in alpha."),
  ).toBeInTheDocument();
  expect(
    screen
      .getByRole("link", { name: "Open #99 on GitHub" })
      .getAttribute("href"),
  ).toMatch(/^https:\/\/github\.com\/o\/alpha\/issues\/+99$/);
  expect(screen.queryByRole("tablist")).toBeNull();
});

test("the header stays the same on every tab", async () => {
  const tower = new FakeTower(
    snapshotOf({
      tickets: one({
        ticket_state: "running",
        stage: "implement",
        priority_reason: { own: 30, effective: 80, inherited_from: [14] },
        requires: [
          { issue: 13, title: "Walls", met: true, why: "closed", queued: true },
        ],
        blocking: true,
        blocks: [14],
        held: true,
        held_by: [
          {
            id: "h1",
            repo: "alpha",
            scope: "ticket",
            target: 12,
            reason: "waiting for the release",
            placed_at: "2026-12-01T10:00:00+00:00",
            placed_by: "sam",
          },
        ],
      }),
      flows: {
        alpha: [
          flowRow({ issue: 12, cost_usd: 0.75 }),
          flowRow({
            issue: 12,
            name: "12-thing-0000",
            created: "2026-11-01T10:00:00+00:00",
            cost_usd: 1.5,
          }),
        ],
      },
    }),
  );
  tower.flows[FLOW] = flowDetail();
  await openApp(tower, "/ticket/alpha/12");
  for (const name of [/Needs you/, /Overview/, /Journal/]) {
    fireEvent.click(tab(name));
    await flush();
    expect(tab(name)).toHaveAttribute("aria-selected", "true");
    const head = within(screen.getByTestId("ticket-head"));
    const priority = head.getByTestId("detail-priority");
    expect(priority).toHaveTextContent("80");
    expect(head.getByText("raised from 30 by #14")).toBeInTheDocument();
    expect(head.getByTestId("ticket-state")).toHaveTextContent("Running");
    expect(head.getByTestId("ticket-cost")).toHaveTextContent(
      "$2.25 over all runs",
    );
    expect(head.getByTestId("head-requires")).toHaveTextContent("#13 Walls");
    expect(head.getByTestId("head-blocking")).toHaveTextContent("#14");
    expect(head.getByText(/waiting for the release/)).toBeInTheDocument();
    expect(head.getByRole("button", { name: "Release" })).toBeEnabled();
  }
});
