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
//                    priority: number (0-100); cards: QuestionCard[];
//                    waiting_secs: number; title: string; flow: string; stage: string; since: string;
//                    reason: string | null }
//     (QuestionCard: see components/Card.test.tsx.)
//
// Rendering contract:
//   - Each entry (needs.entries, else needs.top) is a collapsible row with data-testid="ticket-<repo>-<issue>"
//     holding its title and its cards (via Card). Only the top row starts expanded; a row's header toggle is a
//     button with aria-expanded whose name contains the title (#681). A collapsed row's body stays mounted
//     but hidden.
//   - Entries of a repo that the view hides (view.repos[repo].shown === false) are NOT rendered, whatever their
//     priority or kind (#1130). The component filters itself; it does not rely on the server having done it.
//   - Question entry: one textbox with accessible name /reply/i and a button named "Send reply". Sending POSTs
//     /api/command {repo, kind: "reply", payload: {issue, text}} via api.postCommand. From the send until the
//     receipt exists, the textbox and the Send button are disabled. The receipt is fetched with
//     api.getReceipt(repo, id), polled at an interval of 1 second or less while it answers 404; when it
//     arrives the box is enabled again (cleared) and the receipt is shown: for each receipt card, its question
//     text and its answer (or "open" when after === "open").
//   - An option's "Select this option" button (inside the option's group, named by its label) only drafts the
//     pick and folds the card. "Send reply" sends one reply: a "<card>: <option>" line per pick, then the free text.
//   - Merge gate entry: buttons "Merge", "Send back" and "Stop" and a textbox with name /notes/i. They POST
//     kind "merge", payload {issue, action: "merge" | "send_back" | "stop", notes?: <trimmed notes>,
//     flow: <entry.flow>, head?: <entry.head, only with action "merge" and only when the entry has one>}.
//     "Merge" first turns into "Confirm merge" / "Cancel"; only "Confirm merge" posts. "Send back" is disabled
//     until the notes are non-empty. Once a decision is accepted every decision button is disabled; a refused
//     POST shows the error (role=alert) and offers the buttons again.
//   - Stop entry: shows entry.reason and a button "Resume" that POSTs kind "resume", payload {issue}; disabled
//     once sent.
//   - snapshot.orchestrators[repo] not alive, or with last_error, shows one folded notice per repo with how to start it.
//   - After a receipt, cards the receipt reports as still "open" stay on screen.
//   - An option with needs_text drafts "<card>: <option> — <text>".
//   - Every entry is a row; there is no needs-rest counts block on this tab (#681).
//   - The copy button is named "Copy command to open this flow in Claude"; its visible text reports
//     "Copied" or "Copy failed".
// @ts-expect-error -- tower-web has no @types/node; vitest runs this in node
import { execFileSync } from "node:child_process";
// @ts-expect-error -- tower-web has no @types/node; vitest runs this in node
import { resolve } from "node:path";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, test, vi } from "vitest";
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
    priority: 30,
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
  sessionStorage.clear();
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
  localStorage.clear();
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
  expect(
    ticket.getByRole("button", { name: "Send reply", hidden: true }),
  ).toBeDisabled();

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
    expect(
      one.getByRole("textbox", { name: /reply/i, hidden: true }),
    ).toBeDisabled(),
  );
  expect(two.getByRole("textbox", { name: /reply/i })).toBeEnabled();
  expect(commandsPosted()[0]?.payload).toEqual({ issue: 12, text: "hello" });
});

test("picks are held until Send reply, then go as one reply with the words", async () => {
  render(ui(snap([entry({ cards: [card("q1"), card("q2")] })])));
  const t = within(screen.getByTestId("ticket-alpha-12"));
  for (const name of [/Beta q1/, /Alpha q2/]) {
    await userEvent.click(
      within(t.getByRole("group", { name })).getByRole("button", {
        name: /^Select this option: /,
      }),
    );
  }
  expect(t.queryByRole("group")).toBeNull();
  expect(commandsPosted()).toHaveLength(0);
  await userEvent.type(
    t.getByRole("textbox", { name: /reply/i }),
    "keep it small",
  );
  await userEvent.click(t.getByRole("button", { name: "Send reply" }));
  await waitFor(() => expect(commandsPosted()).toHaveLength(1));
  expect(commandsPosted()[0]).toEqual({
    repo: "alpha",
    kind: "reply",
    payload: { issue: 12, text: "q1: b\nq2: a\n\nkeep it small" },
  });
});

test("hiding a repo removes all its tickets, priority 100 included", () => {
  const top = [
    entry({ repo: "alpha", issue: 1, title: "Alpha normal" }),
    entry({
      repo: "alpha",
      issue: 2,
      title: "Alpha urgent",
      priority: 100,
    }),
    entry({ repo: "beta", issue: 3, title: "Beta normal" }),
  ];
  render(ui(snap(top, { view: { repos: { alpha: { shown: false } } } })));
  expect(screen.queryByTestId("ticket-alpha-1")).toBeNull();
  expect(screen.queryByTestId("ticket-alpha-2")).toBeNull();
  expect(screen.getByTestId("ticket-beta-3")).toBeInTheDocument();
});

test("a stop in a hidden repo is not shown", () => {
  const top = [entry({ repo: "alpha", issue: 4, kind: "stop", cards: [] })];
  render(ui(snap(top, { view: { repos: { alpha: { shown: false } } } })));
  expect(screen.queryByTestId("ticket-alpha-4")).toBeNull();
});

test("a hidden repo with a stop shows neither the stop nor its orchestrator banner", async () => {
  const reason = "orchestrator crashed";
  await renderInRouter(
    ui(
      snap(
        [entry({ repo: "beta", issue: 7, kind: "stop", cards: [], reason })],
        {
          view: { repos: { beta: { shown: false } } },
          orchestrators: {
            beta: { alive: false, last_tick: null, last_error: "lock held" },
          },
        },
      ),
    ),
  );
  expect(screen.queryByTestId("orchestrator-notice-beta")).toBeNull();
  expect(screen.queryByTestId("ticket-beta-7")).toBeNull();
});

test("the orchestrator banner shows for a shown repo with a stop", async () => {
  const reason = "orchestrator crashed";
  await renderInRouter(
    ui(
      snap(
        [entry({ repo: "beta", issue: 7, kind: "stop", cards: [], reason })],
        {
          orchestrators: {
            beta: { alive: false, last_tick: null, last_error: "lock held" },
          },
        },
      ),
    ),
  );
  const notice = screen.getByTestId("orchestrator-notice-beta");
  expect(notice).toHaveTextContent(/beta: orchestrator not running/);
  expect(within(notice).getByRole("status")).toBeVisible();

  const stopRow = screen.getByTestId("ticket-beta-7");
  expect(stopRow).toBeVisible();
  expect(within(stopRow).getByText(new RegExp(reason))).toBeInTheDocument();
  const resumeBtn = within(stopRow).getByRole("button", { name: "Resume" });
  expect(resumeBtn).not.toBeDisabled();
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
    payload: { issue: 20, action: "merge", flow: "12-ticket-aaaa" },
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
    flow: "12-ticket-aaaa",
  });
});

