// The typed reply is kept per ticket until a successful send.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import type { NeedsEntry } from "../types";
import { TicketRow } from "./TicketRow";

function row(issue = 12) {
  const entry: NeedsEntry = {
    repo: "alpha",
    issue,
    kind: "decision",
    status: "waiting_human",
    priority: 30,
    cards: [
      {
        id: "q1",
        status: "open",
        kind: "approach",
        stage: "plan",
        ticket: { issue, title: "Ticket", purpose: "Purpose", stage: "plan" },
        decision: "Question q1?",
        why: "Context q1",
        options: [{ id: "a", label: "Alpha", consequence: "does a" }],
        experts: [],
        recommended: "a",
        themes: [],
        similar: [],
      },
    ],
    waiting_secs: 60,
    title: `Ticket ${issue}`,
    flow: `${issue}-ticket-aaaa`,
    stage: "plan",
    since: "2026-12-01T10:00:00+00:00",
    reason: null,
  };
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return (
    <QueryClientProvider client={client}>
      <TicketRow entry={entry} worktree={null} expanded onToggle={() => {}} />
    </QueryClientProvider>
  );
}

const box = () => screen.getByRole("textbox", { name: "Reply" });
const type = (value: string) => fireEvent.change(box(), { target: { value } });

/** Every command is accepted, and its receipt says `ok`. */
function serve(ok: boolean) {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) => {
      const body = String(url).startsWith("/api/receipt")
        ? { command: "c1", issue: 12, ok, cards: [], entries: [] }
        : { id: "c1", status: "ok", receipt_id: "c1" };
      return new Response(JSON.stringify(body), { status: 200 });
    }),
  );
}

beforeEach(() => serve(true));

afterEach(() => {
  vi.unstubAllGlobals();
  localStorage.clear();
});

test("text typed but not sent is still there after the row unmounts and mounts again", () => {
  const { unmount } = render(row());
  type("half a thought");
  unmount();
  render(row());
  expect(box()).toHaveValue("half a thought");
});

test("a successful receipt clears the text for good", async () => {
  const { unmount } = render(row());
  type("do it");
  fireEvent.click(screen.getByRole("button", { name: "Send reply" }));
  await waitFor(() => expect(box()).toHaveValue(""));
  unmount();
  render(row());
  expect(box()).toHaveValue("");
});

test("a refused receipt keeps the text, also after a remount", async () => {
  serve(false);
  const { unmount } = render(row());
  type("do it");
  fireEvent.click(screen.getByRole("button", { name: "Send reply" }));
  await screen.findByRole("alert");
  expect(box()).toHaveValue("do it");
  unmount();
  render(row());
  expect(box()).toHaveValue("do it");
});

test("another ticket never sees it, mounted fresh or in the same row", () => {
  const { rerender, unmount } = render(row(12));
  type("for twelve");
  rerender(row(13));
  expect(box()).toHaveValue("");
  rerender(row(12));
  expect(box()).toHaveValue("for twelve");
  unmount();
  render(row(13));
  expect(box()).toHaveValue("");
});

test("text shaped like a secret is not written to browser storage", () => {
  render(row());
  type(`token ghp_${"a".repeat(36)}`);
  expect(localStorage.getItem("tower:reply:alpha#12")).toBeNull();
});
