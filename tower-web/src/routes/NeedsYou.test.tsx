// Assumed interface (the implementer writes routes/NeedsYou.tsx, api.ts and types.ts to match):
//
//   export function NeedsYou(props: { snapshot: Snapshot }): JSX.Element
//
//   It renders inside a TanStack QueryClientProvider (the tests provide one). It calls api.ts (fetch), never
//   fetch directly. Snapshot is the /api/snapshot JSON from scripts/tower/server.py:
//     { repos: string[]; view: { repos: Record<string, { shown?: boolean }> };
//       flows: Record<string, unknown[]>;
//       needs: { top: NeedsEntry[]; rest: Record<repo, Record<kind, number>> };
//       counts: Record<string, unknown> }
//     NeedsEntry = { repo: string; issue: number; kind: "question" | "merge_gate" | "stop";
//                    priority: "urgent" | "high" | "normal" | "low"; cards: QuestionCard[];
//                    waiting_secs: number; title: string; flow: string; stage: string; since: string;
//                    reason: string | null }
//     (QuestionCard: see components/Card.test.tsx.)
//
// Rendering contract:
//   - Each entry is a container with data-testid="ticket-<repo>-<issue>" holding its title and its cards
//     (via Card).
//   - Entries of a repo that the view hides (view.repos[repo].shown === false) are NOT rendered unless the
//     entry's priority is "urgent". The component filters itself; it does not rely on the server having done it.
//   - Question entry: one textbox with accessible name /reply/i and a button named "Send reply". Sending POSTs
//     /api/command {repo, kind: "reply", payload: {issue, text}} via api.postCommand. From the send until the
//     receipt exists, the textbox and the Send button are disabled. The receipt is fetched with
//     api.getReceipt(repo, id), polled at an interval of 1 second or less while it answers 404; when it
//     arrives the box is enabled again (cleared) and the receipt is shown: for each receipt card, its question
//     text and its answer (or "open" when after === "open").
//   - An option button on a card POSTs kind "answer_option", payload {issue, card: card.id, option: option.id}.
//   - Merge gate entry: buttons "Merge", "Send back" and "Stop" and a textbox with name /notes/i. They POST
//     kind "merge", payload {issue, action: "merge" | "send_back" | "stop", notes: <notes text>}.
//   - Stop entry: shows entry.reason and a button "Resume" that POSTs kind "resume", payload {issue}.
//   - Counts for everything else: an element data-testid="needs-rest" whose text contains each repo name in
//     needs.rest and the number of waiting items of each kind.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { TOKEN_KEY } from "../api";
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
  await userEvent.click(screen.getByRole("button", { name: /Beta q1/ }));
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

test("a merge gate offers merge, send back with notes, and stop", async () => {
  render(ui(snap([entry({ kind: "merge_gate", cards: [], issue: 20 })])));
  const t = within(screen.getByTestId("ticket-alpha-20"));
  await userEvent.click(t.getByRole("button", { name: "Merge" }));
  await userEvent.type(
    t.getByRole("textbox", { name: /notes/i }),
    "fix the naming",
  );
  await userEvent.click(t.getByRole("button", { name: "Send back" }));
  await userEvent.click(t.getByRole("button", { name: "Stop" }));
  await waitFor(() => expect(commandsPosted()).toHaveLength(3));
  const posted = commandsPosted();
  expect(posted[0]?.kind).toBe("merge");
  expect(posted[0]?.payload).toMatchObject({ issue: 20, action: "merge" });
  expect(posted[1]?.payload).toMatchObject({
    issue: 20,
    action: "send_back",
    notes: "fix the naming",
  });
  expect(posted[2]?.payload).toMatchObject({ issue: 20, action: "stop" });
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

test("everything beyond the top tickets is shown as counts per repo", () => {
  render(
    ui(
      snap([entry()], {
        needs: { top: [entry()], rest: { beta: { question: 4, stop: 2 } } },
      }),
    ),
  );
  const rest = screen.getByTestId("needs-rest");
  expect(rest).toHaveTextContent("beta");
  expect(rest).toHaveTextContent("4");
  expect(rest).toHaveTextContent("2");
});
