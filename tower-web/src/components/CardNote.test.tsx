// #1513: a put away proposed from typed words sends what the person reviewed, and nothing else.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import type { NeedsEntry, PutAway } from "../types";
import { CardNote } from "./CardNote";

const TOKEN = "0a1b2c3d4e5f";

function putAway(token: string, can = true): PutAway {
  return {
    can,
    why: can ? "" : "Its driver may still be working.",
    command: "flow3 abandon 12",
    drops: {
      status: "waiting_human",
      questions: [],
      pr: null,
      steps: [],
      panel_waiting: false,
      agents: [],
      unknown: [],
      merged_hint: false,
      token,
    },
  };
}

function entry(info: PutAway): NeedsEntry {
  return {
    repo: "alpha",
    issue: 12,
    kind: "problem",
    status: "stopped",
    priority: 30,
    cards: [],
    waiting_secs: 60,
    title: "Ticket twelve",
    flow: "12-ticket-aaaa",
    stage: "fix",
    since: "2026-12-01T10:00:00+00:00",
    reason: "check failed",
    followups: [],
    waited_on_by: [],
    put_away: info,
  };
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

afterEach(() => vi.unstubAllGlobals());

const view = (info: PutAway) => (
  <QueryClientProvider client={client}>
    <CardNote entry={entry(info)} />
  </QueryClientProvider>
);

async function propose() {
  await userEvent.type(screen.getByLabelText(/Or say what to do/), "drop it");
  await userEvent.click(
    screen.getByRole("button", { name: "Suggest an action" }),
  );
  await screen.findByTestId("note-proposal");
}

const yes = () => screen.getByRole("button", { name: "Yes: Put away" });

test("a changed summary blocks the confirm until the new one is loaded", async () => {
  const { rerender } = render(view(putAway(TOKEN)));
  await propose();
  rerender(view(putAway("ffffffffffff")));
  expect(yes()).toBeDisabled();
  await userEvent.click(
    screen.getByRole("button", { name: "Load the new summary" }),
  );
  await userEvent.click(yes());
  await waitFor(() => expect(posts).toHaveLength(2));
  expect(posts[1]?.payload).toStrictEqual({
    issue: 12,
    yes: true,
    expect: "ffffffffffff",
  });
});

test("a flow that can no longer be put away says why and has no button", async () => {
  const { rerender } = render(view(putAway(TOKEN)));
  await propose();
  rerender(view(putAway(TOKEN, false)));
  expect(screen.queryByRole("button", { name: "Yes: Put away" })).toBeNull();
  expect(screen.getByText("Its driver may still be working.")).toBeVisible();
});

test("the issue is closed only when the box is ticked", async () => {
  render(view(putAway(TOKEN)));
  await propose();
  expect(screen.getByRole("checkbox")).not.toBeChecked();
  await userEvent.click(screen.getByRole("checkbox"));
  await userEvent.click(yes());
  await waitFor(() => expect(posts).toHaveLength(2));
  expect(posts[1]?.payload.close_issue).toBe(true);
});
