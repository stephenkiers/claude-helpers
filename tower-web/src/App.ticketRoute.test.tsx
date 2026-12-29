// /flow/<repo>/<flow> goes to the ticket page, and /ticket/<repo>/<issue> refuses a bad issue.
import { screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import {
  FakeTower,
  flowDetail,
  flowRow,
  flush,
  openApp,
  resetTower,
  snapshotOf,
} from "./test-tower";

beforeEach(() => {
  vi.useFakeTimers();
});
afterEach(resetTower);

const OLD = "12-thing-aaaa";

function tower() {
  const t = new FakeTower(
    snapshotOf({
      flows: {
        alpha: [
          flowRow({ issue: 12, name: OLD, status: "stopped" }),
          flowRow({
            issue: 12,
            name: "12-thing-bbbb",
            created: "2026-12-02T10:00:00+00:00",
          }),
          {
            name: "13-broken-cccc",
            repo: "alpha",
            status: "unreadable",
            error: "bad json",
          },
        ],
      },
    }),
  );
  t.flows[OLD] = flowDetail({ name: OLD, status: "stopped" });
  t.flows["13-broken-cccc"] = flowDetail({ name: "13-broken-cccc", issue: 13 });
  return t;
}

test("a flow page becomes its ticket's page with that run chosen, and Back skips it", async () => {
  const app = await openApp(tower(), "/board", `/flow/alpha/${OLD}`);
  expect(app.history.location.pathname).toBe("/ticket/alpha/12");
  expect(app.at()).toContain(`flow=${OLD}`);
  expect(screen.getByRole("combobox", { name: "Run" })).toHaveValue(OLD);
  expect(app.history.length).toBe(2);
  app.history.back();
  await flush();
  expect(app.at()).toBe("/board");
});

test.each(["13-broken-cccc", "99-gone-dddd"])(
  "the flow %s, which has no ticket to go to, keeps its own page",
  async (flow) => {
    const app = await openApp(tower(), `/flow/alpha/${flow}`);
    expect(app.at()).toBe(`/flow/alpha/${flow}`);
    expect(screen.getByRole("link", { name: "‹ Board" })).toBeInTheDocument();
    if (flow.startsWith("13"))
      expect(screen.getByTestId("detail-state")).toBeInTheDocument();
    else
      expect(screen.getByText(/Flow detail unavailable: /)).toBeInTheDocument();
  },
);

test.each(["abc", "0", "-3", "1.5"])(
  "the issue %s is not a ticket",
  async (issue) => {
    await openApp(tower(), `/ticket/alpha/${issue}`);
    expect(screen.getByText("No such ticket.")).toBeInTheDocument();
  },
);
