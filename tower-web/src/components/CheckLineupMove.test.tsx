import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { TOKEN_KEY } from "../api";
import { CheckLineup } from "./CheckLineup";

let rows: unknown[];
let limits: unknown[];
let record: Record<string, unknown>;
let moveStatus = 200;
const fetchMock = vi.fn();

function reply(body: unknown, status = 200) {
  return {
    ok: status < 400,
    status,
    statusText: status < 400 ? "OK" : "Conflict",
    json: async () => body,
  };
}

function row(over: Record<string, unknown>) {
  return {
    repo: "owner.alpha",
    label: "fast",
    worktree: "/work/alpha-7",
    state: "waiting",
    position: 1,
    priority: "normal",
    limit: 1,
    waiting_secs: 10,
    running_secs: null,
    flow: null,
    behind: null,
    key: "owner.alpha",
    ticket: "0000000001.json",
    enqueued: 1,
    band: 0,
    moved: false,
    movable: true,
    tower_repo: "alpha",
    typical_secs: null,
    ceiling_secs: null,
    ...over,
  };
}

function limit(over: Record<string, unknown> = {}) {
  return {
    repo: "alpha",
    value: 1,
    source: "default",
    editable: true,
    reason: "",
    min: 0,
    max: 8,
    ...over,
  };
}

function posts(url: string) {
  return fetchMock.mock.calls.filter(
    (c) => c[0] === url && (c[1] as RequestInit)?.method === "POST",
  );
}

function body(call: unknown[]) {
  return JSON.parse(String((call[1] as RequestInit).body));
}

function show(props: Parameters<typeof CheckLineup>[0] = {}) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  render(
    <QueryClientProvider client={client}>
      <CheckLineup {...props} />
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  rows = [];
  limits = [];
  record = { id: "c1", status: "ok", detail: null };
  moveStatus = 200;
  fetchMock.mockReset();
  fetchMock.mockImplementation(async (url: string, init?: RequestInit) => {
    if (url === "/api/check-queue/move" && init?.method === "POST")
      return moveStatus === 200
        ? reply({ id: "c1", repo: "alpha" })
        : reply({ error: "no orchestrator running" }, moveStatus);
    if (url === "/api/check-queue/limit" && init?.method === "POST")
      return reply({ id: "c2" });
    if (url.startsWith("/api/command?")) return reply(record);
    if (url === "/api/check-queue/limits") return reply(limits);
    return reply(rows);
  });
  vi.stubGlobal("fetch", fetchMock);
  sessionStorage.setItem(TOKEN_KEY, "tok");
});

afterEach(() => {
  vi.unstubAllGlobals();
  sessionStorage.clear();
});

const twoWaiters = () => [
  row({ label: "first", worktree: "/w/a", position: 1 }),
  row({
    label: "second",
    worktree: "/w/b",
    position: 2,
    ticket: "0000000002.json",
    enqueued: 2,
  }),
];

test("buttons appear only on movable waiting rows, and edges are disabled", async () => {
  rows = [
    row({
      state: "running",
      position: null,
      movable: false,
      waiting_secs: null,
      running_secs: 5,
      ticket: "0000000000.json",
    }),
    ...twoWaiters(),
    row({
      label: "legacy",
      position: 3,
      movable: false,
      ticket: "0000000003.json",
    }),
    row({
      label: "nocontrols",
      position: 4,
      tower_repo: null,
      ticket: "0000000004.json",
    }),
  ];
  show();
  await screen.findByTestId("lineup-running");
  const waiting = screen.getAllByTestId("lineup-waiting");
  expect(
    within(screen.getByTestId("lineup-running")).queryByRole("button"),
  ).toBeNull();
  const first = within(waiting[0] as HTMLElement);
  expect(first.getByRole("button", { name: "Move to front" })).toBeDisabled();
  expect(first.getByRole("button", { name: "Up" })).toBeDisabled();
  expect(first.getByRole("button", { name: "Down" })).toBeEnabled();
  const second = within(waiting[1] as HTMLElement);
  expect(second.getByRole("button", { name: "Up" })).toBeEnabled();
  expect(second.getByRole("button", { name: "Down" })).toBeEnabled();
  expect(within(waiting[2] as HTMLElement).queryByRole("button")).toBeNull();
  expect(within(waiting[3] as HTMLElement).queryByRole("button")).toBeNull();
});

