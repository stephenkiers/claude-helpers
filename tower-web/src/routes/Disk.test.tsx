// Assumed interface (the implementer writes routes/Disk.tsx, and adds to api.ts / types.ts):
//
//   export function Disk(): JSX.Element        // props-less named export, rendered by App.tsx
//
//   Renders inside a TanStack QueryClientProvider (the tests provide one). All network goes through global
//   fetch via api.ts. Assumed additions:
//     types.ts: export interface DiskRow { flow: string | null; issue: number | null; worktree: string;
//                 gone: boolean; size_kb: number | null; build_dirs: Record<string, number | null>;
//                 status: string | null; stage: string | null; in_state_secs: number;
//                 suggestion: string; du_error?: string }
//     api.ts:   getDisk(repo: string): Promise<DiskRow[]>   // GET /api/disk?repo=<repo>, bare JSON array
//   (shape from scripts/tower/disk.py report; suggestion is one of "keep" | "remove" | "drop build output" | "gone".)
//
// Rendering contract:
//   - The repo list comes from GET /api/snapshot (`repos`). A <select> with accessible name /repo/i; the first
//     repo is selected initially; changing it fetches /api/disk?repo=<repo>.
//   - A <table> with column headers "Flow", "Issue", "Size", "Status", "Suggestion". One body row per DiskRow.
//   - Rows are sorted by size_kb, largest first, regardless of server order; rows whose size_kb is null go last.
//   - The suggestion text of each row appears in its row.
//   - The row shows the flow name (or its issue number when flow is null) and its worktree path is in the row.
//   - There is NO delete control: no button or link whose name matches /delete|remove|clean|rm\b/i. The view is
//     a report; the "remove" suggestion is plain text.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, expect, test, vi } from "vitest";
import { Disk } from "./Disk";

function disk(
  flow: string,
  size: number | null,
  suggestion: string,
  over = {},
) {
  return {
    flow,
    issue: Number.parseInt(flow, 10),
    worktree: `/work/${flow}`,
    gone: suggestion === "gone",
    size_kb: size,
    build_dirs: {},
    status: "running",
    stage: "implement",
    in_state_secs: 100,
    suggestion,
    ...over,
  };
}

const ALPHA = [
  disk("11-small-aaaa", 1000, "keep"),
  disk("12-huge-bbbb", 900000, "remove", { status: "done" }),
  disk("13-unknown-cccc", null, "keep", { du_error: "du timed out" }),
  disk("14-medium-dddd", 50000, "drop build output", {
    status: "waiting_human",
  }),
  disk("15-vanished-eeee", 0, "gone"),
];
const BETA = [disk("21-beta-only-ffff", 5, "keep")];

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

const fetchMock = vi.fn();

beforeEach(() => {
  fetchMock.mockReset();
  fetchMock.mockImplementation(async (url: unknown) => {
    const u = String(url);
    if (u.startsWith("/api/snapshot")) {
      return json({
        repos: ["alpha", "beta"],
        view: { repos: {} },
        flows: {},
        needs: { top: [], rest: {} },
        counts: {},
      });
    }
    if (u.startsWith("/api/disk")) {
      const repo = new URL(u, "http://x").searchParams.get("repo");
      return json(repo === "beta" ? BETA : ALPHA);
    }
    return json({ error: `unexpected ${u}` }, 404);
  });
  vi.stubGlobal("fetch", fetchMock);
});

function ui() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return (
    <QueryClientProvider client={client}>
      <Disk />
    </QueryClientProvider>
  );
}

async function bodyRows(): Promise<HTMLElement[]> {
  const table = await screen.findByRole("table");
  await screen.findByText(/12-huge-bbbb/);
  return within(table).getAllByRole("row").slice(1);
}

test("table has the report columns", async () => {
  render(ui());
  const table = await screen.findByRole("table");
  for (const name of ["Flow", "Issue", "Size", "Status", "Suggestion"]) {
    expect(
      within(table).getByRole("columnheader", { name }),
    ).toBeInTheDocument();
  }
});

test("rows are sorted by size, largest first, unknown size last", async () => {
  render(ui());
  const rows = await bodyRows();
  const order = [
    "12-huge",
    "14-medium",
    "11-small",
    "15-vanished",
    "13-unknown",
  ];
  expect(rows).toHaveLength(5);
  order.forEach((name, i) => {
    expect(rows[i]).toHaveTextContent(name);
  });
});

test("each row shows its suggestion", async () => {
  render(ui());
  const rows = await bodyRows();
  expect(rows[0]).toHaveTextContent("remove");
  expect(rows[1]).toHaveTextContent("drop build output");
  expect(rows[2]).toHaveTextContent("keep");
  expect(rows[3]).toHaveTextContent("gone");
});

test("there is no delete control", async () => {
  render(ui());
  await bodyRows();
  const names = [
    ...screen.queryAllByRole("button"),
    ...screen.queryAllByRole("link"),
  ].map((e) => e.textContent ?? "");
  for (const n of names) expect(n).not.toMatch(/delete|remove|clean|rm\b/i);
});

test("the first repo is fetched initially", async () => {
  render(ui());
  await bodyRows();
  expect(fetchMock.mock.calls.map((c) => String(c[0]))).toContain(
    "/api/disk?repo=alpha",
  );
});

test("repo picker switches to another repo's report", async () => {
  const user = userEvent.setup();
  render(ui());
  await bodyRows();
  await user.selectOptions(
    await screen.findByRole("combobox", { name: /repo/i }),
    "beta",
  );
  expect(await screen.findByText(/21-beta-only-ffff/)).toBeInTheDocument();
  expect(screen.queryByText(/12-huge-bbbb/)).not.toBeInTheDocument();
});

test("a repo with no worktrees says so", async () => {
  fetchMock.mockImplementation(async (url: unknown) => {
    const u = String(url);
    if (u.startsWith("/api/snapshot")) {
      return json({
        repos: ["alpha"],
        view: { repos: {} },
        flows: {},
        needs: { top: [], rest: {} },
        counts: {},
      });
    }
    if (u.startsWith("/api/disk")) return json([]);
    return json({ error: `unexpected ${u}` }, 404);
  });
  render(ui());
  expect(
    await screen.findByText("No worktrees found for this repo."),
  ).toBeInTheDocument();
});

test("a slow report shows a loading row", async () => {
  fetchMock.mockImplementation(async (url: unknown) => {
    const u = String(url);
    if (u.startsWith("/api/snapshot")) {
      return json({
        repos: ["alpha"],
        view: { repos: {} },
        flows: {},
        needs: { top: [], rest: {} },
        counts: {},
      });
    }
    return new Promise<Response>(() => {});
  });
  render(ui());
  expect(await screen.findByText("Measuring worktrees...")).toBeInTheDocument();
});
