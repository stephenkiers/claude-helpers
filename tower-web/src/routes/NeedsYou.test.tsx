// Assumed interface (the implementer writes routes/NeedsYou.tsx, api.ts and types.ts to match):
//
//   export function NeedsYou(props: { snapshot: Snapshot }): JSX.Element
//
//   It renders inside a TanStack QueryClientProvider (the tests provide one). It calls api.ts (fetch), never
//   fetch directly. Snapshot is the /api/snapshot JSON from scripts/tower/server.py:
//     { repos: string[]; view: { repos: Record<string, { shown?: boolean }> };
//       flows: Record<string, unknown[]>;
//       needs: { top: NeedsEntry[]; rest: Record<repo, Record<kind, number>>; entries?: NeedsEntry[] };
//       counts: Record<string, unknown> }
//     NeedsEntry = { repo: string; issue: number; kind: "question" | "merge_gate" | "stop";
//                    priority: "urgent" | "high" | "normal" | "low"; cards: QuestionCard[];
//                    waiting_secs: number; title: string; flow: string; stage: string; since: string;
//                    reason: string | null }
//     (QuestionCard: see components/Card.test.tsx.)
//
// Rendering contract:
//   - Each entry (needs.entries, else needs.top) is a collapsible row with data-testid="ticket-<repo>-<issue>"
//     holding its title and its cards (via Card). Only the top row starts expanded; a row's header toggle is a
//     button with aria-expanded whose name contains the title (#681). A collapsed row's body stays mounted
//     but hidden.
//   - Entries of a repo that the view hides (view.repos[repo].shown === false) are NOT rendered unless the
//     entry's priority is "urgent". The component filters itself; it does not rely on the server having done it.
//   - Question entry: one textbox with accessible name /reply/i and a button named "Send reply". Sending POSTs
//     /api/command {repo, kind: "reply", payload: {issue, text}} via api.postCommand. From the send until the
//     receipt exists, the textbox and the Send button are disabled. The receipt is fetched with
//     api.getReceipt(repo, id), polled at an interval of 1 second or less while it answers 404; when it
//     arrives the box is enabled again (cleared) and the receipt is shown: for each receipt card, its question
//     text and its answer (or "open" when after === "open").
//   - An option's "Select this option" button (inside the option's group, named by its label) POSTs kind
//     "answer_option", payload {issue, card: card.id, option: option.id}.
//   - Merge gate entry: buttons "Merge", "Send back" and "Stop" and a textbox with name /notes/i. They POST
//     kind "merge", payload {issue, action: "merge" | "send_back" | "stop", notes?: <trimmed notes>}.
//     "Merge" first turns into "Confirm merge" / "Cancel"; only "Confirm merge" posts. "Send back" is disabled
//     until the notes are non-empty. Once a decision is accepted every decision button is disabled; a refused
//     POST shows the error (role=alert) and offers the buttons again.
//   - Stop entry: shows entry.reason and a button "Resume" that POSTs kind "resume", payload {issue}; disabled
//     once sent.
//   - snapshot.orchestrators[repo] not alive, or with last_error, shows one folded notice per repo with how to start it.
//   - After a receipt, cards the receipt reports as still "open" stay on screen.
//   - An option with needs_text sends a reply "<card>: <option> — <text>" (flow3's fast path needs an exact
//     "card: option" line, so text goes through the reply path).
//   - Every entry is a row; there is no needs-rest counts block on this tab (#681).
//   - The copy button is named "Copy command to open this flow in Claude"; its visible text reports
//     "Copied" or "Copy failed".
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { TOKEN_KEY } from "../api";
import { renderInRouter } from "../test-router";
import type { NeedsEntry, QuestionCard, Snapshot } from "../types";
import { NeedsYou } from "./NeedsYou";

function card(id: string, over: Partial<QuestionCard> = {}): QuestionCard {
  return {
    id,
    status: "open",
    kind: "approach",
    stage: "plan",
    ticket: { issue: 12, title: "Ticket", purpose: "Purpose", stage: "plan" },
    decision: `Question ${id}?`,
    why: `Context ${id}`,
    options: [
      { id: "a", label: `Alpha ${id}`, consequence: "does a" },
      { id: "b", label: `Beta ${id}`, consequence: "does b" },
    ],
    experts: [{ who: "Expert", favours: "a", why: "reasons" }],
    recommended: "a",
    themes: [],
    similar: [],
    ...over,
  };
}

