// T22: the receipt shows the person's own words as the recorded answer, with how each card was taken.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import type { NeedsEntry, QuestionCard, Receipt } from "../types";
import { TicketRow } from "./TicketRow";

const taken = [
  { id: "q1", how: "option", label: "picked", text: "go with the first one" },
  { id: "q2", how: "read_as", label: "read as", text: "keep it small for now" },
  { id: "q3", how: "sent_back", label: "sent back", text: "hmm, it depends" },
  {
    id: "q4",
    how: "followup",
    label: "follow-up asked",
    text: "yes, but what about old rows?",
  },
] as const;

function card(id: string): QuestionCard {
  return {
    id,
    status: "open",
    kind: "approach",
    stage: "plan",
    ticket: { issue: 12, title: "Ticket", purpose: "Purpose", stage: "plan" },
    decision: `Question ${id}?`,
    why: `Context ${id}`,
    options: [
      { id: "a", label: "Alpha", consequence: "does a" },
      { id: "b", label: "Beta", consequence: "does b" },
    ],
    experts: [],
    recommended: "a",
    themes: [],
    similar: [],
  };
}

const entry: NeedsEntry = {
  repo: "alpha",
  issue: 12,
  kind: "question",
  priority: "normal",
  cards: taken.map((t) => card(t.id)),
  waiting_secs: 60,
  title: "Ticket twelve",
  flow: "12-ticket-aaaa",
  stage: "plan",
  since: "2026-12-01T10:00:00+00:00",
  reason: null,
};

const receipt: Receipt = {
  command: "cmd1",
  issue: 12,
  ok: true,
  cards: taken.map((t) => ({
    card: t.id,
    question: `Question ${t.id}?`,
    before: "open",
    after: t.how === "sent_back" ? "open" : "answered",
    answer: t.how === "sent_back" ? "" : "a",
  })),
  entries: taken.map((t) => ({ question_id: t.id, how: t.how, text: t.text })),
};

afterEach(() => {
  vi.unstubAllGlobals();
  localStorage.clear();
});

test("T22: the receipt shows the person's words and how each card was taken", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: unknown) => {
      const u = String(url);
      const body = u.startsWith("/api/receipt")
        ? receipt
        : u.startsWith("/api/command?")
          ? { id: "cmd1", status: "ok", receipt_id: "cmd1" }
          : { id: "cmd1" };
      return new Response(JSON.stringify(body), { status: 200 });
    }),
  );
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  render(
    <QueryClientProvider client={client}>
      <TicketRow entry={entry} worktree={null} expanded onToggle={() => {}} />
    </QueryClientProvider>,
  );
  fireEvent.change(screen.getByRole("textbox", { name: "Reply" }), {
    target: { value: taken.map((t) => `${t.id}: ${t.text}`).join("\n") },
  });
  fireEvent.click(screen.getByRole("button", { name: "Send reply" }));

  // One receipt line holds the words, the plain label and the internal term beside it.
  await waitFor(() => {
    const lines = screen
      .getAllByRole("listitem")
      .map((li) => li.textContent ?? "");
    for (const t of taken) {
      const how = new RegExp(`${t.label} \\(\`?${t.how}\`?\\)`, "i");
      expect(lines.filter((l) => l.includes(t.text))).toEqual([
        expect.stringMatching(how),
      ]);
    }
  });
});
