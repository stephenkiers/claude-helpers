// Send-state behaviour of NeedsYou's reply box: refused and dry-run receipts keep picks and unlock Send,
// unsent picks are counted, a remount keeps the in-flight command, Stop waiting unlocks a failed lookup,
// a card left open keeps its words, and plain option picks compose a reply the flow3 fast path accepts.
// @ts-expect-error -- tower-web has no @types/node; vitest runs this in node
import { execFileSync } from "node:child_process";
// @ts-expect-error -- tower-web has no @types/node; vitest runs this in node
import { resolve } from "node:path";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { TOKEN_KEY } from "../api";
import type { NeedsEntry, QuestionCard, Snapshot } from "../types";
import { NeedsYou } from "./NeedsYou";

// @ts-expect-error -- tower-web has no @types/node; vitest runs this in node
const ROOT = resolve(process.cwd(), "..");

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
    experts: [],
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

function snap(top: NeedsEntry[]): Snapshot {
  return {
    repos: ["alpha"],
    view: { repos: {} },
    flows: {},
    needs: { top, rest: {} },
    counts: {},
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
let receiptResponse: () => Response = () =>
  json({ error: "no such receipt" }, 404);

function commandsPosted(): {
  repo: string;
  kind: string;
  payload: Record<string, unknown>;
}[] {
  return fetchMock.mock.calls
    .filter((c) => String(c[0]) === "/api/command")
    .map((c) => JSON.parse(String((c[1] as RequestInit).body)));
}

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
  vi.stubGlobal("fetch", fetchMock);
  sessionStorage.setItem(TOKEN_KEY, "tok");
});

afterEach(() => {
  vi.unstubAllGlobals();
  sessionStorage.clear();
  localStorage.clear();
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