function entry(over: Partial<NeedsEntry> = {}): NeedsEntry {
  return {
    repo: "alpha",
    issue: 12,
    kind: "question",
    priority: "normal",
    cards: [card("q1")],
    waiting_secs: 60,
    title: "Ticket twelve",
    flow: "12-ticket-aaaa",
    stage: "plan",
    since: "2026-12-01T10:00:00+00:00",
    reason: null,
    ...over,
  };
}

function snap(top: NeedsEntry[], over: Partial<Snapshot> = {}): Snapshot {
  return {
    repos: ["alpha", "beta"],
    view: { repos: {} },
    flows: {},
    needs: { top, rest: {} },
    counts: {},
    ...over,
  } as Snapshot;
}

function ui(s: Snapshot) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return (
    <QueryClientProvider client={client}>
      <NeedsYou snapshot={s} />
    </QueryClientProvider>
  );
}

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

const fetchMock = vi.fn();
let receiptReady = false;

function commandsPosted(): {
  repo: string;
  kind: string;
  payload: Record<string, unknown>;
}[] {
  return fetchMock.mock.calls
    .filter((c) => String(c[0]) === "/api/command")
    .map((c) => JSON.parse(String((c[1] as RequestInit).body)));
}

beforeEach(() => {
  receiptReady = false;
  fetchMock.mockReset();
  fetchMock.mockImplementation(async (url: unknown) => {
    const u = String(url);
    if (u === "/api/command") return json({ id: "cmd1" });
    if (u.startsWith("/api/receipt")) {
      if (!receiptReady) return json({ error: "no such receipt" }, 404);
      return json({
        command: "cmd1",
        issue: 12,
        cards: [
          {
            card: "q1",
            question: "Question q1?",
            before: "open",
            after: "answered",
            answer: "Alpha q1 chosen",
          },
        ],
      });
    }
    return json({});
  });
  vi.stubGlobal("fetch", fetchMock);
  sessionStorage.setItem(TOKEN_KEY, "tok");
});

afterEach(() => {
  vi.unstubAllGlobals();
  sessionStorage.clear();
});

test("a card whose text contains <script> shows it as text", () => {
  const evil = "<script>window.__pwned = 1</script>";
  const { container } = render(
    ui(
      snap([
        entry({
          title: evil,
          cards: [card("q1", { decision: evil, why: evil })],
        }),
      ]),
    ),
  );
  expect(container.querySelector("script")).toBeNull();
  expect(screen.getAllByText(evil, { exact: false }).length).toBeGreaterThan(0);
  expect((window as unknown as { __pwned?: number }).__pwned).toBeUndefined();
});

test("sending a reply disables the box until the receipt arrives", async () => {
  render(ui(snap([entry()])));
  const ticket = within(screen.getByTestId("ticket-alpha-12"));
  const box = ticket.getByRole("textbox", { name: /reply/i });
  await userEvent.type(box, "take option a");
  await userEvent.click(ticket.getByRole("button", { name: "Send reply" }));

  await waitFor(() => expect(commandsPosted()).toHaveLength(1));
  expect(commandsPosted()[0]).toEqual({
    repo: "alpha",
    kind: "reply",
    payload: { issue: 12, text: "take option a" },
  });
  await waitFor(() => expect(box).toBeDisabled());
  expect(ticket.getByRole("button", { name: "Send reply" })).toBeDisabled();

  // Still waiting: receipt answers 404 for a while.
  await new Promise((r) => setTimeout(r, 1300));
  expect(box).toBeDisabled();

  receiptReady = true;
  await waitFor(() => expect(box).toBeEnabled(), { timeout: 3000 });
  expect(await ticket.findByText(/Alpha q1 chosen/)).toBeInTheDocument();
  expect(ticket.getByText(/Question q1\?/)).toBeInTheDocument();
});

