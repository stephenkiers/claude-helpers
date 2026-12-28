// Tests for the merge gate in TicketRow.tsx: the head the human looked at travels with the merge decision (#688).
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import type { NeedsEntry } from "../types";
import { TicketRow } from "./TicketRow";

const HEAD = "abc1234def567890000011112222333344445555";
const NEW_HEAD = "fed9876cba543210000011112222333344445555";
const FLOW = "12-ticket-aaaa";
const NOT_CHECKED = /Not checked: no recorded head/;
const CHANGED = /The branch changed since you looked\. Review it again\./;

function entry(over: Partial<NeedsEntry> = {}): NeedsEntry {
  return {
    repo: "alpha",
    issue: 12,
    kind: "merge",
    status: "merge_gate",
    priority: 30,
    cards: [],
    waiting_secs: 60,
    title: "Ticket twelve",
    flow: FLOW,
    stage: "ship",
    since: "2026-12-01T10:00:00+00:00",
    reason: null,
    head: HEAD,
    ...over,
  };
}

let client: QueryClient;
let posts: unknown[];
/** What GET /api/command answers; null means the server does not know the id yet (404). */
let record: Record<string, unknown> | null;

function row(e: NeedsEntry) {
  return (
    <QueryClientProvider client={client}>
      <TicketRow entry={e} worktree={null} expanded onToggle={() => {}} />
    </QueryClientProvider>
  );
}

const button = (name: string) => screen.getByRole("button", { name });
const queryButton = (name: string) => screen.queryByRole("button", { name });
const notesBox = () => screen.getByRole("textbox", { name: "Notes" });
const card = () => screen.getByTestId("ticket-alpha-12");

/** The payload of the one merge command posted. */
async function postedPayload() {
  await waitFor(() => expect(posts).toHaveLength(1));
  expect(posts[0]).toMatchObject({ repo: "alpha", kind: "merge" });
  return (posts[0] as { payload: Record<string, unknown> }).payload;
}

beforeEach(() => {
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  posts = [];
  record = null;
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      if (init?.method === "POST" && url === "/api/command") {
        posts.push(JSON.parse(String(init.body)));
        return new Response(JSON.stringify({ id: "cmd-1" }), { status: 200 });
      }
      if (url.startsWith("/api/command?") && record) {
        return new Response(JSON.stringify(record), { status: 200 });
      }
      return new Response(JSON.stringify({ error: "not found" }), {
        status: 404,
      });
    }),
  );
});

afterEach(() => {
  vi.unstubAllGlobals();
});

test("T7: the card shows the short sha, and Confirm merge posts the flow and head", async () => {
  render(row(entry()));
  expect(card()).toHaveTextContent(HEAD.slice(0, 7));

  fireEvent.click(button("Merge"));
  fireEvent.click(button("Confirm merge"));

  expect(await postedPayload()).toStrictEqual({
    issue: 12,
    action: "merge",
    flow: FLOW,
    head: HEAD,
  });
});

test("T7: Send back posts the flow and notes, without a head", async () => {
  render(row(entry()));
  fireEvent.change(notesBox(), { target: { value: "Rename it" } });
  fireEvent.click(button("Send back"));

  expect(await postedPayload()).toStrictEqual({
    issue: 12,
    action: "send_back",
    flow: FLOW,
    notes: "Rename it",
  });
});

test("T7: Stop posts the flow, without a head", async () => {
  render(row(entry()));
  fireEvent.click(button("Stop"));

  expect(await postedPayload()).toStrictEqual({
    issue: 12,
    action: "stop",
    flow: FLOW,
  });
});

test("T8: with no recorded head the card says so and the merge carries no head key", async () => {
  render(row(entry({ head: null })));
  expect(card()).toHaveTextContent(NOT_CHECKED);

  fireEvent.click(button("Merge"));
  fireEvent.click(button("Confirm merge"));

  const payload = await postedPayload();
  expect(payload).not.toHaveProperty("head");
  expect(payload).toStrictEqual({ issue: 12, action: "merge", flow: FLOW });
});

test("T9: a head that changes during the confirm step closes it and posts nothing", async () => {
  const { rerender } = render(row(entry()));
  fireEvent.click(button("Merge"));
  expect(button("Confirm merge")).toBeInTheDocument();
  expect(card()).not.toHaveTextContent(CHANGED);

  rerender(row(entry({ head: NEW_HEAD })));

  await waitFor(() => expect(card()).toHaveTextContent(CHANGED));
  expect(queryButton("Confirm merge")).not.toBeInTheDocument();
  expect(button("Merge")).toBeEnabled();
  expect(posts).toHaveLength(0);
});

test("T10: a 'decide again' failure shows the error, offers Merge again and keeps the notes", async () => {
  const detail = `#12's branch moved to ${NEW_HEAD.slice(0, 12)} since the decision (was ${HEAD.slice(0, 12)}); decide again`;
  record = {
    id: "cmd-1",
    kind: "merge",
    status: "error",
    detail,
    submitted_at: "2026-12-01T10:01:00+00:00",
    finished_at: "2026-12-01T10:01:01+00:00",
    receipt_id: null,
  };
  render(row(entry()));
  fireEvent.change(notesBox(), { target: { value: "Looks good" } });
  fireEvent.click(button("Merge"));
  fireEvent.click(button("Confirm merge"));

  await waitFor(() => expect(card()).toHaveTextContent(detail));
  expect(button("Merge")).toBeEnabled();
  expect(notesBox()).toHaveValue("Looks good");
  // The failure only counts for this change if the decision named what was looked at.
  expect(await postedPayload()).toMatchObject({ flow: FLOW, head: HEAD });
});
