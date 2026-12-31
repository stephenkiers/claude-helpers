// Tests for TicketRow.tsx: the R3 similar-list retention (#681 review M6, L7) and the read-only header (M3).
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import type { NeedsEntry, QuestionCard, Similar } from "../types";
import { TicketRow } from "./TicketRow";

const MUTED =
  /Similar past decisions load for the first 3 tickets of each repo in Needs you order/;

const precedent: Similar = {
  key: "9:q0:2026-11-02T10:00:00+00:00",
  ts: "2026-11-02T10:00:00+00:00",
  issue: 9,
  question: "Earlier question Quux?",
  answer_text: "Earlier answer Quux",
};

function card(over: Partial<QuestionCard> = {}): QuestionCard {
  return {
    id: "q1",
    status: "open",
    kind: "approach",
    stage: "plan",
    ticket: { issue: 12, title: "Ticket", purpose: "Purpose", stage: "plan" },
    decision: "Question q1?",
    why: "Context q1",
    options: [
      { id: "a", label: "Alpha", consequence: "does a" },
      { id: "b", label: "Beta", consequence: "does b" },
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
    kind: "decision",
    status: "waiting_human",
    priority: 30,
    cards: [card()],
    waiting_secs: 60,
    title: "Ticket twelve",
    flow: "12-ticket-aaaa",
    stage: "plan",
    since: "2026-12-01T10:00:00+00:00",
    reason: null,
    ...over,
  };
}

let client: QueryClient;

function wrap(node: ReactNode) {
  return <QueryClientProvider client={client}>{node}</QueryClientProvider>;
}

function row(e: NeedsEntry, over: { readOnly?: boolean } = {}) {
  return wrap(
    <TicketRow
      entry={e}
      worktree={null}
      expanded
      onToggle={() => {}}
      readOnly={over.readOnly}
    />,
  );
}

beforeEach(() => {
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => new Response(JSON.stringify({}), { status: 200 })),
  );
});

afterEach(() => {
  vi.unstubAllGlobals();
  Reflect.deleteProperty(Element.prototype, "scrollIntoView");
  localStorage.clear();
});

test("R3: an enriched card keeps its similar list after the entry becomes unenriched", () => {
  const { rerender } = render(
    row(entry({ enriched: true, cards: [card({ similar: [precedent] })] })),
  );
  expect(screen.getByText(/Earlier question Quux\?/)).toBeInTheDocument();

  rerender(row(entry({ enriched: false, cards: [card({ similar: [] })] })));
  expect(screen.getByText(/Earlier question Quux\?/)).toBeInTheDocument();
  expect(screen.queryByText(MUTED)).not.toBeInTheDocument();
});

test("an enriched entry whose similar list is now empty drops the old precedents", () => {
  const { rerender } = render(
    row(entry({ enriched: true, cards: [card({ similar: [precedent] })] })),
  );
  expect(screen.getByText(/Earlier question Quux\?/)).toBeInTheDocument();

  rerender(row(entry({ enriched: true, cards: [card({ similar: [] })] })));
  expect(screen.queryByText(/Earlier question Quux\?/)).not.toBeInTheDocument();

  // Nothing is retained after the empty enriched list, so an unenriched entry shows the muted line.
  rerender(row(entry({ enriched: false, cards: [card({ similar: [] })] })));
  expect(screen.queryByText(/Earlier question Quux\?/)).not.toBeInTheDocument();
  expect(screen.getByText(MUTED)).toBeInTheDocument();
});