test("stop sends, then every decision button is disabled", async () => {
  const t = mergeGate();
  await userEvent.click(t.getByRole("button", { name: "Stop" }));
  await waitFor(() => expect(commandsPosted()).toHaveLength(1));
  expect(commandsPosted()[0]?.payload).toEqual({
    issue: 20,
    action: "stop",
    flow: "12-ticket-aaaa",
  });
  const button = (name: string) =>
    t.getByRole("button", { name, hidden: true });
  await waitFor(() => expect(button("Stop")).toBeDisabled());
  expect(button("Merge")).toBeDisabled();
  expect(t.getByRole("status", { hidden: true })).toHaveTextContent(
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
    expect(
      t.queryByRole("group", { name: /Alpha q1/, hidden: true }),
    ).toBeNull(),
  );
  expect(
    within(t.getByRole("group", { name: /Alpha q2/, hidden: true })).getByRole(
      "button",
      {
        name: /^Select this option: /,
        hidden: true,
      },
    ),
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
      { name: /^Select this option: / },
    ),
  );
  await userEvent.type(
    t.getByRole("textbox", { name: /Something else: details/ }),
    "use a queue",
  );
  await userEvent.click(t.getByRole("button", { name: "Use Something else" }));
  await userEvent.click(t.getByRole("button", { name: "Send reply" }));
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
        priority: 30,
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
  expect(writeText).toHaveBeenCalledWith(
    expect.stringMatching(
      /^cd '\/tmp\/wt' && claude '.*issue #\d+ \(repo alpha\)/,
    ),
  );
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
          cls: "check",
          flow: "30-alpha-thirty-aaaa",
          evidence: "x".repeat(5000),
        }),
      ]),
    ),
  );
  const t = within(screen.getByTestId("ticket-alpha-30"));
  // The raw reason is kept, under the collapsed Details (#1396).
  const details = within(t.getByTestId("stop-details"));
  expect(
    details.getByText(/\(check\): check failed twice/),
  ).toBeInTheDocument();
  expect(t.getByRole("link", { name: "Open flow" })).toHaveAttribute(
    "href",
    "/flow/alpha/30-alpha-thirty-aaaa",
  );
  // The evidence is shown whole, not cut at 4000 characters.
  expect(details.getByText("x".repeat(5000))).toBeInTheDocument();
  await userEvent.click(t.getByRole("button", { name: "Resume" }));
  await waitFor(() => expect(commandsPosted()).toHaveLength(1));
  expect(commandsPosted()[0]).toEqual({
    repo: "alpha",
    kind: "resume",
    payload: { issue: 30 },
  });
});

test("every entry is a row, beyond the top tickets, and there is no counts block", async () => {
  const top = [entry({ issue: 1 }), entry({ issue: 2 }), entry({ issue: 3 })];
  const stop = entry({
    issue: 6,
    kind: "stop",
    cards: [],
    reason: "late stop",
  });
  const all = [
    ...top,
    entry({ repo: "beta", issue: 4 }),
    entry({ issue: 5 }),
    stop,
  ];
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
    expect(
      screen.getByTestId(`ticket-${e.repo}-${e.issue}`),
    ).toBeInTheDocument();
  }
  expect(screen.queryByTestId("needs-rest")).toBeNull();
  // A stop past the top tickets still has its Resume button.
  await userEvent.click(rowToggle(screen.getByTestId("ticket-alpha-6")));
  expect(
    within(screen.getByTestId("ticket-alpha-6")).getByRole("button", {
      name: "Resume",
    }),
  ).toBeInTheDocument();
});

// The row's header toggle: the one button with aria-expanded and aria-controls.
function rowToggle(row: HTMLElement): HTMLElement {
  const t = row.querySelector<HTMLElement>(
    "button[aria-expanded][aria-controls]",
  );
  if (!t) throw new Error("row has no header toggle");
  return t;
}

// The ticket rows' test ids, in on-screen order.
function rowOrder(): string[] {
  return screen
    .getAllByTestId(/^ticket-.+-\d+$/)
    .map((r) => r.getAttribute("data-testid") ?? "");
}

function snapEntries(
  entries: NeedsEntry[],
  over: Partial<Snapshot> = {},
): Snapshot {
  return snap(entries, {
    needs: { top: entries, rest: {}, entries },
    ...over,
  } as Partial<Snapshot>);
}

// Test 29: First row starts expanded, others collapsed
test("only the first row toggle has aria-expanded true, others are false", () => {
  const entries = [entry({ issue: 1 }), entry({ issue: 2 })];
  render(
    ui(
      snap(entries, {
        needs: {
          top: entries,
          rest: {},
          entries,
        },
      } as Partial<Snapshot>),
    ),
  );
  const row1 = screen.getByTestId("ticket-alpha-1");
  const row2 = screen.getByTestId("ticket-alpha-2");
  const toggle1 = rowToggle(row1);
  const toggle2 = rowToggle(row2);
  expect(toggle1).toHaveAttribute("aria-expanded", "true");
  expect(toggle2).toHaveAttribute("aria-expanded", "false");
});

// Test 30: Enter and Space toggle
test("pressing Enter on a collapsed row toggle expands it", async () => {
  const entries = [entry({ issue: 1 }), entry({ issue: 2 })];
  render(
    ui(
      snap(entries, {
        needs: { top: entries, rest: {}, entries },
      } as Partial<Snapshot>),
    ),
  );
  const row2 = screen.getByTestId("ticket-alpha-2");
  const toggle = rowToggle(row2);
  toggle.focus();
  await userEvent.keyboard("{Enter}");
  expect(toggle).toHaveAttribute("aria-expanded", "true");
});

test("pressing Space on an expanded row toggle collapses it", async () => {
  const entries = [entry({ issue: 1 })];
  render(
    ui(
      snap(entries, {
        needs: { top: entries, rest: {}, entries },
      } as Partial<Snapshot>),
    ),
  );
  const row = screen.getByTestId("ticket-alpha-1");
  const toggle = rowToggle(row);
  toggle.focus();
  await userEvent.keyboard(" ");
  expect(toggle).toHaveAttribute("aria-expanded", "false");
});