test("the receipt is requested for the repo and the command id", async () => {
  receiptReady = true;
  render(ui(snap([entry()])));
  const ticket = within(screen.getByTestId("ticket-alpha-12"));
  await userEvent.type(ticket.getByRole("textbox", { name: /reply/i }), "x");
  await userEvent.click(ticket.getByRole("button", { name: "Send reply" }));
  await waitFor(() =>
    expect(
      fetchMock.mock.calls.some((c) => String(c[0]).startsWith("/api/receipt")),
    ).toBe(true),
  );
  const url = new URL(
    String(
      fetchMock.mock.calls.find((c) =>
        String(c[0]).startsWith("/api/receipt"),
      )?.[0],
    ),
    "http://127.0.0.1",
  );
  expect(url.searchParams.get("repo")).toBe("alpha");
  expect(url.searchParams.get("id")).toBe("cmd1");
});

test("a reply box belongs to one ticket: replying on one leaves the other enabled", async () => {
  render(
    ui(
      snap([
        entry(),
        entry({ issue: 13, title: "Ticket thirteen", cards: [card("q9")] }),
      ]),
    ),
  );
  const one = within(screen.getByTestId("ticket-alpha-12"));
  const two = within(screen.getByTestId("ticket-alpha-13"));
  // The second row starts collapsed (#681): expand it before using its reply box.
  await userEvent.click(two.getByRole("button", { name: /Ticket thirteen/ }));
  await userEvent.type(one.getByRole("textbox", { name: /reply/i }), "hello");
  await userEvent.click(one.getByRole("button", { name: "Send reply" }));
  await waitFor(() =>
    expect(one.getByRole("textbox", { name: /reply/i })).toBeDisabled(),
  );
  expect(two.getByRole("textbox", { name: /reply/i })).toBeEnabled();
  expect(commandsPosted()[0]?.payload).toEqual({ issue: 12, text: "hello" });
});

test("clicking an option button sends an answer_option command", async () => {
  render(ui(snap([entry()])));
  await userEvent.click(
    within(screen.getByRole("group", { name: /Beta q1/ })).getByRole(
      "button",
      { name: "Select this option" },
    ),
  );
  await waitFor(() => expect(commandsPosted()).toHaveLength(1));
  expect(commandsPosted()[0]).toEqual({
    repo: "alpha",
    kind: "answer_option",
    payload: { issue: 12, card: "q1", option: "b" },
  });
});

test("hiding a repo removes its tickets unless urgent", () => {
  const top = [
    entry({ repo: "alpha", issue: 1, title: "Alpha normal" }),
    entry({
      repo: "alpha",
      issue: 2,
      title: "Alpha urgent",
      priority: "urgent",
    }),
    entry({ repo: "beta", issue: 3, title: "Beta normal" }),
  ];
  render(ui(snap(top, { view: { repos: { alpha: { shown: false } } } })));
  expect(screen.queryByTestId("ticket-alpha-1")).toBeNull();
  expect(screen.getByTestId("ticket-alpha-2")).toBeInTheDocument();
  expect(screen.getByTestId("ticket-beta-3")).toBeInTheDocument();
});

test("a repo that is shown keeps all its tickets", () => {
  const top = [
    entry({ repo: "alpha", issue: 1 }),
    entry({ repo: "alpha", issue: 2 }),
  ];
  render(ui(snap(top, { view: { repos: { alpha: { shown: true } } } })));
  expect(screen.getByTestId("ticket-alpha-1")).toBeInTheDocument();
  expect(screen.getByTestId("ticket-alpha-2")).toBeInTheDocument();
});

function mergeGate() {
  render(ui(snap([entry({ kind: "merge_gate", cards: [], issue: 20 })])));
  return within(screen.getByTestId("ticket-alpha-20"));
}

test("merge asks for confirmation before anything is posted", async () => {
  const t = mergeGate();
  await userEvent.click(t.getByRole("button", { name: "Merge" }));
  expect(commandsPosted()).toHaveLength(0);
  await userEvent.click(t.getByRole("button", { name: "Cancel" }));
  expect(commandsPosted()).toHaveLength(0);
  await userEvent.click(t.getByRole("button", { name: "Merge" }));
  await userEvent.click(t.getByRole("button", { name: "Confirm merge" }));
  await waitFor(() => expect(commandsPosted()).toHaveLength(1));
  expect(commandsPosted()[0]).toEqual({
    repo: "alpha",
    kind: "merge",
    payload: { issue: 20, action: "merge" },
  });
});

