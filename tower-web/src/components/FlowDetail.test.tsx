import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { TOKEN_KEY } from "../api";
import type { FlowDetail as Detail } from "../types";
import { FlowDetail } from "./FlowDetail";

const NOW = new Date("2026-12-04T12:00:00Z");

function detail(over: Partial<Detail> = {}): Detail {
  return {
    name: "7-alpha-seven-aaaa",
    repo: "alpha",
    issue: 7,
    title: "Alpha seven",
    stage: "implement",
    status: "running",
    review_round: 0,
    sendbacks: 0,
    cost_usd: 0.75,
    created: "2026-12-04T10:00:00+00:00",
    last_activity: "2026-12-04T11:55:00+00:00",
    total_secs: 6900,
    in_state_secs: 300,
    alive: true,
    priority: "high",
    epic: null,
    worktree: "/work/alpha-7",
    branch: "flow3/7-alpha-seven",
    base: "main",
    pr: null,
    head: "0123456789abcdef0123",
    stages: [
      {
        stage: "worktree",
        run: 1,
        start: "2026-12-04T10:00:00+00:00",
        end: "2026-12-04T10:00:10+00:00",
        outcome: "done",
        duration_secs: 10,
        cost_usd: 0,
        calls: 0,
      },
      {
        stage: "implement",
        run: 1,
        start: "2026-12-04T11:00:00+00:00",
        end: null,
        outcome: null,
        duration_secs: null,
        cost_usd: 0.75,
        calls: 2,
      },
    ],
    journal: [
      { ts: "2026-12-04T11:50:00+00:00", text: "Newest entry." },
      { ts: "2026-12-04T10:00:10+00:00", text: "Worktree ready." },
    ],
    calls: [
      {
        ts: "2026-12-04T11:05:00+00:00",
        stage: "implement",
        role: "implementer",
        label: "u1",
        model: "sonnet",
        duration_secs: 12,
        turns: 4,
        cost_usd: 0.5,
        ok: true,
      },
      {
        ts: "2026-12-04T11:06:00+00:00",
        stage: "implement",
        role: "implementer",
        label: "u2",
        model: "haiku",
        duration_secs: 3,
        turns: 1,
        cost_usd: 0.25,
        ok: false,
      },
    ],
    checks: [
      {
        ts: "2026-12-04T11:09:00+00:00",
        mode: "fast",
        ok: false,
        exit_code: 1,
        timed_out: false,
        duration_secs: 120,
        duration_estimated: true,
        waited: { ts: "2026-12-04T11:07:00+00:00", position: 2, limit: 1 },
        log: "001-fast-aaaa.log",
      },
    ],
    waits: [
      { ts: "2026-12-04T11:07:00+00:00", mode: "fast", position: 2, limit: 1 },
    ],
    heals: [],
    stops: [],
    stop: null,
    open_questions: [],
    answered_questions: [],
    ...over,
  };
}

const fetchMock = vi.fn();
let current: Detail | { error: string };
let failStatus = 0;
let queueRows: unknown[] = [];

function reply(body: unknown, status = 200) {
  return {
    ok: status < 400,
    status,
    statusText: "x",
    json: async () => body,
  };
}

function show() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  render(
    <QueryClientProvider client={client}>
      <FlowDetail repo="alpha" flow="7-alpha-seven-aaaa" />
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(NOW);
  failStatus = 0;
  queueRows = [];
  fetchMock.mockReset();
  fetchMock.mockImplementation(async (url: unknown) => {
    const u = String(url);
    if (u.startsWith("/api/flow-log"))
      return reply({
        name: "001-fast-aaaa.log",
        text: "FAILED test_x",
        truncated: false,
      });
    if (u === "/api/check-queue") return reply(queueRows);
    if (u.startsWith("/api/flow?")) return reply(current, failStatus || 200);
    return reply({});
  });
  vi.stubGlobal("fetch", fetchMock);
  sessionStorage.setItem(TOKEN_KEY, "tok");
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  sessionStorage.clear();
});