// Test 31: Controls don't toggle, pill not tab stop
// jsdom does not hit-test, so this cannot catch a stretched toggle swallowing the click; it checks only that a
// click dispatched on the select does not reach the toggle's handler. The structural assert below guards the
// stacking (relative z-10 on the header's controls wrapper); the real-browser click check is separate (R4).
test("a click dispatched on PrioritySelect does not reach the row toggle, and the header controls sit above it", async () => {
  const entries = [entry({ issue: 1 }), entry({ issue: 2 })];
  render(
    ui(
      snap(entries, {
        needs: { top: entries, rest: {}, entries },
      } as Partial<Snapshot>),
    ),
  );
  const row2 = screen.getByTestId("ticket-alpha-2");
  const toggle = rowToggle(row2);
  expect(toggle).toHaveAttribute("aria-expanded", "false");
  const prioritySelect = within(row2).getByRole("combobox", {
    name: /Priority/i,
  });
  await userEvent.click(prioritySelect);
  expect(toggle).toHaveAttribute("aria-expanded", "false");
  // The header's controls wrapper: the toggle's sibling that holds the select.
  let controls: HTMLElement = prioritySelect;
  while (
    controls.parentElement &&
    controls.parentElement !== toggle.parentElement
  ) {
    controls = controls.parentElement;
  }
  expect(controls.parentElement).toBe(toggle.parentElement);
  expect(controls).not.toBe(toggle);
  expect(controls).toHaveClass("relative", "z-10");
  expect(within(controls).getByTestId("repo-pill-alpha")).toBeInTheDocument();
});

test("the repo pill is not in the tab order", () => {
  const entries = [entry({ issue: 1 })];
  render(
    ui(
      snap(entries, {
        needs: { top: entries, rest: {}, entries },
      } as Partial<Snapshot>),
    ),
  );
  const row = screen.getByTestId("ticket-alpha-1");
  const pill = within(row).getByTestId("repo-pill-alpha");
  expect(pill).toHaveTextContent("alpha");
  expect(pill.tagName).not.toBe("BUTTON");
  expect(pill.tagName).not.toBe("A");
  expect(pill).not.toHaveAttribute("tabindex");
  expect(within(pill).queryByRole("button")).toBeNull();
});

// Test 32: Copy button label
test("copy button is named Copy command to open this flow in Claude", () => {
  const flows = {
    alpha: [
      {
        name: "12-ticket-aaaa",
        repo: "alpha",
        issue: 12,
        title: "Ticket twelve",
        stage: "plan",
        status: "waiting_human",
        priority: 30,
        epic: null,
        in_state_secs: 1,
        stale: false,
        worktree: "/tmp/wt",
        created: "2026-12-01T10:00:00+00:00",
      },
    ],
  } as unknown as Snapshot["flows"];
  render(ui(snap([entry()], { flows })));
  expect(
    screen.getByRole("button", {
      name: /Copy command to open this flow in Claude/,
    }),
  ).toBeInTheDocument();
});

// Test 33: Issue link with/without base
test("when repo_meta has issue_url_base, header shows a link to the issue", () => {
  const entries = [entry({ issue: 13 })];
  render(
    ui(
      snap(entries, {
        needs: { top: entries, rest: {}, entries },
        repo_meta: {
          alpha: {
            color: null,
            issue_url_base: "https://github.com/owner/alpha/issues/",
          },
        },
      } as Partial<Snapshot>),
    ),
  );
  const link = screen.getByRole("link", { name: "#13" });
  expect(link).toHaveAttribute(
    "href",
    "https://github.com/owner/alpha/issues/13",
  );
});

test("when repo_meta has no issue_url_base, header shows plain text #N", () => {
  const entries = [entry({ issue: 13 })];
  render(
    ui(
      snap(entries, {
        needs: { top: entries, rest: {}, entries },
        repo_meta: { alpha: { color: null, issue_url_base: null } },
      } as Partial<Snapshot>),
    ),
  );
  const text = screen.getByText("#13");
  expect(text.tagName).not.toBe("A");
});

// Test 34: Draft survival on collapse
test("collapsing a row with a typed reply draft and expanding it keeps the draft text", async () => {
  const entries = [entry({ issue: 1 })];
  render(
    ui(
      snap(entries, {
        needs: { top: entries, rest: {}, entries },
      } as Partial<Snapshot>),
    ),
  );
  const row = screen.getByTestId("ticket-alpha-1");
  const textbox = within(row).getByRole("textbox", { name: /reply/i });
  await userEvent.type(textbox, "my draft text");
  const toggle = rowToggle(row);
  await userEvent.click(toggle);
  expect(toggle).toHaveAttribute("aria-expanded", "false");
  await userEvent.click(toggle);
  expect(toggle).toHaveAttribute("aria-expanded", "true");
  const textboxAfter = within(row).getByRole("textbox", { name: /reply/i });
  expect(textboxAfter).toHaveValue("my draft text");
});

// Test 35: Sticky order and Re-sort button
test("when server order differs from sticky order, Re-sort button appears", async () => {
  const snap1 = snap([entry({ issue: 1 }), entry({ issue: 2 })], {
    needs: {
      top: [entry({ issue: 1 }), entry({ issue: 2 })],
      rest: {},
      entries: [entry({ issue: 1 }), entry({ issue: 2 })],
    },
  } as Partial<Snapshot>);
  const { rerender } = render(ui(snap1));
  expect(screen.queryByRole("button", { name: /Re-sort/ })).toBeNull();
  // Swap server order
  const snap2 = snap([entry({ issue: 2 }), entry({ issue: 1 })], {
    needs: {
      top: [entry({ issue: 2 }), entry({ issue: 1 })],
      rest: {},
      entries: [entry({ issue: 2 }), entry({ issue: 1 })],
    },
  } as Partial<Snapshot>);
  rerender(ui(snap2));
  // Sticky order: the rows stay where they were.
  expect(rowOrder()).toEqual(["ticket-alpha-1", "ticket-alpha-2"]);
  const resortBtn = screen.getByRole("button", { name: /Re-sort/ });
  expect(resortBtn).toBeInTheDocument();
  expect(resortBtn).toHaveTextContent(/2 changed/);
  // Clicking it applies the server order.
  await userEvent.click(resortBtn);
  expect(rowOrder()).toEqual(["ticket-alpha-2", "ticket-alpha-1"]);
  expect(screen.queryByRole("button", { name: /Re-sort/ })).toBeNull();
});

// Test 36: New tickets append and don't auto-expand
test("a new ticket in a later snapshot appears last and is not expanded", async () => {
  const snap1 = snap([entry({ issue: 1 })], {
    needs: {
      top: [entry({ issue: 1 })],
      rest: {},
      entries: [entry({ issue: 1 })],
    },
  } as Partial<Snapshot>);
  const { rerender } = render(ui(snap1));
  expect(screen.getByTestId("ticket-alpha-1")).toBeInTheDocument();
  expect(screen.queryByTestId("ticket-alpha-2")).toBeNull();
  // Add new ticket
  const snap2 = snap([entry({ issue: 1 }), entry({ issue: 2 })], {
    needs: {
      top: [entry({ issue: 1 }), entry({ issue: 2 })],
      rest: {},
      entries: [entry({ issue: 1 }), entry({ issue: 2 })],
    },
  } as Partial<Snapshot>);
  rerender(ui(snap2));
  const rows = screen.getAllByTestId(/ticket-alpha/);
  expect(rows).toHaveLength(2);
  expect(rows[1]).toHaveAttribute("data-testid", "ticket-alpha-2");
  const toggle = rowToggle(rows[1] as HTMLElement);
  expect(toggle).toHaveAttribute("aria-expanded", "false");
});

