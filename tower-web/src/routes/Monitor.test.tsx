import { render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import type { Snapshot, Timings } from "../types";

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
const SLOW_SENTENCE =
  "Reading flow status for alpha took 640 ms; the limit is 500 ms (10% of the 5 s between checks).";

const fetchMock = vi.fn();

function stubFetch(timings: Timings) {
  const snapshot: Snapshot = {
    repos: ["alpha"],
    view: { repos: {} },
    flows: { alpha: [] },
    needs: { top: [], rest: {} },
    counts: {},
    orchestrators: {
      alpha: { alive: true, last_tick: null, last_error: null },
    },
    timings,
  };
  fetchMock.mockImplementation(async (url: unknown) => {
    const u = String(url);
    if (u.startsWith("/api/snapshot")) {
      return new Response(JSON.stringify(snapshot));
    }
    if (u.startsWith("/api/disk") || u.startsWith("/api/check-queue")) {
      return new Response("[]");
    }
    return new Response("{}", { status: 404 });
  });
}

/** The router is built when App is imported, so set the address first and import afresh. */
async function open(path: string, timings: Timings = FAST) {
  stubFetch(timings);
  window.history.replaceState(null, "", path);
  const { App } = await import("../App");
  render(<App />);
}

const requested = () => fetchMock.mock.calls.map((c) => String(c[0]));

const monitorNav = () =>
  screen.findByRole("navigation", { name: "Monitor sections" });

const content = {
  disk: () => screen.findByText("No worktrees found for the repos shown."),
  running: () => screen.findByRole("heading", { name: "Running flows" }),
  lineup: () => screen.findByTestId("check-lineup"),
  timings: () => screen.findByText("No slow reads right now."),
};

beforeEach(() => {
  vi.resetModules();
  fetchMock.mockReset();
  vi.stubGlobal("fetch", fetchMock);
});

afterEach(() => {
  vi.unstubAllGlobals();
  window.history.replaceState(null, "", "/");
});

test("/monitor ends at /monitor/disk", async () => {
  await open("/monitor");
  await content.disk();
  expect(window.location.pathname).toBe("/monitor/disk");
});

test.each(["disk", "running", "lineup", "timings"] as const)(
  "/monitor/%s renders its sub-tab under the four section links",
  async (tab) => {
    await open(`/monitor/${tab}`);
    expect(await content[tab]()).toBeInTheDocument();
    const links = within(await monitorNav()).getAllByRole("link");
    expect(links.map((l) => l.textContent)).toEqual([
      "Disk",
      "Running",
      "Lineup",
      "Timings",
    ]);
  },
);

test("the Timings link carries the badge while a repo is slow", async () => {
  await open("/monitor/disk", SLOW);
  await content.disk();
  expect(
    within(await monitorNav()).getByRole("link", {
      name: /^Timings\s*, slow reads$/,
    }),
  ).toBeInTheDocument();
});

test("the Timings link has no badge when no repo is slow", async () => {
  await open("/monitor/disk");
  await content.disk();
  const link = within(await monitorNav()).getByRole("link", {
    name: "Timings",
  });
  expect(link).toHaveTextContent(/^Timings$/);
});

test("the timings text appears on /monitor/timings", async () => {
  await open("/monitor/timings", SLOW);
  await waitFor(() =>
    expect(document.body).toHaveTextContent(SLOW_SENTENCE),
  );
});

test.each([
  [
    "/",
    async () => {
      const bar = await screen.findByTestId("top-bar");
      await within(bar).findAllByText(/alpha/);
    },
  ],
  ["/board", () => screen.findByTestId("filters")],
])("the timings text is absent at %s", async (path, loaded) => {
  await open(path, SLOW);
  await loaded();
  expect(document.body).not.toHaveTextContent(
    /took 640 ms|tick 700 ms|Snapshot: 38 ms/,
  );
});

test.each(["running", "timings"] as const)(
  "/monitor/%s requests neither disk usage nor the check queue",
  async (tab) => {
    await open(`/monitor/${tab}`);
    await content[tab]();
    expect(
      requested().filter((u) => /^\/api\/(disk|check-queue)/.test(u)),
    ).toEqual([]);
  },
);

test("/monitor/disk requests disk usage but not the check queue", async () => {
  await open("/monitor/disk");
  await content.disk();
  expect(requested()).toContain("/api/disk?repo=alpha");
  expect(requested().filter((u) => u.startsWith("/api/check-queue"))).toEqual(
    [],
  );
});
