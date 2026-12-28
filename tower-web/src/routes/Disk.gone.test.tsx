import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import type { DiskRow } from "../types";
import { Disk } from "./Disk";

const NONE = "No worktrees found for the repos shown.";
const ALL_GONE = "No current worktrees: every worktree here is gone.";
const MEASURING = "Measuring worktrees...";

function row(flow: string, gone: boolean, status = "done"): DiskRow {
  return {
    flow,
    issue: Number.parseInt(flow, 10),
    worktree: `/work/${flow}`,
    gone,
    size_kb: gone ? 0 : 1000,
    build_dirs: {},
    status,
    stage: "implement",
    in_state_secs: 100,
    suggestion: gone ? "gone" : "keep",
  };
}

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

const SNAPSHOT = {
  repos: ["alpha"],
  view: { repos: {} },
  flows: {},
  needs: { top: [], rest: {} },
  counts: {},
};

function renderDisk(
  disk: () => Response,
  snapshot: () => Promise<Response> = async () => json(SNAPSHOT),
) {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: unknown) =>
      String(url).startsWith("/api/snapshot") ? snapshot() : disk(),
    ),
  );
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  render(
    <QueryClientProvider client={client}>
      <Disk />
    </QueryClientProvider>,
  );
}

afterEach(() => {
  vi.unstubAllGlobals();
});

test("gone rows are hidden until the toggle is pressed", async () => {
  renderDisk(() =>
    json([
      row("11-live-aaaa", false, "running"),
      row("12-merged-bbbb", true),
      row("13-stuck-cccc", true, "waiting_human"),
    ]),
  );
  const toggle = await screen.findByRole("button", { name: /gone worktree/ });
  expect(toggle).toHaveTextContent("2 gone worktrees, 1 not finished");
  expect(toggle).toHaveAttribute("aria-expanded", "false");
  expect(screen.queryAllByText(/11-live-aaaa/)).not.toHaveLength(0);
  expect(screen.queryAllByText(/12-merged-bbbb/)).toHaveLength(0);
  expect(screen.queryAllByText(/13-stuck-cccc/)).toHaveLength(0);

  fireEvent.click(toggle);

  expect(toggle).toHaveAttribute("aria-expanded", "true");
  expect(screen.queryAllByText(/12-merged-bbbb/)).not.toHaveLength(0);
  expect(screen.queryAllByText(/13-stuck-cccc/)).not.toHaveLength(0);
});

test("one finished gone row is singular and has no unfinished count", async () => {
  renderDisk(() =>
    json([row("11-live-aaaa", false, "running"), row("12-merged-bbbb", true)]),
  );
  const toggle = await screen.findByRole("button", { name: /gone worktree/ });
  expect(toggle).toHaveTextContent(/1 gone worktree(?!s)/);
  expect(toggle).not.toHaveTextContent("not finished");
});

test("there is no toggle when no row is gone", async () => {
  renderDisk(() => json([row("11-live-aaaa", false, "running")]));
  await screen.findAllByText(/11-live-aaaa/);
  expect(
    screen.queryByRole("button", { name: /gone worktree/ }),
  ).not.toBeInTheDocument();
});

test("when every row is gone it says so, not that none were found", async () => {
  renderDisk(() => json([row("12-merged-bbbb", true)]));
  expect(await screen.findByText(ALL_GONE)).toBeInTheDocument();
  expect(screen.queryByText(NONE)).not.toBeInTheDocument();
});

test("before the snapshot answers it is measuring, not empty", () => {
  renderDisk(
    () => json([]),
    () => new Promise<Response>(() => {}),
  );
  expect(screen.getByText(MEASURING)).toBeInTheDocument();
  expect(screen.queryByText(NONE)).not.toBeInTheDocument();
});

test("a failed report shows the error, not that none were found", async () => {
  renderDisk(() => json({ error: "disk report broke" }, 500));
  expect(await screen.findByText("disk report broke")).toBeInTheDocument();
  expect(screen.queryByText(NONE)).not.toBeInTheDocument();
});