// Test 37: Vanished row stays read-only until Re-sort (R5)
test("a ticket missing from a later snapshot stays visible read-only with No longer waiting message", async () => {
  const snap1 = snap([entry({ issue: 1 }), entry({ issue: 2 })], {
    needs: {
      top: [entry({ issue: 1 }), entry({ issue: 2 })],
      rest: {},
      entries: [entry({ issue: 1 }), entry({ issue: 2 })],
    },
  } as Partial<Snapshot>);
  const { rerender } = render(ui(snap1));
  // Opening a row marks it as in use, so it is kept when it leaves.
  await userEvent.click(rowToggle(screen.getByTestId("ticket-alpha-2")));
  const snap2 = snap([entry({ issue: 1 })], {
    needs: {
      top: [entry({ issue: 1 })],
      rest: {},
      entries: [entry({ issue: 1 })],
    },
  } as Partial<Snapshot>);
  rerender(ui(snap2));
  const row2 = screen.getByTestId("ticket-alpha-2");
  expect(row2).toBeInTheDocument();
  expect(within(row2).getByText(/No longer waiting here/)).toBeInTheDocument();
  // Row 2 is collapsed; its body stays mounted, so query hidden elements too.
  const selectBtns = within(row2).getAllByRole("button", {
    name: /^Select this option: /,
    hidden: true,
  });
  expect(selectBtns.length).toBeGreaterThan(0);
  for (const b of selectBtns) expect(b).toBeDisabled();
});

test("Re-sort button shows count of changed items including vanished rows", async () => {
  const snap1 = snap(
    [entry({ issue: 1 }), entry({ issue: 2 }), entry({ issue: 3 })],
    {
      needs: {
        top: [entry({ issue: 1 }), entry({ issue: 2 }), entry({ issue: 3 })],
        rest: {},
        entries: [
          entry({ issue: 1 }),
          entry({ issue: 2 }),
          entry({ issue: 3 }),
        ],
      },
    } as Partial<Snapshot>,
  );
  const { rerender } = render(ui(snap1));
  // Opening a row marks it as in use, so it is kept when it leaves.
  await userEvent.click(rowToggle(screen.getByTestId("ticket-alpha-2")));
  // Issue 2 vanishes, 1 and 3 swap
  const snap2 = snap([entry({ issue: 3 }), entry({ issue: 1 })], {
    needs: {
      top: [entry({ issue: 3 }), entry({ issue: 1 })],
      rest: {},
      entries: [entry({ issue: 3 }), entry({ issue: 1 })],
    },
  } as Partial<Snapshot>);
  rerender(ui(snap2));
  const resortBtn = screen.getByRole("button", { name: /Re-sort/ });
  expect(resortBtn).toHaveTextContent(/3 changed/); // 1,3 swapped + 2 vanished
});

// Test 38: Tag row content
test("a collapsed question row with 2 open cards shows 2 questions in tag row", () => {
  const entries = [
    entry({
      issue: 1,
      cards: [card("q1"), card("q2")],
    }),
    entry({ issue: 2 }),
  ];
  render(
    ui(
      snap(entries, {
        needs: { top: entries, rest: {}, entries },
      } as Partial<Snapshot>),
    ),
  );
  const row1 = screen.getByTestId("ticket-alpha-1");
  const toggle = rowToggle(row1);
  fireEvent.click(toggle);
  expect(toggle).toHaveAttribute("aria-expanded", "false");
  // Scoped to the toggle, so a summary that only lived in the hidden body would not match.
  expect(within(toggle).getByText(/2 questions/)).toBeVisible();
});

test("a merge-gate row's tag row shows merge gate", () => {
  const entries = [
    entry({
      issue: 1,
      kind: "merge_gate",
      cards: [],
    }),
  ];
  render(
    ui(
      snap(entries, {
        needs: { top: entries, rest: {}, entries },
      } as Partial<Snapshot>),
    ),
  );
  const row = screen.getByTestId("ticket-alpha-1");
  const toggle = rowToggle(row);
  fireEvent.click(toggle);
  expect(toggle).toHaveAttribute("aria-expanded", "false");
  expect(within(toggle).getByText(/merge gate/)).toBeVisible();
});

// M7 / R2: a new ticket the server ranks first still appends last, collapsed.
test("a new urgent ticket the server lists first renders last and collapsed", () => {
  const { rerender } = render(
    ui(snapEntries([entry({ issue: 1 }), entry({ issue: 2 })])),
  );
  rerender(
    ui(
      snapEntries([
        entry({ issue: 3, priority: 100 }),
        entry({ issue: 1 }),
        entry({ issue: 2 }),
      ]),
    ),
  );
  expect(rowOrder()).toEqual([
    "ticket-alpha-1",
    "ticket-alpha-2",
    "ticket-alpha-3",
  ]);
  expect(rowToggle(screen.getByTestId("ticket-alpha-3"))).toHaveAttribute(
    "aria-expanded",
    "false",
  );
  expect(rowToggle(screen.getByTestId("ticket-alpha-1"))).toHaveAttribute(
    "aria-expanded",
    "true",
  );
});

// L6: the count is positional, so one insertion at the top shifts and counts every row.
test("one new ticket inserted at the top of the server order counts every row as changed", () => {
  const { rerender } = render(
    ui(snapEntries([entry({ issue: 1 }), entry({ issue: 2 })])),
  );
  rerender(
    ui(
      snapEntries([
        entry({ issue: 3 }),
        entry({ issue: 1 }),
        entry({ issue: 2 }),
      ]),
    ),
  );
  expect(screen.getByRole("button", { name: /Re-sort/ })).toHaveTextContent(
    "Re-sort (3 changed)",
  );
});