test("send back needs notes and sends them trimmed", async () => {
  const t = mergeGate();
  const back = t.getByRole("button", { name: "Send back" });
  expect(back).toBeDisabled();
  await userEvent.type(t.getByRole("textbox", { name: /notes/i }), "   ");
  expect(back).toBeDisabled();
  await userEvent.type(
    t.getByRole("textbox", { name: /notes/i }),
    "fix the naming  ",
  );
  expect(back).toBeEnabled();
  await userEvent.click(back);
  await waitFor(() => expect(commandsPosted()).toHaveLength(1));
  expect(commandsPosted()[0]?.payload).toEqual({
    issue: 20,
    action: "send_back",
    notes: "fix the naming",
  });
});

test("stop sends, then every decision button is disabled", async () => {
  const t = mergeGate();
  await userEvent.click(t.getByRole("button", { name: "Stop" }));
  await waitFor(() => expect(commandsPosted()).toHaveLength(1));
  expect(commandsPosted()[0]?.payload).toEqual({ issue: 20, action: "stop" });
  await waitFor(() =>
    expect(t.getByRole("button", { name: "Stop" })).toBeDisabled(),
  );
  expect(t.getByRole("button", { name: "Merge" })).toBeDisabled();
  expect(t.getByRole("status")).toHaveTextContent(
    /waiting for the orchestrator/,
  );
});

test("a refused merge command shows the error and offers the buttons again", async () => {
  fetchMock.mockImplementation(async (url: unknown) => {
    if (String(url) === "/api/command") {
      return json({ error: "no orchestrator is running for alpha" }, 409);
    }
    return json({});
  });
  const t = mergeGate();
  await userEvent.click(t.getByRole("button", { name: "Stop" }));
  expect(await t.findByRole("alert")).toHaveTextContent(/orchestrator/);
  expect(t.getByRole("button", { name: "Stop" })).toBeEnabled();
});

test("a down orchestrator shows one folded notice with the start command", async () => {
  await renderInRouter(
    ui(
      snap([entry(), entry({ issue: 13 })], {
        orchestrators: {
          alpha: { alive: false, last_tick: null, last_error: "lock held" },
        },
      }),
    ),
  );
  const notice = screen.getByTestId("orchestrator-notice-alpha");
  expect(screen.getAllByTestId(/orchestrator-notice-/)).toHaveLength(1);
  expect(notice).toHaveTextContent(/alpha: orchestrator not running/);
  expect(notice).toHaveTextContent("python3 -m scripts.tower up --live");
  expect(notice).toHaveTextContent(/lock held/);
  expect(notice).not.toHaveAttribute("open");
});

test("the notice links to the Orchestrators page when the path is unknown", async () => {
  await renderInRouter(
    ui(
      snap([entry()], {
        orchestrators: {
          alpha: {
            alive: false,
            last_tick: null,
            last_error: null,
            repo_root: null,
            controllable: true,
          },
        },
      }),
    ),
  );
  expect(
    screen.getByRole("link", {
      name: "Set up alpha on the Orchestrators page",
    }),
  ).toHaveAttribute("href", "/orchestrators#alpha");
  expect(
    screen.queryByRole("button", { name: "Start orchestrator for alpha" }),
  ).toBeNull();
});

test("the notice keeps one-click Start when the path is known", async () => {
  await renderInRouter(
    ui(
      snap([entry()], {
        orchestrators: {
          alpha: {
            alive: false,
            last_tick: null,
            last_error: null,
            repo_root: "/r/alpha",
            controllable: true,
          },
        },
      }),
    ),
  );
  expect(
    screen.getByRole("button", { name: "Start orchestrator for alpha" }),
  ).toBeInTheDocument();
  expect(screen.queryByRole("link", { name: /Set up alpha/ })).toBeNull();
});

test("cards the receipt reports as still open stay on screen", async () => {
  fetchMock.mockImplementation(async (url: unknown) => {
    const u = String(url);
    if (u === "/api/command") return json({ id: "cmd1" });
    if (u.startsWith("/api/receipt")) {
      return json({
        command: "cmd1",
        issue: 12,
        cards: [
          {
            card: "q1",
            question: "Question q1?",
            before: "open",
            after: "answered",
            answer: "a",
          },
          {
            card: "q2",
            question: "Question q2?",
            before: "open",
            after: "open",
            answer: "",
          },
        ],
      });
    }
    return json({});
  });
  render(ui(snap([entry({ cards: [card("q1"), card("q2")] })])));
  const t = within(screen.getByTestId("ticket-alpha-12"));
  await userEvent.type(t.getByRole("textbox", { name: /reply/i }), "q1 a");
  await userEvent.click(t.getByRole("button", { name: "Send reply" }));
  await waitFor(() =>
    expect(t.queryByRole("group", { name: /Alpha q1/ })).toBeNull(),
  );
  expect(
    within(t.getByRole("group", { name: /Alpha q2/ })).getByRole("button", {
      name: "Select this option",
    }),
  ).toBeEnabled();
});