test("a running flow shows header, stage strip, journal newest first, collapsed calls and checks", async () => {
  current = detail();
  show();
  await screen.findByTestId("flow-detail");
  expect(screen.getByTestId("detail-priority")).toHaveTextContent("high");
  expect(screen.getByTestId("detail-state")).toHaveTextContent(
    "implement / running",
  );
  expect(screen.getByTestId("detail-total")).toHaveTextContent("1h 55m");
  expect(screen.getByTestId("detail-cost")).toHaveTextContent("$0.75");
  expect(screen.getByTestId("stage-implement-1")).toHaveAttribute(
    "aria-current",
    "step",
  );
  expect(screen.getByTestId("stage-worktree-1")).not.toHaveAttribute(
    "aria-current",
  );
  expect(screen.getByTestId("stage-worktree-1")).toHaveTextContent("10s");
  const rows = screen.getAllByTestId("journal-row");
  expect(rows[0]).toHaveTextContent("Newest entry.");
  expect(rows[0]?.querySelector("time")).toHaveTextContent("10 min ago");
  expect(rows[0]?.querySelector("time")?.getAttribute("title")).toBeTruthy();
  expect(screen.getByTestId("section-calls")).not.toHaveAttribute("open");
  expect(screen.getByTestId("calls-implement")).toHaveTextContent(
    "2 calls, $0.75",
  );
  expect(screen.getByTestId("check-waits")).toHaveTextContent("position 2");
  expect(screen.getByTestId("check-row")).toHaveTextContent("~2m 0s");
  expect(screen.getByText("/work/alpha-7")).toBeInTheDocument();
  expect(screen.getByText("0123456789ab")).toBeInTheDocument();
});

test("a check log opens on click", async () => {
  current = detail();
  show();
  fireEvent.click(await screen.findByText("View log"));
  expect(await screen.findByTestId("check-log")).toHaveTextContent(
    "FAILED test_x",
  );
  expect(
    fetchMock.mock.calls.some(
      (c) =>
        String(c[0]) ===
        "/api/flow-log?repo=alpha&flow=7-alpha-seven-aaaa&name=001-fast-aaaa.log",
    ),
  ).toBe(true);
});

test("a parked flow lists its open question with a link to Needs you, and past answers", async () => {
  current = detail({
    status: "waiting_human",
    stage: "plan",
    open_questions: [
      { id: "q1", kind: "risk", stage: "plan", decision: "Pick one?" },
    ],
    answered_questions: [
      {
        id: "q0",
        ts: "2026-12-04T09:00:00+00:00",
        stage: "plan",
        question: "Old?",
        answer: "yes",
        source: "human",
      },
    ],
  });
  show();
  expect(await screen.findByTestId("open-question")).toHaveTextContent(
    "Pick one?",
  );
  expect(
    screen.getByRole("link", { name: "Answer in Needs you" }),
  ).toHaveAttribute("href", "/");
  expect(screen.getByTestId("answered-question")).toHaveTextContent(
    "Old?: yes",
  );
});

test("a stopped flow shows the stop, its resume command and the heal", async () => {
  current = detail({
    status: "stopped",
    stops: [
      {
        ts: "2026-12-04T11:11:00+00:00",
        cls: "conflict",
        reason: "check fails",
        stage: "implement",
      },
    ],
    stop: {
      cls: "conflict",
      reason: "check fails",
      resume_command: "flow3 resume 7",
    },
    heals: [
      {
        ts: "2026-12-04T11:10:00+00:00",
        cause: "unit-shortfall",
        action: "retry on sonnet",
        model: "sonnet",
        commit: "abc123456789",
      },
    ],
  });
  show();
  expect(await screen.findByTestId("stop-row")).toHaveTextContent(
    "conflict: check fails",
  );
  expect(screen.getByTestId("resume-command")).toHaveTextContent(
    "flow3 resume 7",
  );
  expect(screen.getByTestId("heal-row")).toHaveTextContent(
    "unit-shortfall: retry on sonnet abc12345",
  );
});

