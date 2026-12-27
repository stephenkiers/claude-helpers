// #1398: every stop card offers ways forward: Recheck (fast check, no model call), Resume with a note (say,
// then resume), Copy a Claude prompt (stop facts, worktree, logs) and Put away.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { TOKEN_KEY } from "../api";
import { NeedsYou } from "../routes/NeedsYou";
import type { NeedsEntry, Snapshot } from "../types";
import { claudePrompt } from "./WaysForward";

function entry(over: Partial<NeedsEntry> = {}): NeedsEntry {
  return {
    repo: "alpha",
    issue: 12,
    kind: "stop",
    priority: 30,
    cards: [],
    waiting_secs: 60,
    title: "Ticket twelve",
    flow: "12-ticket-aaaa",
    stage: "implement",
    since: "2026-12-01T10:00:00+00:00",
    reason: "check failed",
    cls: "check",
    worktree: "/work/alpha/12-ticket",
    flow_dir: "/flows/alpha/12-ticket-aaaa",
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

function commandPosts(): Record<string, unknown>[] {
  return fetchMock.mock.calls
    .filter(
      (c) =>
        String(c[0]) === "/api/command" &&
        (c[1] as RequestInit | undefined)?.method === "POST",
    )
    .map((c) => JSON.parse(String((c[1] as RequestInit).body)));
}

beforeEach(() => {
  fetchMock.mockReset();
  fetchMock.mockImplementation(async (url: string, init?: RequestInit) => {
    if (String(url) === "/api/command" && init?.method === "POST") {
      return new Response(JSON.stringify({ id: "cmd1" }), { status: 200 });
    }
    return new Response(JSON.stringify({}), { status: 200 });
  });
  vi.stubGlobal("fetch", fetchMock);
  sessionStorage.setItem(TOKEN_KEY, "tok");
});

afterEach(() => {
  vi.unstubAllGlobals();
  sessionStorage.clear();
  localStorage.clear();
});

test("a stop card offers recheck, resume with a note, a Claude prompt and put away", () => {
  render(ui([entry({ put_away: { can: true, why: "", command: "" } })]));
  const ways = screen.getByTestId("ways-forward");
  expect(ways).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Recheck" })).toBeInTheDocument();
  expect(
    screen.getByRole("button", { name: "Resume with a note" }),
  ).toBeInTheDocument();
  expect(
    screen.getByRole("button", { name: "Copy a Claude prompt for this stop" }),
  ).toBeInTheDocument();
});

test("Recheck sends a recheck command for the ticket", async () => {
  render(ui([entry({ issue: 7 })]));
  await userEvent.click(screen.getByRole("button", { name: "Recheck" }));
  await waitFor(() => expect(commandPosts()).toHaveLength(1));
  expect(commandPosts()[0]).toMatchObject({
    repo: "alpha",
    kind: "recheck",
    payload: { issue: 7 },
  });
});

test("the last recheck shows its summary and first errors", () => {
  render(
    ui([
      entry({
        recheck: {
          at: "2026-12-01T11:00:00+00:00",
          ok: false,
          summary: "still failing",
          first_errors: ["FAIL test_widget", "error: name not found"],
          tree: "abc",
          output: "/flows/alpha/12-ticket-aaaa/checks/recheck.txt",
          command: "just check-fast",
        },
      }),
    ]),
  );
  const box = screen.getByTestId("recheck-result");
  expect(box.textContent).toContain("still failing");
  expect(box.textContent).toContain("FAIL test_widget");
});

test("a passing recheck says it is ready to resume", () => {
  render(
    ui([
      entry({
        recheck: {
          at: "2026-12-01T11:00:00+00:00",
          ok: true,
          summary: "passes now, ready to resume",
          first_errors: [],
          tree: "abc",
          output: "",
          command: "just check-fast",
        },
      }),
    ]),
  );
  expect(screen.getByTestId("recheck-result").textContent).toContain(
    "passes now, ready to resume",
  );
});

test("Resume with a note sends the trimmed note, and an empty note cannot be sent", async () => {
  render(ui([entry({ issue: 5 })]));
  await userEvent.click(
    screen.getByRole("button", { name: "Resume with a note" }),
  );
  const send = screen.getByRole("button", { name: "Save note and resume" });
  expect(send).toBeDisabled();
  await userEvent.type(
    screen.getByLabelText("A direction for every later step"),
    "  use the old parser  ",
  );
  await userEvent.click(send);
  await waitFor(() => expect(commandPosts()).toHaveLength(1));
  expect(commandPosts()[0]).toMatchObject({
    kind: "resume_note",
    payload: { issue: 5, text: "use the old parser" },
  });
});

test("a dead driver or a held stop offers no recheck or note, but still a Claude prompt", () => {
  const { unmount } = render(ui([entry({ cls: "driver-died" })]));
  expect(screen.queryByRole("button", { name: "Recheck" })).toBeNull();
  expect(
    screen.queryByRole("button", { name: "Resume with a note" }),
  ).toBeNull();
  expect(
    screen.getByRole("button", { name: "Copy a Claude prompt for this stop" }),
  ).toBeInTheDocument();
  unmount();
  render(ui([entry({ cls: "held" })]));
  expect(screen.queryByRole("button", { name: "Recheck" })).toBeNull();
});

test("the Claude prompt carries the stop facts, worktree, logs and failing errors, and forbids resuming", () => {
  const text = claudePrompt(
    entry({
      copy: {
        headline: "The check failed",
        what_happened: "Two tests failed after implement.",
        recommended: "",
        choices: [],
      },
      evidence: { failed: ["test_widget"] },
      recheck: {
        at: "2026-12-01T11:00:00+00:00",
        ok: false,
        summary: "still failing",
        first_errors: ["FAIL test_widget"],
        tree: "abc",
        output: "/flows/alpha/12-ticket-aaaa/checks/recheck.txt",
        command: "just check-fast",
      },
    }),
  );
  expect(text).toContain("alpha #12 (Ticket twelve)");
  expect(text).toContain("Stage: implement. Stop class: check.");
  expect(text).toContain("In short: The check failed");
  expect(text).toContain("Worktree: /work/alpha/12-ticket");
  expect(text).toContain("/flows/alpha/12-ticket-aaaa");
  expect(text).toContain("test_widget");
  expect(text).toContain("FAIL test_widget");
  expect(text).toContain("Do not resume the flow, merge or push");
});