test("an option that needs text is sent as a reply naming the card and option", async () => {
  render(
    ui(
      snap([
        entry({
          cards: [
            card("q1", {
              options: [
                { id: "a", label: "Alpha q1", consequence: "does a" },
                {
                  id: "other",
                  label: "Something else",
                  consequence: "you say",
                  needs_text: true,
                },
              ],
            }),
          ],
        }),
      ]),
    ),
  );
  const t = within(screen.getByTestId("ticket-alpha-12"));
  await userEvent.click(
    within(t.getByRole("group", { name: "Something else" })).getByRole(
      "button",
      { name: "Select this option" },
    ),
  );
  await userEvent.type(
    t.getByRole("textbox", { name: /Something else: details/ }),
    "use a queue",
  );
  await userEvent.click(t.getByRole("button", { name: "Send Something else" }));
  await waitFor(() => expect(commandsPosted()).toHaveLength(1));
  expect(commandsPosted()[0]).toEqual({
    repo: "alpha",
    kind: "reply",
    payload: { issue: 12, text: "q1: other — use a queue" },
  });
});

test("the copy button reports success and failure", async () => {
  const flows = {
    alpha: [
      {
        name: "12-ticket-aaaa",
        repo: "alpha",
        issue: 12,
        title: "Ticket twelve",
        stage: "plan",
        status: "waiting_human",
        priority: "normal",
        epic: null,
        in_state_secs: 1,
        stale: false,
        worktree: "/tmp/wt",
        created: "2026-12-01T10:00:00+00:00",
      },
    ],
  } as unknown as Snapshot["flows"];
  const writeText = vi.fn().mockResolvedValueOnce(undefined);
  writeText.mockRejectedValueOnce(new Error("denied"));
  Object.defineProperty(navigator, "clipboard", {
    value: { writeText },
    configurable: true,
  });
  render(ui(snap([entry()], { flows })));
  // fireEvent, not userEvent: userEvent installs its own clipboard stub.
  const copyName = "Copy command to open this flow in Claude";
  fireEvent.click(screen.getByRole("button", { name: copyName }));
  expect(writeText).toHaveBeenCalledWith("cd '/tmp/wt' && claude");
  expect(await screen.findByText("Copied")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: copyName }));
  expect(await screen.findByText("Copy failed")).toBeInTheDocument();
});

test("a stop shows its reason and a Resume button that sends resume", async () => {
  render(
    ui(
      snap([
        entry({
          kind: "stop",
          cards: [],
          issue: 30,
          reason: "check failed twice",
        }),
      ]),
    ),
  );
  const t = within(screen.getByTestId("ticket-alpha-30"));
  expect(t.getByText(/check failed twice/)).toBeInTheDocument();
  await userEvent.click(t.getByRole("button", { name: "Resume" }));
  await waitFor(() => expect(commandsPosted()).toHaveLength(1));
  expect(commandsPosted()[0]).toEqual({
    repo: "alpha",
    kind: "resume",
    payload: { issue: 30 },
  });
});

test("every entry is a row, beyond the top tickets, and there is no counts block", () => {
  const top = [entry({ issue: 1 }), entry({ issue: 2 }), entry({ issue: 3 })];
  const all = [...top, entry({ repo: "beta", issue: 4 }), entry({ issue: 5 })];
  render(
    ui(
      snap(top, {
        needs: {
          top,
          rest: { alpha: { question: 1 }, beta: { question: 1 } },
          entries: all,
        },
      } as Partial<Snapshot>),
    ),
  );
  for (const e of all) {
    expect(screen.getByTestId(`ticket-${e.repo}-${e.issue}`)).toBeInTheDocument();
  }
  expect(screen.queryByTestId("needs-rest")).toBeNull();
});