// M5 / R5 test 37: a vanish-only change, then Re-sort removes the row.
test("a vanish-only change shows Re-sort (1 changed), and Re-sort removes the row", async () => {
  const { rerender } = render(
    ui(
      snapEntries([
        entry({ issue: 1 }),
        entry({ issue: 2 }),
        entry({ issue: 3 }),
      ]),
    ),
  );
  // Opening a row marks it as in use, so it is kept when it leaves.
  await userEvent.click(rowToggle(screen.getByTestId("ticket-alpha-2")));
  rerender(ui(snapEntries([entry({ issue: 1 }), entry({ issue: 3 })])));
  expect(rowOrder()).toEqual([
    "ticket-alpha-1",
    "ticket-alpha-2",
    "ticket-alpha-3",
  ]);
  const resortBtn = screen.getByRole("button", { name: /Re-sort/ });
  expect(resortBtn).toHaveTextContent("Re-sort (1 changed)");
  await userEvent.click(resortBtn);
  expect(rowOrder()).toEqual(["ticket-alpha-1", "ticket-alpha-3"]);
  expect(screen.queryByTestId("ticket-alpha-2")).toBeNull();
  expect(screen.queryByText(/No longer waiting here/)).toBeNull();
  expect(screen.queryByRole("button", { name: /Re-sort/ })).toBeNull();
  // R2: the top keeps the default it already had; the rest stay collapsed.
  expect(rowToggle(screen.getByTestId("ticket-alpha-1"))).toHaveAttribute(
    "aria-expanded",
    "true",
  );
  expect(rowToggle(screen.getByTestId("ticket-alpha-3"))).toHaveAttribute(
    "aria-expanded",
    "false",
  );
});

// R2: a key that becomes the displayed top for the first time gets the expanded default once.
test("an untouched row that vanishes is removed at once and the new top expands", () => {
  const { rerender } = render(
    ui(snapEntries([entry({ issue: 1 }), entry({ issue: 2 })])),
  );
  rerender(ui(snapEntries([entry({ issue: 2 })])));
  expect(rowOrder()).toEqual(["ticket-alpha-2"]);
  expect(rowToggle(screen.getByTestId("ticket-alpha-2"))).toHaveAttribute(
    "aria-expanded",
    "true",
  );
  expect(screen.queryByRole("button", { name: /Re-sort/ })).toBeNull();
});

// M1: hiding a repo while the tab is mounted hides its rows; it does not mark them "No longer waiting".
test("hiding a repo while mounted hides its rows without marking them read-only or changed", () => {
  const entries = [
    entry({ repo: "alpha", issue: 1 }),
    entry({ repo: "beta", issue: 2 }),
  ];
  const { rerender } = render(ui(snapEntries(entries)));
  rerender(
    ui(snapEntries(entries, { view: { repos: { alpha: { shown: false } } } })),
  );
  expect(screen.queryByTestId("ticket-alpha-1")).toBeNull();
  expect(screen.getByTestId("ticket-beta-2")).toBeInTheDocument();
  expect(screen.queryByText(/No longer waiting here/)).toBeNull();
  expect(screen.queryByRole("button", { name: /Re-sort/ })).toBeNull();
  // Showing it again brings the row back live, in its place.
  rerender(
    ui(snapEntries(entries, { view: { repos: { alpha: { shown: true } } } })),
  );
  expect(rowOrder()).toEqual(["ticket-alpha-1", "ticket-beta-2"]);
  expect(screen.queryByText(/No longer waiting here/)).toBeNull();
  expect(screen.queryByRole("button", { name: /Re-sort/ })).toBeNull();
});

// Search tests
test("all 4 entries render as rows with an empty query", () => {
  const entries = [
    entry({ issue: 1, title: "First" }),
    entry({ issue: 2, title: "Second" }),
    entry({ issue: 3, title: "Third" }),
    entry({ issue: 4, title: "Fourth" }),
  ];
  render(ui(snapEntries(entries)));
  expect(rowOrder()).toEqual([
    "ticket-alpha-1",
    "ticket-alpha-2",
    "ticket-alpha-3",
    "ticket-alpha-4",
  ]);
});

test("typing a query that matches one entry renders only that row with Showing 1 of N", () => {
  const entries = [
    entry({ issue: 1, title: "Alpha ticket" }),
    entry({ issue: 2, title: "Beta ticket" }),
    entry({ issue: 3, title: "Gamma ticket" }),
    entry({ issue: 4, title: "Delta ticket" }),
  ];
  render(ui(snapEntries(entries)));
  const searchbox = screen.getByRole("searchbox", { name: /search/i });
  fireEvent.change(searchbox, { target: { value: "Beta" } });

  expect(rowOrder()).toEqual(["ticket-alpha-2"]);
  const status = screen.getByRole("status");
  expect(status).toHaveTextContent("Showing 1 of 4");
});

test("typing a query does not make the Re-sort button appear when server order is unchanged", () => {
  const entries = [
    entry({ issue: 1, title: "First" }),
    entry({ issue: 2, title: "Second" }),
  ];
  render(ui(snapEntries(entries)));
  expect(screen.queryByRole("button", { name: /Re-sort/ })).toBeNull();

  const searchbox = screen.getByRole("searchbox", { name: /search/i });
  fireEvent.change(searchbox, { target: { value: "Second" } });

  expect(rowOrder()).toEqual(["ticket-alpha-2"]);
  expect(screen.queryByRole("button", { name: /Re-sort/ })).toBeNull();
});

test("a query that matches no entries shows Showing 0 of N and not the Nothing message", () => {
  const entries = [
    entry({ issue: 1 }),
    entry({ issue: 2 }),
    entry({ issue: 3 }),
    entry({ issue: 4 }),
  ];
  render(ui(snapEntries(entries)));
  const searchbox = screen.getByRole("searchbox", { name: /search/i });
  fireEvent.change(searchbox, { target: { value: "nonexistent" } });

  const status = screen.getByRole("status");
  expect(status).toHaveTextContent("Showing 0 of 4");
  expect(screen.queryByText(/Nothing is waiting on you/)).toBeNull();
});

test("with zero entries and an empty query, Nothing is waiting message is shown", () => {
  render(ui(snapEntries([])));
  expect(screen.getByText(/Nothing is waiting on you/)).toBeInTheDocument();
  expect(screen.queryByRole("status")).toBeNull();
});

test("when the search hides an entry with priority urgent, the status line includes N urgent hidden", () => {
  const entries = [
    entry({ issue: 1, priority: 100, title: "Critical" }),
    entry({ issue: 2, priority: 30, title: "Normal" }),
    entry({ issue: 3, priority: 100, title: "Another critical" }),
  ];
  render(ui(snapEntries(entries)));
  const searchbox = screen.getByRole("searchbox", { name: /search/i });
  fireEvent.change(searchbox, { target: { value: "Normal" } });

  const status = screen.getByRole("status");
  expect(status).toHaveTextContent("2 urgent hidden");
});

