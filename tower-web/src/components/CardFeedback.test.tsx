// #1395: a stop whose branch moved says so with its commit count, and every card can take a one-line
// "This card isn't helping" note that is posted to the local server only.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { TOKEN_KEY } from "../api";
import { NeedsYou } from "../routes/NeedsYou";
import type { NeedsEntry, Snapshot } from "../types";

function entry(over: Partial<NeedsEntry> = {}): NeedsEntry {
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
    stage: "implement",
    since: "2026-12-01T10:00:00+00:00",
    reason: "check failed",
    cls: "check",
    ...over,
  };
}

function ui(entries: NeedsEntry[]) {
  const s = {
    repos: ["alpha"],
    view: { repos: {} },
    flows: {},
    needs: { top: entries, rest: {}, entries },
    counts: {},
  } as unknown as Snapshot;
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return (
    <QueryClientProvider client={client}>
      <NeedsYou snapshot={s} />
    </QueryClientProvider>
  );
}

const fetchMock = vi.fn();

function feedbackPosts(): Record<string, unknown>[] {
  return fetchMock.mock.calls
    .filter((c) => String(c[0]) === "/api/card-feedback")
    .map((c) => JSON.parse(String((c[1] as RequestInit).body)));
}

beforeEach(() => {
  fetchMock.mockReset();
  fetchMock.mockImplementation(
    async () =>
      new Response(JSON.stringify({ ok: true }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
  );
  vi.stubGlobal("fetch", fetchMock);
  sessionStorage.setItem(TOKEN_KEY, "tok");
});

afterEach(() => {
  vi.unstubAllGlobals();
  sessionStorage.clear();
  localStorage.clear();
});

test("a stop whose branch moved shows the commit count", () => {
  render(ui([entry({ stale: true, commits_since: 3 })]));
  expect(screen.getByTestId("stop-stale").textContent).toContain(
    "The code has changed since this stopped: 3 new commits",
  );
});

test("one commit is singular, and an unknown count still says the code changed", () => {
  const { unmount } = render(ui([entry({ stale: true, commits_since: 1 })]));
  expect(screen.getByTestId("stop-stale").textContent).toContain(
    ": 1 new commit.",
  );
  unmount();
  render(ui([entry({ stale: true, commits_since: null })]));
  expect(screen.getByTestId("stop-stale").textContent).toContain(
    "The code has changed since this stopped: new commits",
  );
});

test("a stop that is not out of date has no marker", () => {
  render(ui([entry({ stale: false, commits_since: 0 })]));
  expect(screen.queryByTestId("stop-stale")).toBeNull();
});

test("This card isn't helping posts one line with the card snapshot", async () => {
  render(ui([entry({ issue: 7, cls: "limit" })]));
  await userEvent.click(
    screen.getByRole("button", { name: "This card isn't helping" }),
  );
  const save = screen.getByRole("button", { name: "Save note" });
  expect(save).toBeDisabled();
  await userEvent.type(
    screen.getByLabelText("What would have helped?"),
    "Say what to do next",
  );
  await userEvent.click(save);
  await waitFor(() => expect(feedbackPosts()).toHaveLength(1));
  const body = feedbackPosts()[0];
  expect(body).toMatchObject({
    repo: "alpha",
    issue: 7,
    kind: "stop",
    text: "Say what to do next",
  });
  expect((body?.entry as NeedsEntry | undefined)?.cls).toBe("limit");
  expect(await screen.findByTestId("card-feedback-saved")).toBeInTheDocument();
  const call = fetchMock.mock.calls.find(
    (c) => String(c[0]) === "/api/card-feedback",
  );
  expect(
    new Headers((call?.[1] as RequestInit | undefined)?.headers).get(
      "X-Tower-Token",
    ),
  ).toBe("tok");
});

test("a note on a human-steps card is filed under human_steps, not stop", async () => {
  render(
    ui([
      entry({
        kind: "your_steps",
        status: "human_steps",
        issue: 21,
        cls: null,
        reason: null,
      }),
    ]),
  );
  await userEvent.click(
    screen.getByRole("button", { name: "This card isn't helping" }),
  );
  await userEvent.type(
    screen.getByLabelText("What would have helped?"),
    "Steps were unclear",
  );
  await userEvent.click(screen.getByRole("button", { name: "Save note" }));
  await waitFor(() => expect(feedbackPosts()).toHaveLength(1));
  expect(feedbackPosts()[0]).toMatchObject({
    repo: "alpha",
    issue: 21,
    kind: "human_steps",
  });
});

test("a question card offers feedback too, and Cancel posts nothing", async () => {
  render(ui([entry({ kind: "decision", cls: null, reason: null, issue: 9 })]));
  await userEvent.click(
    screen.getByRole("button", { name: "This card isn't helping" }),
  );
  await userEvent.click(screen.getByRole("button", { name: "Cancel" }));
  expect(feedbackPosts()).toHaveLength(0);
  expect(
    screen.getByRole("button", { name: "This card isn't helping" }),
  ).toBeInTheDocument();
});

test("a failed save shows the server's error", async () => {
  fetchMock.mockImplementation(
    async () =>
      new Response(JSON.stringify({ error: "text is empty" }), {
        status: 400,
        headers: { "Content-Type": "application/json" },
      }),
  );
  render(ui([entry()]));
  await userEvent.click(
    screen.getByRole("button", { name: "This card isn't helping" }),
  );
  await userEvent.type(screen.getByLabelText("What would have helped?"), "x");
  await userEvent.click(screen.getByRole("button", { name: "Save note" }));
  expect((await screen.findByRole("alert")).textContent).toContain(
    "text is empty",
  );
});