test("Up posts the move and refreshes the queue", async () => {
  rows = twoWaiters();
  show();
  const second = within(
    (await screen.findAllByTestId("lineup-waiting"))[1] as HTMLElement,
  );
  const before = fetchMock.mock.calls.filter(
    (c) => c[0] === "/api/check-queue",
  ).length;
  await userEvent.click(second.getByRole("button", { name: "Up" }));
  await waitFor(() => expect(posts("/api/check-queue/move")).toHaveLength(1));
  expect(body(posts("/api/check-queue/move")[0] as unknown[])).toEqual({
    key: "owner.alpha",
    ticket: "0000000002.json",
    enqueued: 2,
    to: "up",
  });
  await waitFor(() =>
    expect(
      fetchMock.mock.calls.filter((c) => c[0] === "/api/check-queue").length,
    ).toBeGreaterThan(before),
  );
});

test("a short-lane waiter moves within its own lane and posts the short-lane key", async () => {
  rows = [
    row({ label: "suite", worktree: "/w/m", position: 1, lane: "main" }),
    row({
      label: "spec-a",
      worktree: "/w/a",
      position: 1,
      lane: "short",
      key: "owner.alpha.short",
      ticket: "0000000005.json",
      enqueued: 5,
    }),
    row({
      label: "spec-b",
      worktree: "/w/b",
      position: 2,
      lane: "short",
      key: "owner.alpha.short",
      ticket: "0000000006.json",
      enqueued: 6,
    }),
  ];
  show();
  const waiting = await screen.findAllByTestId("lineup-waiting");
  const main = within(waiting[0] as HTMLElement);
  expect(main.getByRole("button", { name: "Down" })).toBeDisabled();
  expect(main.queryByTestId("lineup-short")).toBeNull();
  const specB = within(waiting[2] as HTMLElement);
  expect(specB.getByTestId("lineup-short")).toHaveTextContent("short");
  await userEvent.click(specB.getByRole("button", { name: "Up" }));
  await waitFor(() => expect(posts("/api/check-queue/move")).toHaveLength(1));
  expect(body(posts("/api/check-queue/move")[0] as unknown[])).toEqual({
    key: "owner.alpha.short",
    ticket: "0000000006.json",
    enqueued: 6,
    to: "up",
  });
});

test("crossing a gate check asks first; Cancel sends nothing, Move anyway sends", async () => {
  rows = [
    row({ label: "merge-gate", priority: "gate", band: 1, position: 1 }),
    row({
      label: "second",
      position: 2,
      ticket: "0000000002.json",
      enqueued: 2,
    }),
  ];
  show();
  const second = within(
    (await screen.findAllByTestId("lineup-waiting"))[1] as HTMLElement,
  );
  await userEvent.click(second.getByRole("button", { name: "Move to front" }));
  expect(second.getByTestId("move-confirm")).toHaveTextContent(
    "This delays a merge gate check. Move anyway?",
  );
  await userEvent.click(second.getByRole("button", { name: "Cancel" }));
  expect(posts("/api/check-queue/move")).toHaveLength(0);
  expect(second.queryByTestId("move-confirm")).toBeNull();
  await userEvent.click(second.getByRole("button", { name: "Move to front" }));
  await userEvent.click(second.getByRole("button", { name: "Move anyway" }));
  await waitFor(() => expect(posts("/api/check-queue/move")).toHaveLength(1));
  expect(body(posts("/api/check-queue/move")[0] as unknown[]).to).toBe("front");
});

test("a ceiling risk names the waiter and still needs confirmation", async () => {
  rows = [
    row({
      flow: { repo: "alpha", name: "7-x", issue: 7, title: null },
      waiting_secs: 590,
      position: 1,
      typical_secs: 100,
      ceiling_secs: 600,
    }),
    row({
      label: "second",
      position: 2,
      ticket: "0000000002.json",
      enqueued: 2,
      typical_secs: 100,
      ceiling_secs: 600,
    }),
  ];
  show();
  const second = within(
    (await screen.findAllByTestId("lineup-waiting"))[1] as HTMLElement,
  );
  await userEvent.click(second.getByRole("button", { name: "Up" }));
  const confirm = second.getByTestId("move-confirm");
  expect(confirm).toHaveTextContent(
    "This may push #7 past the wait limit (10m 0s), after which it runs unqueued.",
  );
  expect(confirm).not.toHaveTextContent("merge gate");
  expect(posts("/api/check-queue/move")).toHaveLength(0);
});

