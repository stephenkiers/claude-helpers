// A ticket flow3 should not run: how its Needs You row and Board card show it.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { Board } from "../routes/Board";
import type { NeedsEntry } from "../types";
import { TicketRow } from "./TicketRow";

const investigation = {
  state: "judged",
  verdict: "not_fit",
  ticket_kind: "investigation",
  looks_like: "an investigation",
  reason: "It asks why the nightly run is slow, with nothing to build.",
  suggestion: "/expert-spike",
  copy_prompt: "/expert-spike alpha#12",
  text_sha: "a".repeat(64),
};

const declined = {
  ...investigation,
  state: "declined",
  verdict: "unsure",
  ticket_kind: "unsure",
  looks_like: null,
  suggestion: null,
};

function entry(suitability: typeof investigation | typeof declined) {
  return {
    repo: "alpha",
    issue: 12,
    kind: "problem",
    status: "stopped",
    cls: "not_fit",
    priority: 30,
    cards: [],
    waiting_secs: 60,
    title: "Ticket twelve",
    flow: "12-ticket-aaaa",
    stage: "worktree",
    since: "2026-12-01T10:00:00+00:00",
    reason: suitability.reason,
    suitability,
  } as NeedsEntry;
}

let snapshot: unknown;

beforeEach(() => {
  snapshot = {};
  sessionStorage.clear();
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: unknown) => {
      const body = String(url) === "/api/snapshot" ? snapshot : {};
      return new Response(JSON.stringify(body), { status: 200 });
    }),
  );
});

afterEach(() => {
  vi.unstubAllGlobals();
  localStorage.clear();
});

function renderWithClient(ui: ReactNode) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  render(<QueryClientProvider client={client}>{ui}</QueryClientProvider>);
}

function renderRow(e: NeedsEntry, expanded: boolean) {
  renderWithClient(
    <TicketRow
      entry={e}
      worktree={null}
      expanded={expanded}
      onToggle={() => {}}
    />,
  );
  return screen.getByTestId("ticket-alpha-12");
}

/** The row's text without its folded-away parts. */
function shownText(row: HTMLElement): string {
  const copy = row.cloneNode(true) as HTMLElement;
  for (const el of copy.querySelectorAll("[hidden]")) el.remove();
  return copy.textContent ?? "";
}

function expectNotFitButtons() {
  for (const name of [/copy prompt/i, /run anyway/i, /remove from queue/i]) {
    expect(screen.getByRole("button", { name })).toBeInTheDocument();
  }
  expect(
    screen.queryByRole("button", { name: /resume/i }),
  ).not.toBeInTheDocument();
}

test("a collapsed investigation row is tagged and says what it looks like", () => {
  const text = shownText(renderRow(entry(investigation), false));
  expect(text).toContain("not for flow3");
  expect(text).toContain("Looks like an investigation");
});

test("an expanded investigation row explains itself and offers a way on", async () => {
  const writeText = vi.fn(async () => {});
  Object.defineProperty(navigator, "clipboard", {
    value: { writeText },
    configurable: true,
  });
  const row = renderRow(entry(investigation), true);
  for (const words of [
    "Not something to run in flow3",
    "Looks like: an investigation",
    "Why:",
    investigation.reason,
    "Try instead:",
    "/expert-spike",
    "Edit the ticket, then run it again to re-check.",
  ]) {
    expect(row).toHaveTextContent(words);
  }
  expectNotFitButtons();
  fireEvent.click(screen.getByRole("button", { name: /copy prompt/i }));
  await waitFor(() =>
    expect(writeText).toHaveBeenCalledWith("/expert-spike alpha#12"),
  );
});

test("a declined row says the human chose not to build it", () => {
  const row = renderRow(entry(declined), true);
  expect(row).toHaveTextContent("You chose not to build this");
  expect(row).not.toHaveTextContent(/Looks like/);
  expectNotFitButtons();
});

test("the Board card carries the tag and does not read as stopped", async () => {
  snapshot = {
    repos: ["alpha"],
    view: { repos: {} },
    flows: {
      alpha: [
        {
          name: "12-ticket-aaaa",
          repo: "alpha",
          issue: 12,
          title: "Ticket twelve",
          stage: "worktree",
          status: "stopped",
          priority: 30,
          stop_cls: "not_fit",
          suitability: investigation,
        },
      ],
    },
    needs: { top: [], rest: {} },
    counts: {},
  };
  renderWithClient(<Board />);
  const card = await screen.findByTestId("card-alpha-12");
  expect(card).toHaveTextContent("not for flow3");
  expect(card).not.toHaveTextContent(/stopped/i);
});