test("a read-only row says it is no longer waiting in its header and disables its priority", () => {
  render(row(entry(), { readOnly: true }));
  const header = screen.getByRole("button", { expanded: true });
  expect(header).toHaveTextContent(/no longer waiting/);
  expect(header).not.toHaveTextContent(/waiting 60s/);
  expect(
    screen.getByRole("combobox", { name: /Priority for #12/ }),
  ).toBeDisabled();
  expect(screen.getByTestId("ticket-alpha-12")).toHaveClass("opacity-60");
});

test("a live row shows how long it has waited and keeps its priority enabled", () => {
  render(row(entry()));
  const header = screen.getByRole("button", { expanded: true });
  expect(header).toHaveTextContent(/waiting 60s/);
  expect(header).not.toHaveTextContent(/no longer waiting/);
  expect(
    screen.getByRole("combobox", { name: /Priority for #12/ }),
  ).toBeEnabled();
  expect(screen.getByTestId("ticket-alpha-12")).not.toHaveClass("opacity-60");
});

const HINT = /use Send back with/;

function gateRow(head: string | null, flow = "7-old") {
  return row(
    entry({
      kind: "merge",
      status: "merge_gate",
      issue: 7,
      flow,
      head,
      cards: [],
    }),
  );
}

// Send a merge whose POST is refused with `error`, and wait for the refusal to show.
async function refusedMerge(error: string) {
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => new Response(JSON.stringify({ error }), { status: 400 })),
  );
  fireEvent.click(screen.getByRole("button", { name: "Merge" }));
  fireEvent.click(screen.getByRole("button", { name: "Confirm merge" }));
  await waitFor(() =>
    expect(screen.getByRole("alert")).toHaveTextContent(error),
  );
}

test("a branch-moved refusal shows the re-ship hint", async () => {
  const { unmount } = render(gateRow("abcdef123456"));
  await refusedMerge(
    "#7's branch moved to abcdef123456 since the decision (was 123456abcdef); decide again",
  );
  expect(screen.getByText(HINT)).toBeInTheDocument();
  unmount();
});

test("a not-at-merge-gate or flow-changed refusal does not show the re-ship hint", async () => {
  const refusals = [
    "#7 is not at its merge gate (now merge/running); decide again",
    "the flow for #7 is now 7-new, not 7-old; decide again",
  ];
  for (const error of refusals) {
    const { unmount } = render(gateRow("abcdef123456"));
    await refusedMerge(error);
    expect(screen.queryByText(HINT)).not.toBeInTheDocument();
    unmount();
  }
});

test("a merge that is accepted for one gate is enabled again when a new gate arrives", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (_url: string, init?: RequestInit) =>
      init?.method === "POST"
        ? new Response(JSON.stringify({ id: "c1" }), { status: 200 })
        : new Response(JSON.stringify({ id: "c1", status: "ok" }), {
            status: 200,
          }),
    ),
  );
  const { rerender } = render(gateRow("abcdef123456"));
  fireEvent.click(screen.getByRole("button", { name: "Merge" }));
  fireEvent.click(screen.getByRole("button", { name: "Confirm merge" }));
  await waitFor(() => expect(screen.getByText("Done")).toBeInTheDocument());
  expect(screen.getByRole("button", { name: "Merge" })).toBeDisabled();

  rerender(gateRow("fedcba654321"));
  expect(screen.getByRole("button", { name: "Merge" })).toBeEnabled();
});

test("the header chevron turns when the row is expanded", () => {
  const { rerender } = render(row(entry()));
  expect(screen.getByTestId("ticket-chevron")).toHaveClass("rotate-90");
  rerender(
    wrap(
      <TicketRow
        entry={entry()}
        worktree={null}
        expanded={false}
        onToggle={() => {}}
      />,
    ),
  );
  expect(screen.getByTestId("ticket-chevron")).not.toHaveClass("rotate-90");
});

test("picking brings the next open question to the top, then the reply box", () => {
  const seen: string[] = [];
  Element.prototype.scrollIntoView = function (this: Element) {
    seen.push(this.id);
  };
  render(
    row(
      entry({
        cards: [card(), card({ id: "q2", decision: "Question q2?" })],
      }),
    ),
  );
  const pick = () =>
    fireEvent.click(
      screen.getAllByRole("button", {
        name: "Select this option: Alpha",
      })[0] as HTMLElement,
    );
  pick();
  pick();
  expect(seen).toEqual(["card-alpha-12-q2", "replybox-alpha-12"]);
});

// Reply to q1 in words, then wait for the receipt that says they were passed on.
async function replied() {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) => {
      const body = String(url).startsWith("/api/receipt")
        ? {
            command: "c1",
            issue: 12,
            ok: true,
            cards: [
              {
                card: "q1",
                question: "Question q1?",
                before: "open",
                after: "answered",
                answer: "do it in two",
              },
            ],
            entries: [
              { question_id: "q1", how: "own_words", text: "do it in two" },
            ],
          }
        : { id: "c1", status: "ok", receipt_id: "c1" };
      return new Response(JSON.stringify(body), { status: 200 });
    }),
  );
  const view = render(row(entry()));
  fireEvent.change(screen.getByRole("textbox", { name: "Reply" }), {
    target: { value: "q1: do it in two" },
  });
  fireEvent.click(screen.getByRole("button", { name: "Send reply" }));
  await screen.findByText(/passed on as written/);
  return view;
}

test("the receipt stays when a card follows up on the words, and says what became of them", async () => {
  const { rerender } = await replied();
  const next = { id: "q1-words-1", followup_of: "q1" };
  rerender(row(entry({ cards: [card(next)] })));
  expect(screen.getByRole("listitem")).toHaveTextContent(
    /do it in two \(nothing done yet, a follow-up question/,
  );
  rerender(
    row(entry({ cards: [card({ ...next, open_reason: "I heard: two" })] })),
  );
  expect(screen.getByRole("listitem")).toHaveTextContent(/not clear enough/);
  expect(screen.getByText("I heard: two")).toBeInTheDocument();
  expect(screen.getByRole("textbox", { name: "Reply" })).toBeEnabled();
});

test("the receipt goes when an unrelated question arrives", async () => {
  const { rerender } = await replied();
  rerender(row(entry({ cards: [card({ id: "q7" })] })));
  await waitFor(() => expect(screen.queryByText(/do it in two/)).toBeNull());
});
