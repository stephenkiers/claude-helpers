// The ticket page's tabs: which one opens, what the URL keeps, and what each may fetch.
import { fireEvent, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import {
  asking,
  FakeTower,
  flowDetail,
  flowRow,
  flush,
  needsEntry,
  openApp,
  questionCard,
  resetTower,
  ticketRow,
} from "../../test-tower";
import type { NeedsEntry } from "../../types";

beforeEach(() => {
  vi.useFakeTimers();
});
afterEach(resetTower);

const NEW = "12-thing-bbbb";
const OLD = "12-thing-aaaa";

function tower(entries: NeedsEntry[]) {
  const t = new FakeTower(
    asking(entries, {
      tickets: {
        alpha: [ticketRow({ issue: 12, ticket_state: "running" })],
      },
      flows: {
        alpha: [
          flowRow({
            issue: 12,
            name: OLD,
            status: "stopped",
            stage: "review",
          }),
          flowRow({
            issue: 12,
            name: NEW,
            created: "2026-12-02T10:00:00+00:00",
          }),
        ],
      },
    }),
  );
  t.flows[NEW] = flowDetail({ name: NEW });
  t.flows[OLD] = flowDetail({
    name: OLD,
    stage: "review",
    status: "stopped",
    in_state_secs: 7200,
    total_secs: 10800,
    cost_usd: 4.5,
    shutdown_skip: "its worktree is gone",
  });
  return t;
}

const selected = () => screen.getByRole("tab", { selected: true });
const flowGets = (t: FakeTower) =>
  t.gets.filter((g) => g.startsWith("/api/flow?"));

test("open cards open Needs you with their count, and the flow is not fetched until Overview opens", async () => {
  const t = tower([
    needsEntry({ cards: ["q1", "q2", "q3"].map(questionCard) }),
  ]);
  const app = await openApp(t, "/ticket/alpha/12");
  expect(selected()).toHaveTextContent("Needs you (3)");
  expect(app.at()).toBe("/ticket/alpha/12?tab=needs");
  await flush(6000);
  expect(flowGets(t)).toEqual([]);

  fireEvent.click(screen.getByRole("tab", { name: "Overview" }));
  await flush();
  expect(app.at()).toBe("/ticket/alpha/12?tab=overview");
  expect(flowGets(t).length).toBeGreaterThan(0);
});

test("with nothing waiting it opens on Overview", async () => {
  await openApp(tower([]), "/ticket/alpha/12");
  expect(selected()).toHaveTextContent("Overview");
});

test("the tab in the URL wins over the default", async () => {
  await openApp(tower([needsEntry()]), "/ticket/alpha/12?tab=journal");
  expect(selected()).toHaveTextContent("Journal");
});

test("answering the last card does not switch tabs", async () => {
  const t = tower([needsEntry()]);
  const app = await openApp(t, "/ticket/alpha/12");
  t.snapshot = { ...t.snapshot, needs: { top: [], rest: {}, entries: [] } };
  await flush(5001);
  expect(selected()).toHaveTextContent(/^Needs you$/);
  expect(app.at()).toBe("/ticket/alpha/12?tab=needs");
});

test("typed text survives a tab change", async () => {
  await openApp(tower([needsEntry()]), "/ticket/alpha/12");
  fireEvent.change(screen.getByRole("textbox", { name: /reply/i }), {
    target: { value: "half a thought" },
  });
  fireEvent.click(screen.getByRole("tab", { name: "Journal" }));
  await flush();
  expect(screen.queryByRole("textbox", { name: /reply/i })).toBeNull();
  fireEvent.click(screen.getByRole("tab", { name: /Needs you/ }));
  await flush();
  expect(screen.getByRole("textbox", { name: /reply/i })).toHaveValue(
    "half a thought",
  );
});

test("Overview's summary is the chosen run's, and follows the choice", async () => {
  const t = tower([]);
  t.queue = [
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
      flow: { repo: "alpha", name: NEW },
      behind: null,
    } as never,
  ];
  const app = await openApp(t, `/ticket/alpha/12?tab=overview&flow=${OLD}`);
  const text = (id: string) => screen.queryByTestId(id)?.textContent ?? null;
  expect(text("detail-state")).toBe("review / stopped");
  expect(text("detail-in-state")).toContain("2h");
  expect(text("detail-total")).toContain("3h");
  expect(text("detail-cost")).toBe("$4.50");
  expect(text("detail-tests")).toBeNull();
  expect(text("detail-shutdown-skip")).toContain("its worktree is gone");

  fireEvent.change(screen.getByRole("combobox", { name: "Run" }), {
    target: { value: NEW },
  });
  await flush();
  expect(app.at()).toBe(`/ticket/alpha/12?tab=overview&flow=${NEW}`);
  expect(text("detail-state")).toBe("implement / running");
  expect(text("detail-in-state")).toContain("5m");
  expect(text("detail-total")).toContain("1h 55m");
  expect(text("detail-cost")).toBe("$0.75");
  expect(text("detail-tests")).toContain("Tests: running");
  expect(text("detail-shutdown-skip")).toBeNull();
});