test("a stopped flow has a Resume button that sends resume, and a running flow has none", async () => {
  current = detail({
    status: "stopped",
    stop: { cls: "conflict", reason: "check fails", resume_command: "x" },
  });
  show();
  fireEvent.click(await screen.findByRole("button", { name: "Resume" }));
  await waitFor(() => {
    const post = fetchMock.mock.calls.find(
      (c) => String(c[0]) === "/api/command",
    );
    if (!post) throw new Error("no command posted");
    expect(JSON.parse(String((post[1] as RequestInit).body))).toEqual({
      repo: "alpha",
      kind: "resume",
      payload: { issue: 7 },
    });
  });
});

test("a flow with no current stop offers no Resume", async () => {
  current = detail({
    stops: [
      {
        ts: "2026-12-04T11:11:00+00:00",
        cls: "check",
        reason: "old",
        stage: "implement",
      },
    ],
    stop: null,
  });
  show();
  await screen.findByTestId("stop-row");
  expect(screen.queryByRole("button", { name: "Resume" })).toBeNull();
});

test("a done flow with a PR links the PR and derives the issue link", async () => {
  current = detail({
    stage: "done",
    status: "done",
    pr: "https://github.com/acme/alpha/pull/3",
    stages: [
      {
        stage: "merge",
        run: 1,
        start: "2026-12-04T11:00:00+00:00",
        end: "2026-12-04T11:30:00+00:00",
        outcome: "done",
        duration_secs: 1800,
        cost_usd: 0.1,
        calls: 1,
      },
    ],
  });
  show();
  await screen.findByTestId("flow-detail");
  expect(
    screen.getByRole("link", { name: "https://github.com/acme/alpha/pull/3" }),
  ).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "#7" })).toHaveAttribute(
    "href",
    "https://github.com/acme/alpha/issues/7",
  );
  expect(screen.getByTestId("stage-merge-1")).not.toHaveAttribute(
    "aria-current",
  );
});

test("review rounds and send-backs are shown", async () => {
  current = detail({ stage: "fix", review_round: 2, sendbacks: 1 });
  show();
  expect(await screen.findByTestId("rounds")).toHaveTextContent(
    "review round 2, 1 send-back",
  );
});

test("an unreadable flow shows the server's error", async () => {
  current = { error: "flow state unreadable: ValueError" };
  failStatus = 422;
  show();
  await waitFor(() =>
    expect(screen.getByRole("alert")).toHaveTextContent(
      "flow state unreadable",
    ),
  );
});

function ticket(over: Record<string, unknown>) {
  return {
    repo: "owner.alpha",
    label: "fast",
    worktree: "/work/alpha-7",
    state: "running",
    position: null,
    priority: "normal",
    limit: 1,
    waiting_secs: null,
    running_secs: 180,
    flow: {
      repo: "alpha",
      name: "7-alpha-seven-aaaa",
      issue: 7,
      title: "Alpha seven",
    },
    behind: null,
    ...over,
  };
}

test("the drawer says tests are running when the flow has a running check", async () => {
  current = detail();
  queueRows = [ticket({})];
  show();
  expect(await screen.findByTestId("detail-tests")).toHaveTextContent(
    "Tests: running for 3m",
  );
});

test("the drawer says where a waiting check is in line and who is ahead", async () => {
  current = detail();
  queueRows = [
    ticket({
      state: "waiting",
      position: 2,
      running_secs: null,
      waiting_secs: 40,
      behind: { label: "fast", worktree: "/work/alpha-670", issue: 670 },
    }),
  ];
  show();
  expect(await screen.findByTestId("detail-tests")).toHaveTextContent(
    "Tests: waiting, 2nd in line (behind #670)",
  );
});

test("the drawer shows no tests line when the flow has no queued check", async () => {
  current = detail();
  queueRows = [
    ticket({ flow: { repo: "alpha", name: "other", issue: 9, title: "x" } }),
  ];
  show();
  await screen.findByTestId("flow-detail");
  expect(screen.queryByTestId("detail-tests")).toBeNull();
});