test("kind:merge_gate filters by kind, and status: matches the Board vocabulary", () => {
  const entries = [
    entry({
      issue: 1,
      kind: "merge_gate",
      title: "MG ticket",
    }),
    entry({
      issue: 2,
      kind: "question",
      title: "Q ticket",
    }),
    entry({
      issue: 3,
      kind: "stop",
      title: "Stop ticket",
    }),
  ];
  render(ui(snapEntries(entries)));

  const searchbox = screen.getByRole("searchbox", { name: /search/i });
  fireEvent.change(searchbox, { target: { value: "kind:merge_gate" } });

  expect(rowOrder()).toEqual(["ticket-alpha-1"]);

  fireEvent.change(searchbox, { target: { value: "kind:merge gate" } });
  expect(rowOrder()).toEqual(["ticket-alpha-1"]);

  fireEvent.change(searchbox, { target: { value: "status:stopped" } });
  expect(rowOrder()).toEqual(["ticket-alpha-3"]);
  expect(screen.getByRole("status")).toHaveTextContent("Showing 1 of 3");

  fireEvent.change(searchbox, { target: { value: "status:waiting_human" } });
  expect(rowOrder()).toEqual(["ticket-alpha-2"]);

  fireEvent.change(searchbox, { target: { value: "status:merge_gate" } });
  expect(rowOrder()).toEqual(["ticket-alpha-1"]);
});

test("an urgent entry in a hidden repo is not shown with an empty query or by a search that matches it", () => {
  const entries = [
    entry({ issue: 1, priority: 100, title: "Urgent visible" }),
    entry({
      repo: "beta",
      issue: 99,
      priority: 100,
      title: "Urgent hidden",
    }),
  ];
  render(
    ui(
      snapEntries(entries, {
        view: { repos: { beta: { shown: false } } },
      }),
    ),
  );

  expect(rowOrder()).toEqual(["ticket-alpha-1"]);

  const searchbox = screen.getByRole("searchbox", { name: /search/i });
  fireEvent.change(searchbox, { target: { value: "Urgent hidden" } });

  expect(screen.queryAllByTestId(/^ticket-.+-\d+$/)).toHaveLength(0);
});

test("clearing the query restores every row in the same order as before typing", () => {
  const entries = [
    entry({ issue: 1, title: "Alpha" }),
    entry({ issue: 2, title: "Beta" }),
    entry({ issue: 3, title: "Gamma" }),
  ];
  render(ui(snapEntries(entries)));
  const searchbox = screen.getByRole("searchbox", { name: /search/i });

  fireEvent.change(searchbox, { target: { value: "Beta" } });
  expect(rowOrder()).toEqual(["ticket-alpha-2"]);

  fireEvent.change(searchbox, { target: { value: "" } });
  expect(rowOrder()).toEqual([
    "ticket-alpha-1",
    "ticket-alpha-2",
    "ticket-alpha-3",
  ]);
});

