// T20: a ticket that comes back with a sent-back card goes to the top of Needs You, so it is seen again.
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

function entry(issue: number, cards = [card(`q${issue}`)]): NeedsEntry {
  return {
    repo: "alpha",
    issue,
    kind: "question",
    priority: "normal",
    cards,
    waiting_secs: 60,
    title: `Ticket number ${issue}`,
    flow: `${issue}-ticket-aaaa`,
    stage: "plan",
    since: "2026-12-01T10:00:00+00:00",
    reason: null,
  };
}

function snap(entries: NeedsEntry[]): Snapshot {
  return {
    repos: ["alpha"],
    view: { repos: {} },
    flows: {},
    needs: { top: entries, rest: {}, entries },
    counts: {},
  } as Snapshot;
}

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

beforeEach(() => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: unknown) => {
      const u = String(url);
      if (u.startsWith("/api/receipt")) return json({ error: "none yet" }, 404);
      if (u.startsWith("/api/command?")) {
        return json({
          id: "cmd1",
          kind: "reply",
          status: "running",
          detail: null,
          submitted_at: new Date().toISOString(),
          finished_at: null,
          receipt_id: null,
          issue: 3,
        });
      }
      return json({ id: "cmd1" });
    }),
  );
  sessionStorage.setItem(TOKEN_KEY, "tok");
});

afterEach(() => {
  vi.unstubAllGlobals();
  sessionStorage.clear();
  localStorage.clear();
});

const rowOrder = () =>
  screen
    .getAllByTestId(/^ticket-.+-\d+$/)
    .map((r) => r.getAttribute("data-testid"));

test("a returned ticket with a sent-back card moves to the top", async () => {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  const ui = (entries: NeedsEntry[]) => (
    <QueryClientProvider client={client}>
      <NeedsYou snapshot={snap(entries)} />
    </QueryClientProvider>
  );
  const { rerender } = render(ui([entry(1), entry(2), entry(3)]));

  // Answer the third ticket in your own words; it leaves the list while it is worked on.
  const row = within(screen.getByTestId("ticket-alpha-3"));
  await userEvent.click(row.getByRole("button", { name: /Ticket number 3/ }));
  await userEvent.type(
    row.getByRole("textbox", { name: /reply/i }),
    "hmm, depends",
  );
  await userEvent.click(row.getByRole("button", { name: "Send reply" }));
  await waitFor(() =>
    expect(screen.getByTestId("ticket-alpha-3")).not.toBeVisible(),
  );
  rerender(ui([entry(1), entry(2)]));
  expect(screen.queryByTestId("ticket-alpha-3")).toBeNull();

  // It comes back with the question sent back. The server still ranks it last.
  const sentBack = card("q3-again", {
    followup_of: "q3",
    open_reason: "This is what I heard: hmm, depends",
  });
  rerender(ui([entry(1), entry(2), entry(3, [sentBack])]));

  await waitFor(() =>
    expect(rowOrder()).toEqual([
      "ticket-alpha-3",
      "ticket-alpha-1",
      "ticket-alpha-2",
    ]),
  );
  expect(screen.getByTestId("ticket-alpha-3")).toBeVisible();
});