test("a refused move shows the record detail inline", async () => {
  rows = twoWaiters();
  record = { id: "c1", status: "error", detail: "already running" };
  show();
  const second = within(
    (await screen.findAllByTestId("lineup-waiting"))[1] as HTMLElement,
  );
  await userEvent.click(second.getByRole("button", { name: "Up" }));
  expect(await second.findByText("already running")).toBeInTheDocument();
});

test("a 409 from the POST shows its message inline", async () => {
  rows = twoWaiters();
  moveStatus = 409;
  show();
  const second = within(
    (await screen.findAllByTestId("lineup-waiting"))[1] as HTMLElement,
  );
  await userEvent.click(second.getByRole("button", { name: "Up" }));
  expect(
    await second.findByText("no orchestrator running"),
  ).toBeInTheDocument();
});

test("a dry run says it was recorded, not applied", async () => {
  rows = twoWaiters();
  record = { id: "c1", status: "dry_run", detail: null };
  show();
  const second = within(
    (await screen.findAllByTestId("lineup-waiting"))[1] as HTMLElement,
  );
  await userEvent.click(second.getByRole("button", { name: "Up" }));
  expect(
    await second.findByText("Dry run: recorded, not applied"),
  ).toBeInTheDocument();
});

test("the moved badge shows on moved rows", async () => {
  rows = [row({ moved: true })];
  show();
  expect(await screen.findByTestId("lineup-moved")).toHaveTextContent("moved");
});

test("an editable limit saves a valid value and rejects bad ones", async () => {
  limits = [limit({ source: "repo-file", value: 2 })];
  show();
  const header = await screen.findByTestId("limit-header");
  expect(header).toHaveTextContent("alpha: 2 at a time");
  expect(header).toHaveTextContent("repo file");
  expect(header).toHaveTextContent(
    "A new limit applies to checks queued after the change. Waiting checks keep the limit they queued with.",
  );
  const input = screen.getByRole("spinbutton");
  await userEvent.clear(input);
  await userEvent.type(input, "9");
  await userEvent.click(screen.getByRole("button", { name: "Save" }));
  expect(
    screen.getByText(/Enter a whole number from 0 to 8/),
  ).toBeInTheDocument();
  await userEvent.clear(input);
  await userEvent.type(input, "1.5");
  await userEvent.click(screen.getByRole("button", { name: "Save" }));
  expect(posts("/api/check-queue/limit")).toHaveLength(0);
  await userEvent.clear(input);
  await userEvent.type(input, "3");
  await userEvent.click(screen.getByRole("button", { name: "Save" }));
  await waitFor(() => expect(posts("/api/check-queue/limit")).toHaveLength(1));
  expect(body(posts("/api/check-queue/limit")[0] as unknown[])).toEqual({
    repo: "alpha",
    value: 3,
  });
});

test("saving 0 warns first", async () => {
  limits = [limit()];
  show();
  const input = await screen.findByRole("spinbutton");
  await userEvent.clear(input);
  await userEvent.type(input, "0");
  await userEvent.click(screen.getByRole("button", { name: "Save" }));
  expect(
    screen.getByText(/0 means checks bypass the queue and run at once/),
  ).toBeInTheDocument();
  expect(posts("/api/check-queue/limit")).toHaveLength(0);
  await userEvent.click(screen.getByRole("button", { name: "Save 0" }));
  await waitFor(() => expect(posts("/api/check-queue/limit")).toHaveLength(1));
  expect(body(posts("/api/check-queue/limit")[0] as unknown[]).value).toBe(0);
});

test("a read-only limit shows its reason and no input; a hidden repo's limit is hidden", async () => {
  limits = [
    limit({
      editable: false,
      reason: "set by CLAUDE_CHECK_MAX_CONCURRENT",
      source: "env",
    }),
    limit({ repo: "beta" }),
  ];
  show({ hidden: (r) => r === "beta", repos: ["alpha", "beta"] });
  const header = await screen.findByTestId("limit-header");
  expect(header).toHaveTextContent("environment variable");
  expect(header).toHaveTextContent("set by CLAUDE_CHECK_MAX_CONCURRENT");
  expect(screen.queryByRole("spinbutton")).toBeNull();
  expect(screen.queryByText(/beta:/)).toBeNull();
});
