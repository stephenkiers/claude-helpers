// #1513 T20: question, human steps and merge-gate cards offer Put away; the typed-note confirm says what it
// drops and sends what the person looked at.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import type { HumanStepsView, NeedsEntry, QuestionCard } from "../types";
import { TicketRow } from "./TicketRow";

const TOKEN = "0a1b2c3d4e5f";

/** What Tower's needs.put_away sends for a flow that may be put away. */
const PUT_AWAY: NonNullable<NeedsEntry["put_away"]> = {
  can: true,
  why: "",
  command: "flow3 abandon 12 --repo alpha",
  drops: {
    status: "stopped",
    questions: [{ id: "q1", text: "Which store should hold it?" }],
    pr: 4711,
    steps: [{ id: "aaaa1111", text: "Sign the form" }],
    panel_waiting: false,
    agents: [{ role: "reviewer", pid: 4242, verified: true }],
    unknown: [],
    merged_hint: false,
    token: TOKEN,
  },
  merged_command: "",
};

const CARD: QuestionCard = {
  id: "q1",
  status: "open",
  kind: "approach",
  stage: "plan",
  ticket: { issue: 12, title: "Ticket", purpose: "Purpose", stage: "plan" },
  decision: "Which store should hold it?",
  why: "Context q1",
  options: [
    { id: "a", label: "Alpha", consequence: "does a" },
    { id: "b", label: "Beta", consequence: "does b" },
  ],
  experts: [],
  recommended: "a",
  themes: [],
  similar: [],
};

const STEPS: HumanStepsView = {
  gate: "before_build",
  total: 1,
  done: 0,
  dropped: 0,
  open: 1,
  steps_only: false,
  notes: [],
  proposal: null,
  steps: [
    {
      id: "aaaa1111",
      text: "Sign the form",
      asks: null,
      when: "before_build",
      source: "issue",
      status: "open",
      reason: null,
      via: null,
      ticked_in_issue: false,
      in_issue: true,
      has_result: false,
      can_reopen: false,
      stale: false,
    },
  ],
};

function row(over: Partial<NeedsEntry>) {
  const entry: NeedsEntry = {
    repo: "alpha",
    issue: 12,
    kind: "decision",
    status: "waiting_human",
    priority: 30,
    cards: [],
    waiting_secs: 60,
    title: "Ticket twelve",
    flow: "12-ticket-aaaa",
    stage: "plan",
    since: "2026-12-01T10:00:00+00:00",
    reason: null,
    followups: [],
    waited_on_by: [],
    put_away: PUT_AWAY,
    ...over,
  };
  return (
    <QueryClientProvider client={client}>
      <TicketRow entry={entry} worktree={null} expanded onToggle={() => {}} />
    </QueryClientProvider>
  );
}

let client: QueryClient;
let posts: { kind: string; payload: Record<string, unknown> }[];

beforeEach(() => {
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  posts = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      const json = (body: unknown, status = 200) =>
        new Response(JSON.stringify(body), { status });
      if (init?.method === "POST" && url === "/api/command") {
        posts.push(JSON.parse(String(init.body)));
        return json({ id: "cmd-1" });
      }
      if (url.startsWith("/api/command?"))
        return json({ id: "cmd-1", status: "ok", receipt_id: "cmd-1" });
      if (url.startsWith("/api/receipt"))
        return json({
          command: "cmd-1",
          issue: 12,
          ok: true,
          cards: [],
          proposal: {
            action: {
              kind: "abandon",
              label: "Put away",
              effect: "Closes it.",
              recommended: false,
            },
            heard: "drop it",
            saved: false,
            why: "",
          },
        });
      return json({ error: "not found" }, 404);
    }),
  );
});

afterEach(() => {
  vi.unstubAllGlobals();
  localStorage.clear();
});

test.each<{ name: string; over: Partial<NeedsEntry> }>([
  {
    name: "question",
    over: { kind: "decision", status: "waiting_human", cards: [CARD] },
  },
  {
    name: "human steps",
    over: { kind: "your_steps", status: "human_steps", steps: STEPS },
  },
  {
    name: "merge gate",
    over: {
      kind: "merge",
      status: "merge_gate",
      stage: "ship",
      head: "abc1234def",
    },
  },
])("a $name card shows a Put away button", ({ over }) => {
  render(row(over));
  expect(screen.getByRole("button", { name: "Put away" })).toBeInTheDocument();
});

test("the typed-note confirm lists what is dropped and sends the token", async () => {
  render(
    row({
      kind: "problem",
      status: "stopped",
      stage: "fix",
      reason: "check failed",
    }),
  );
  await userEvent.type(screen.getByLabelText(/Or say what to do/), "drop it");
  await userEvent.click(
    screen.getByRole("button", { name: "Suggest an action" }),
  );
  const proposal = await screen.findByTestId("note-proposal");
  for (const words of [
    "Which store should hold it?",
    "4711",
    "Sign the form",
    "reviewer",
  ])
    expect(proposal).toHaveTextContent(words);

  await userEvent.click(within(proposal).getByRole("button", { name: /^Yes/ }));
  const sent = () => posts.filter((p) => p.kind === "abandon");
  await waitFor(() => expect(sent()).toHaveLength(1));
  expect(sent()[0]?.payload).toMatchObject({
    issue: 12,
    yes: true,
    expect: TOKEN,
  });
  expect(sent()[0]?.payload.drop_steps).toBeUndefined();
});