describe("send state of the reply box", () => {
  // @ts-expect-error -- tower-web has no @types/node; vitest runs this in node
  const ROOT = resolve(process.cwd(), "..");
  let receiptResponse: () => Response;

  function receiptCalls(): string[] {
    return fetchMock.mock.calls
      .map((c) => String(c[0]))
      .filter((u) => u.startsWith("/api/receipt"));
  }

  function pickOption(t: ReturnType<typeof within>, group: RegExp) {
    return userEvent.click(
      within(t.getByRole("group", { name: group })).getByRole("button", {
        name: /^Select this option: /,
      }),
    );
  }

  beforeEach(() => {
    receiptResponse = () => json({ error: "no such receipt" }, 404);
    fetchMock.mockReset();
    fetchMock.mockImplementation(async (url: unknown) => {
      const u = String(url);
      if (u === "/api/command") return json({ id: "cmd1" });
      if (u.startsWith("/api/receipt")) return receiptResponse();
      if (u.startsWith("/api/command?"))
        return json({
          id: "cmd1",
          kind: "reply",
          status: "ok",
          receipt_id: "cmd1",
          detail: null,
          submitted_at: null,
          finished_at: null,
        });
      return json({});
    });
  });

  test.each([
    [
      "a refused receipt",
      { command: "cmd1", ok: false, error: "refused", cards: [] },
    ],
    [
      "a dry-run receipt",
      { command: "cmd1", ok: true, dry_run: true, cards: [] },
    ],
  ])("%s keeps the picks and unlocks Send reply", async (_name, body) => {
    receiptResponse = () => json(body);
    render(ui(snap([entry({ cards: [card("q1"), card("q2")] })])));
    const t = within(screen.getByTestId("ticket-alpha-12"));
    await pickOption(t, /Beta q1/);
    await pickOption(t, /Alpha q2/);
    await userEvent.click(t.getByRole("button", { name: "Send reply" }));
    await waitFor(() => expect(commandsPosted()).toHaveLength(1));
    await waitFor(() =>
      expect(t.getByRole("button", { name: "Send reply" })).toBeEnabled(),
    );
    expect(t.getByText("2 of 2 picked, not sent")).toBeInTheDocument();
  });

  test("unsent picks are counted as not sent", async () => {
    render(ui(snap([entry({ cards: [card("q1"), card("q2")] })])));
    const t = within(screen.getByTestId("ticket-alpha-12"));
    await pickOption(t, /Beta q1/);
    expect(t.getByText("1 of 2 picked, not sent")).toBeInTheDocument();
  });

  test("after a remount the in-flight command keeps Send locked and its receipt is still asked for", async () => {
    const first = render(ui(snap([entry()])));
    const t = within(screen.getByTestId("ticket-alpha-12"));
    await userEvent.type(t.getByRole("textbox", { name: /reply/i }), "x");
    await userEvent.click(t.getByRole("button", { name: "Send reply" }));
    await waitFor(() => expect(commandsPosted()).toHaveLength(1));
    const before = receiptCalls().length;
    first.unmount();

    render(ui(snap([entry()])));
    const again = within(screen.getByTestId("ticket-alpha-12"));
    await waitFor(() =>
      expect(again.getByRole("textbox", { name: /reply/i })).toBeDisabled(),
    );
    await waitFor(() => expect(receiptCalls().length).toBeGreaterThan(before));
    expect(receiptCalls().some((u) => u.includes("id=cmd1"))).toBe(true);
  });

  test("Stop waiting appears when the receipt lookup fails and unlocks Send reply", async () => {
    receiptResponse = () => json({ error: "gateway down" }, 500);
    render(ui(snap([entry()])));
    const t = within(screen.getByTestId("ticket-alpha-12"));
    await userEvent.type(t.getByRole("textbox", { name: /reply/i }), "x");
    await userEvent.click(t.getByRole("button", { name: "Send reply" }));
    const stop = await t.findByRole(
      "button",
      { name: "Stop waiting" },
      { timeout: 5000 },
    );
    await userEvent.click(stop);
    await waitFor(() =>
      expect(t.getByRole("button", { name: "Send reply" })).toBeEnabled(),
    );
  });

  test("a card the receipt leaves open is shown as sent but still open, with its typed words kept", async () => {
    receiptResponse = () =>
      json({
        command: "cmd1",
        ok: true,
        dry_run: false,
        issue: 12,
        cards: [
          {
            card: "q1",
            question: "Question q1?",
            before: "open",
            after: "answered",
            answer: "Beta q1",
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
    render(ui(snap([entry({ cards: [card("q1"), card("q2")] })])));
    const t = within(screen.getByTestId("ticket-alpha-12"));
    await pickOption(t, /Beta q1/);
    await pickOption(t, /Alpha q2/);
    await userEvent.type(
      t.getByRole("textbox", { name: /reply/i }),
      "half thought",
    );
    await userEvent.click(t.getByRole("button", { name: "Send reply" }));
    await waitFor(() =>
      expect(
        t.getByText("Sent, but this question is still open."),
      ).toBeInTheDocument(),
    );
  });

  test("plain option picks compose a reply that the flow3 fast path accepts", async () => {
    render(ui(snap([entry({ cards: [card("q1"), card("q2")] })])));
    const t = within(screen.getByTestId("ticket-alpha-12"));
    await pickOption(t, /Beta q1/);
    await pickOption(t, /Alpha q2/);
    await userEvent.click(t.getByRole("button", { name: "Send reply" }));
    await waitFor(() => expect(commandsPosted()).toHaveLength(1));
    const text = String(commandsPosted()[0]?.payload.text);

    const script = [
      "import json, sys",
      "sys.path.insert(0, sys.argv[1])",
      "from scripts.flow3.questions import _fast_path",
      "cards = json.loads(sys.argv[3])",
      "r = _fast_path(sys.argv[2], cards)",
      "print(json.dumps(None if r is None else {'picks': r.picks, 'group': r.group}))",
    ].join("\n");
    const cards = {
      q1: { options: [{ id: "a" }, { id: "b" }] },
      q2: { options: [{ id: "a" }, { id: "b" }] },
    };
    const out = execFileSync(
      "python3",
      ["-I", "-c", script, ROOT, text, JSON.stringify(cards)],
      { encoding: "utf8" },
    );
    expect(JSON.parse(out)).toEqual({
      picks: { q1: "b", q2: "a" },
      group: false,
    });
  });
});

function record(over: Record<string, unknown> = {}) {
  return {
    id: "c9",
    kind: "reply",
    status: "running",
    detail: null,
    submitted_at: new Date().toISOString(),
    finished_at: null,
    receipt_id: null,
    issue: 12,
    ...over,
  };
}

const withCommand = (e: NeedsEntry, over: Record<string, unknown> = {}) =>
  snap([e], { commands: { alpha: [record(over)] } } as Partial<Snapshot>);

const row12 = () => screen.getByTestId("ticket-alpha-12");
const inProgress = () => screen.queryByRole("region", { name: "In progress" });

test("sending hides the row at once and lists it under In progress", async () => {
  fetchMock.mockImplementation(async (url: unknown) => {
    const u = String(url);
    if (u.startsWith("/api/receipt")) return json({ error: "none yet" }, 404);
    if (u.startsWith("/api/command?")) return json(record({ id: "cmd1" }));
    return json({ id: "cmd1" });
  });
  render(ui(snap([entry()])));
  const t = within(row12());
  await userEvent.type(t.getByRole("textbox", { name: /reply/i }), "a");
  await userEvent.click(t.getByRole("button", { name: "Send reply" }));
  await waitFor(() => expect(row12()).not.toBeVisible());
  expect(inProgress()).toHaveTextContent("alpha#12 · reply");
});

test("a refused send brings the row back with the typed text", async () => {
  fetchMock.mockImplementation(async () => json({ error: "nope" }, 400));
  render(ui(snap([entry()])));
  const t = within(row12());
  await userEvent.type(t.getByRole("textbox", { name: /reply/i }), "keep me");
  await userEvent.click(t.getByRole("button", { name: "Send reply" }));
  expect(await t.findByRole("alert")).toHaveTextContent("nope");
  expect(row12()).toBeVisible();
  expect(t.getByRole("textbox", { name: /reply/i })).toHaveValue("keep me");
  expect(inProgress()).toBeNull();
});

test("a command record hides its row after a reload, until a new question arrives", () => {
  const { rerender } = render(ui(withCommand(entry())));
  expect(row12()).not.toBeVisible();
  rerender(ui(withCommand(entry({ cards: [card("q2")] }))));
  expect(row12()).toBeVisible();
  expect(inProgress()).toBeNull();
});

test("an ok command whose ticket is still waiting hides it only briefly", () => {
  const finished = (ago: number) => ({
    status: "ok",
    finished_at: new Date(Date.now() - ago).toISOString(),
  });
  const { unmount } = render(ui(withCommand(entry(), finished(1000))));
  expect(row12()).not.toBeVisible();
  unmount();
  render(ui(withCommand(entry(), finished(60_000))));
  expect(row12()).toBeVisible();
});

function manyEntries(...issues: number[]): Snapshot {
  const list = issues.map((issue) => entry({ issue }));
  return snap(list, {
    needs: { top: list, rest: {}, entries: list },
  } as Partial<Snapshot>);
}

const expandedOf = (issue: number) =>
  rowToggle(screen.getByTestId(`ticket-alpha-${issue}`)).getAttribute(
    "aria-expanded",
  );

test("collapsing the active ticket expands the next one and scrolls it to the top", async () => {
  const scroll = vi.fn();
  Element.prototype.scrollIntoView = scroll;
  render(ui(manyEntries(1, 2, 3)));
  expect(expandedOf(1)).toBe("true");
  expect(expandedOf(2)).toBe("false");
  await userEvent.click(rowToggle(screen.getByTestId("ticket-alpha-1")));
  expect(expandedOf(1)).toBe("false");
  expect(expandedOf(2)).toBe("true");
  expect(
    within(screen.getByTestId("ticket-alpha-1")).getByText(/set aside/),
  ).toBeInTheDocument();
  await waitFor(() =>
    expect(scroll.mock.contexts.at(-1)).toBe(
      screen.getByTestId("ticket-alpha-2"),
    ),
  );
});

test("a set-aside ticket can be opened again and then loses its tag", async () => {
  render(ui(manyEntries(1, 2)));
  await userEvent.click(rowToggle(screen.getByTestId("ticket-alpha-1")));
  await userEvent.click(rowToggle(screen.getByTestId("ticket-alpha-1")));
  expect(expandedOf(1)).toBe("true");
  expect(screen.queryByText(/set aside/)).toBeNull();
});

test("a ticket with new work after being set aside is active again", async () => {
  const { rerender } = render(ui(manyEntries(1, 2)));
  await userEvent.click(rowToggle(screen.getByTestId("ticket-alpha-1")));
  expect(expandedOf(2)).toBe("true");
  const fresh = [
    entry({ issue: 1, kind: "stop", reason: "broke", cards: [] }),
    entry({ issue: 2 }),
  ];
  rerender(
    ui(
      snap(fresh, {
        needs: { top: fresh, rest: {}, entries: fresh },
      } as Partial<Snapshot>),
    ),
  );
  expect(expandedOf(1)).toBe("true");
});

// Spec 18 (#1129): priority is not searched on Needs You either.
test("searching urgent or priority:urgent does not match an entry by its priority alone", () => {
  render(
    ui(snapEntries([entry({ issue: 1, priority: 100, title: "Fix parser" })])),
  );
  const searchbox = screen.getByRole("searchbox", { name: /search/i });
  fireEvent.change(searchbox, { target: { value: "urgent" } });
  expect(screen.queryAllByTestId(/^ticket-.+-\d+$/)).toHaveLength(0);
  fireEvent.change(searchbox, { target: { value: "priority:urgent" } });
  expect(screen.queryAllByTestId(/^ticket-.+-\d+$/)).toHaveLength(0);
  fireEvent.change(searchbox, { target: { value: "parser" } });
  expect(rowOrder()).toEqual(["ticket-alpha-1"]);
});

test("the receipt is still shown when the ticket left the list before its follow-up arrived", async () => {
  const one = entry({ issue: 1 });
  const step = (twelve: NeedsEntry | null) => {
    const list = twelve ? [one, twelve] : [one];
    return snap(list, {
      needs: { top: list, rest: {}, entries: list },
    } as Partial<Snapshot>);
  };
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  const view = (s: Snapshot) => (
    <QueryClientProvider client={client}>
      <NeedsYou snapshot={s} />
    </QueryClientProvider>
  );
  receiptReady = true;
  // The command has finished, and the old entry has not left the snapshot yet.
  const base = fetchMock.getMockImplementation();
  fetchMock.mockImplementation(async (url: unknown) =>
    String(url).startsWith("/api/command?")
      ? json(
          record({
            id: "cmd1",
            status: "ok",
            finished_at: new Date().toISOString(),
          }),
        )
      : base?.(url),
  );
  const { rerender } = render(view(step(entry())));
  const row = () => within(screen.getByTestId("ticket-alpha-12"));
  await userEvent.click(rowToggle(screen.getByTestId("ticket-alpha-12")));
  await userEvent.type(row().getByRole("textbox", { name: /reply/i }), "words");
  await userEvent.click(row().getByRole("button", { name: "Send reply" }));
  await waitFor(() =>
    expect(row().getByText("Alpha q1 chosen")).toBeInTheDocument(),
  );
  rerender(view(step(null)));
  expect(screen.queryByTestId("ticket-alpha-12")).toBeNull();
  rerender(
    view(step(entry({ cards: [card("q1-words-1", { followup_of: "q1" })] }))),
  );
  expect(row().getByText("Alpha q1 chosen")).toBeInTheDocument();
});

describe("a ticket you sent for that comes back about your words", () => {
  const followed = {
    "a check card": {
      followup_of: "q1",
      open_reason: "This is what I heard: x",
    },
    "a follow-up card": { followup_of: "q1" },
  };
  // Ticket 12 is ranked last by the server, and its reply is on its way.
  const step = (
    twelve: NeedsEntry | null,
    status = "ok",
    finished_at: string | null = null,
  ) => {
    const list = [entry({ issue: 1 }), entry({ issue: 2 })];
    if (twelve) list.push(twelve);
    return ui(
      snap(list, {
        needs: { top: list, rest: {}, entries: list },
        commands: { alpha: [record({ status, finished_at })] },
      } as Partial<Snapshot>),
    );
  };
  const SECOND = ["ticket-alpha-1", "ticket-alpha-12", "ticket-alpha-2"];
  const RANKED = ["ticket-alpha-1", "ticket-alpha-2", "ticket-alpha-12"];

  test.each(Object.entries(followed))(
    "%s moves it to second, whether or not it left the list",
    (_, over) => {
      const back = entry({ cards: [card("q1-words-1", over)] });
      const left = render(step(entry(), "running"));
      left.rerender(step(null));
      left.rerender(step(back));
      expect(rowOrder()).toEqual(SECOND);
      left.unmount();

      const stayed = render(step(entry(), "running"));
      stayed.rerender(step(back));
      expect(rowOrder()).toEqual(SECOND);
    },
  );

  test("a row you have typed in stays active when a returned ticket moves up", async () => {
    const back = entry({
      cards: [card("q1-words-1", followed["a follow-up card"])],
    });
    const { rerender } = render(step(entry(), "running"));
    rerender(step(null));
    await userEvent.type(
      within(screen.getByTestId("ticket-alpha-1")).getByRole("textbox", {
        name: /reply/i,
      }),
      "half a thought",
    );
    rerender(step(back));
    expect(rowOrder()).toEqual(SECOND);
    expect(expandedOf(1)).toBe("true");
    expect(expandedOf(12)).toBe("false");
  });

  test("it still moves to second when the old entry lingers past the settle time", () => {
    const { rerender } = render(step(entry(), "running"));
    // The command finished long ago and the old entry is still listed.
    const long = "2000-01-01T00:00:00Z";
    const back = entry({
      cards: [card("w", followed["a follow-up card"])],
    });
    rerender(step(entry(), "ok", long));
    rerender(step(null, "ok", long));
    rerender(step(back, "ok", long));
    expect(rowOrder()).toEqual(SECOND);
  });

  test("it goes below the ticket being read when that one is not first", async () => {
    const back = entry({
      cards: [card("q1-words-1", followed["a follow-up card"])],
    });
    const { rerender } = render(step(entry(), "running"));
    rerender(step(null));
    await userEvent.click(rowToggle(screen.getByTestId("ticket-alpha-1")));
    expect(expandedOf(2)).toBe("true");
    rerender(step(back));
    expect(rowOrder()).toEqual(RANKED);
    expect(expandedOf(2)).toBe("true");
  });

  test("an unchanged ticket that was first comes back second", () => {
    const list = [entry(), entry({ issue: 1 }), entry({ issue: 2 })];
    const at = (status: string, finished_at: string | null) =>
      ui(
        snap(list, {
          needs: { top: list, rest: {}, entries: list },
          commands: { alpha: [record({ status, finished_at })] },
        } as Partial<Snapshot>),
      );
    const { rerender } = render(at("running", null));
    rerender(at("ok", "2000-01-01T00:00:00Z"));
    expect(rowOrder()).toEqual(SECOND);
  });

  test("an ordinary new question brings it back at its ranked place", () => {
    const { rerender } = render(step(entry(), "running"));
    rerender(step(null));
    rerender(step(entry({ cards: [card("q2")] })));
    expect(rowOrder()).toEqual(RANKED);
  });

  test("a follow-up on a ticket you did not send for here is not moved", () => {
    const list = [entry({ issue: 1 })];
    const { rerender } = render(ui(snap(list)));
    rerender(
      ui(snap([entry({ cards: [card("w", { followup_of: "q1" })] }), ...list])),
    );
    expect(rowOrder()).toEqual(["ticket-alpha-1", "ticket-alpha-12"]);
  });
});
