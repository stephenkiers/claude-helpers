import { act, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import type { Snapshot, Timings } from "./types";

const fast = {
  tick_ms: 45,
  read_ms: 41,
  poll_secs: 5,
  threshold_ms: 500,
  slow: false,
};
const FAST: Timings = { snapshot_ms: 38, repos: { alpha: fast } };
const SLOW: Timings = {
  snapshot_ms: 38,
  repos: { alpha: { ...fast, tick_ms: 700, read_ms: 640, slow: true } },
};
/** Over the threshold, but the server has not flagged it. */
const UNFLAGGED: Timings = {
  snapshot_ms: 38,
  repos: { alpha: { ...fast, read_ms: 640 } },
};
const SLOW_NAME = /^Monitor\s*!?\s*, slow reads$/;

const fetchMock = vi.fn();
let timings: Timings;
let shown: boolean;

function snapshot(): Snapshot {
  return {
    repos: ["alpha"],
    view: { repos: { alpha: { shown } } },
    flows: { alpha: [] },
    needs: { top: [], rest: {} },
    counts: {},
    orchestrators: {
      alpha: { alive: true, last_tick: null, last_error: null },
    },
    timings,
  };
}

/** The router is built when App is imported, so set the address first and import afresh. */
async function open(path: string) {
  window.history.replaceState(null, "", path);
  const { App } = await import("./App");
  render(<App />);
}

/** The top bar, once the snapshot has loaded and filled in the repo chips. */
async function loadedTopBar() {
  const bar = await screen.findByTestId("top-bar");
  await within(bar).findAllByText(/alpha/);
  return bar;
}

beforeEach(() => {
  vi.resetModules();
  timings = FAST;
  shown = true;
  fetchMock.mockReset();
  fetchMock.mockImplementation(async (url: unknown) => {
    const u = String(url);
    if (u.startsWith("/api/snapshot")) {
      return new Response(JSON.stringify(snapshot()));
    }
    if (u.startsWith("/api/disk") || u.startsWith("/api/check-queue")) {
      return new Response("[]");
    }
    return new Response("{}", { status: 404 });
  });
  vi.stubGlobal("fetch", fetchMock);
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  window.history.replaceState(null, "", "/");
});

test.each([
  ["/monitor/running", "page"],
  ["/board", null],
])(
  "the Monitor link follows the gear in the top bar at %s",
  async (path, current) => {
    await open(path);
    const bar = await loadedTopBar();
    const link = within(bar).getByRole("link", { name: "Monitor" });
    expect(bar.children[0]).toBe(
      within(bar).getByRole("link", { name: "Manage orchestrators" }),
    );
    expect(bar.children[1]).toBe(link);
    expect(link).toHaveTextContent(/^Monitor$/);
    expect(link.getAttribute("aria-current")).toBe(current);
  },
);

test.each([
  ["shown", true],
  ["hidden", false],
])(
  "a slow repo that is %s badges the Monitor link instead of a banner",
  async (_name, isShown) => {
    timings = SLOW;
    shown = isShown;
    await open("/board");
    const bar = await loadedTopBar();
    const link = within(bar).getByRole("link", { name: SLOW_NAME });
    expect(within(link).getByText("!")).toHaveAttribute("aria-hidden", "true");
    expect(link).toHaveAttribute("href", "/monitor/timings");
    const banners = screen
      .queryAllByRole("status")
      .filter((s) => /slow|took 640 ms/i.test(s.textContent ?? ""));
    expect(banners).toEqual([]);
  },
);

test("a repo over the threshold but not flagged slow gets no badge", async () => {
  timings = UNFLAGGED;
  await open("/board");
  const bar = await loadedTopBar();
  const link = within(bar).getByRole("link", { name: "Monitor" });
  expect(link).toHaveTextContent(/^Monitor$/);
  expect(link).toHaveAttribute("href", "/monitor/disk");
});

test("the badge goes away when a later snapshot is no longer slow", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  timings = SLOW;
  await open("/board");
  const bar = await loadedTopBar();
  const link = within(bar).getByRole("link", { name: SLOW_NAME });

  timings = FAST;
  await act(() => vi.advanceTimersByTimeAsync(5000));

  await waitFor(() => expect(link).toHaveAccessibleName("Monitor"));
  expect(link).toHaveAttribute("href", "/monitor/disk");
});
