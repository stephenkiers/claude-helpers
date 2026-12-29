// #1290: flow3 files nothing without a yes. The merge gate and the stop card list what it wants to file, nothing is
// preselected, and Confirm merge and Confirm put away stay off until every issue has a choice.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import type { Followup, NeedsEntry, NoteProposal } from "../types";
import { dependentsText } from "./FollowupChoices";
import { SetAsideList } from "./SetAsideList";
import { TicketRow } from "./TicketRow";

const ALL: Followup["choices"] = [
  { id: "now", text: "file it and queue it to start now" },
  { id: "blocked", text: "file it; it waits until #12's work is merged" },
  { id: "later", text: "file it and start nothing" },
  { id: "leave", text: "do not file it" },
];

function item(id: string, over: Partial<Followup> = {}): Followup {
  return {
    id,
    title: `Finding ${id}`,
    why: `Because ${id}`,
    severity: "high",
    status: "pending",
    recommended: "later",
    choices: ALL,
    choice: null,
    issue: null,
    look_alikes: [],
    lines: 0,
    error: null,
    draft: null,
    ...over,
  };
}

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
    flow: "12-ticket-aaaa",
    stage: "ship",
    since: "2026-12-01T10:00:00+00:00",
    reason: null,
    head: "abc1234def",
    followups: [],
    waited_on_by: [],
    ...over,
  };
}

const stop = (over: Partial<NeedsEntry> = {}) =>
  entry({
    kind: "problem",
    status: "stopped",
    stage: "fix",
    reason: "check failed",
    cls: "check",
    put_away: { can: true, why: "", command: "flow3 abandon 12" },
    ...over,
  });

let client: QueryClient;
let posts: { kind: string; payload: Record<string, unknown> }[];
let record: Record<string, unknown> | null;
let proposal: NoteProposal | undefined;

const row = (e: NeedsEntry) => (
  <QueryClientProvider client={client}>
    <TicketRow entry={e} worktree={null} expanded onToggle={() => {}} />
  </QueryClientProvider>
);
const button = (name: string) => screen.getByRole("button", { name });
const click = (name: string) => userEvent.click(button(name));
const choose = (id: string, name: RegExp) =>
  userEvent.click(
    within(screen.getByTestId(`followup-${id}`)).getByRole("radio", { name }),
  );
const checked = () =>
  screen.getAllByRole("radio").filter((r) => (r as HTMLInputElement).checked)
    .length;

beforeEach(() => {
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  posts = [];
  record = null;
  proposal = undefined;
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      const json = (body: unknown, status = 200) =>
        new Response(JSON.stringify(body), { status });
      if (init?.method === "POST" && url === "/api/command") {
        posts.push(JSON.parse(String(init.body)));
        return json({ id: "cmd-1" });
      }
      if (url.startsWith("/api/command?") && record) return json(record);
      if (url.startsWith("/api/receipt") && proposal)
        return json({
          command: "cmd-1",
          issue: 12,
          ok: true,
          cards: [],
          proposal,
        });
      return json({ error: "not found" }, 404);
    }),
  );
});

afterEach(() => {
  vi.unstubAllGlobals();
});

test("Confirm merge is off until every issue has a choice, and nothing is preselected", async () => {
  render(row(entry({ followups: [item("f1"), item("f2")] })));
  expect(checked()).toBe(0);
  expect(screen.getByRole("group", { name: /Finding f1/ })).toBeVisible();
  await click("Merge");
  expect(button("Confirm merge")).toBeDisabled();
  expect(
    screen.getByText("Choose what happens to 2 more issues"),
  ).toBeVisible();

  await choose("f2", /do not file it/);
  expect(screen.getByText("Choose what happens to 1 more issue")).toBeVisible();
  // The recommended choice fills only what is left.
  await click("Use the recommended choice for all");
  await click("Confirm merge");
  await waitFor(() => expect(posts).toHaveLength(1));
  expect(posts[0]?.kind).toBe("merge");
  expect(posts[0]?.payload.followups).toStrictEqual({
    f1: "later",
    f2: "leave",
  });
});

test("only the choices an issue allows are offered, with its look-alikes", () => {
  const own = item("f1", {
    choices: ALL.slice(1),
    recommended: "blocked",
    look_alikes: [{ issue: 40, title: "Close title" }],
  });
  render(row(entry({ followups: [own] })));
  expect(screen.getAllByRole("radio")).toHaveLength(3);
  expect(
    screen.getByRole("radio", { name: /waits until.*\(recommended\)/ }),
  ).toBeInTheDocument();
  expect(screen.getByText(/#40 Close title/)).toBeVisible();
});

test("a refused merge keeps the choices and shows the failed item's error", async () => {
  record = { id: "cmd-1", status: "error", detail: "f1 failed" };
  const { rerender } = render(row(entry({ followups: [item("f1")] })));
  await choose("f1", /start now/);
  await click("Merge");
  await click("Confirm merge");
  expect(await screen.findByText(/f1 failed/)).toBeVisible();
  const failed = item("f1", {
    status: "failed",
    choice: "now",
    error: "offline",
  });
  rerender(row(entry({ followups: [failed] })));
  expect(screen.getByText(/Filing failed: offline/)).toBeVisible();
  expect(screen.getByRole("radio", { name: /start now/ })).toBeChecked();
  expect(screen.getByRole("radio", { name: /do not file it/ })).toBeEnabled();
});

test("another flow of the ticket starts with no choices", async () => {
  const { rerender } = render(row(entry({ followups: [item("f1")] })));
  await choose("f1", /start now/);
  rerender(row(entry({ flow: "12-ticket-bbbb", followups: [item("f1")] })));
  expect(checked()).toBe(0);
});

test("a filing that was cut short needs no new choice", async () => {
  const cut = item("f1", { status: "filing", choice: "blocked" });
  render(row(entry({ followups: [cut] })));
  expect(screen.queryAllByRole("radio")).toHaveLength(0);
  await click("Merge");
  await click("Confirm merge");
  await waitFor(() => expect(posts).toHaveLength(1));
  expect(posts[0]?.payload.followups).toStrictEqual({ f1: "blocked" });
});

test("Stop at the merge gate names the waiting tickets before the confirming click", async () => {
  render(row(entry({ waited_on_by: [13, 14] })));
  await click("Stop");
  expect(posts).toHaveLength(0);
  expect(screen.getByText(/#13 and #14 wait on #12/)).toBeVisible();
  await click("Confirm stop");
  await waitFor(() => expect(posts).toHaveLength(1));
  expect(posts[0]?.payload.action).toBe("stop");
});

test("a stop card saves the choices with signoff", async () => {
  render(row(stop({ followups: [item("f1")] })));
  expect(button("Save these choices")).toBeDisabled();
  await choose("f1", /start nothing/);
  await click("Save these choices");
  await waitFor(() => expect(posts).toHaveLength(1));
  expect(posts[0]).toMatchObject({
    kind: "signoff",
    payload: { issue: 12, followups: { f1: "later" } },
  });
});

test("Put away shows the waiting tickets, and stays off until the choices are saved", async () => {
  const { rerender } = render(
    row(stop({ followups: [item("f1")], waited_on_by: [13] })),
  );
  expect(screen.queryByText(/#13 waits on #12/)).toBeNull();
  await click("Put away");
  expect(screen.getByText(/#13 waits on #12/)).toBeVisible();
  expect(button("Confirm put away")).toBeDisabled();
  expect(posts).toHaveLength(0);
  // Saved: the list is empty on the next snapshot.
  rerender(row(stop({ waited_on_by: [13] })));
  await click("Confirm put away");
  await waitFor(() => expect(posts).toHaveLength(1));
  expect(posts[0]?.kind).toBe("abandon");
});

test("a put away read from typed words follows the same rules", async () => {
  record = { id: "cmd-1", status: "ok", receipt_id: "cmd-1" };
  proposal = {
    action: {
      kind: "abandon",
      label: "Put away",
      effect: "Closes it.",
      recommended: false,
    },
    heard: "drop it",
    saved: false,
    why: "",
  };
  render(row(stop({ followups: [item("f1")], waited_on_by: null })));
  await userEvent.type(screen.getByLabelText(/Or say what to do/), "drop it");
  await click("Suggest an action");
  expect(
    await screen.findByRole("button", { name: "Yes: Put away" }),
  ).toBeDisabled();
  expect(screen.getByText(/Could not check which tickets/)).toBeVisible();
});

test("a split ticket's card offers the choices and no Resume", () => {
  render(row(stop({ cls: "split", actions: [], followups: [item("f1")] })));
  expect(button("Save these choices")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Resume" })).toBeNull();
});

test("the dependents words match flow3's own", () => {
  expect(dependentsText(5, [12])).toBe(
    "#12 waits on #5. It stays blocked until #5's work is merged (closing it unmerged does not release them unless `deps.strict_closed: false`).",
  );
  expect(dependentsText(5, [])).toBe("");
  expect(dependentsText(5, undefined)).toBe("");
});

test("a stop card shows one list, also after Put away is opened", async () => {
  render(row(stop({ followups: [item("f1")] })));
  await click("Put away");
  expect(screen.getAllByTestId("followup-f1")).toHaveLength(1);
  expect(
    screen.getAllByRole("button", { name: "Save these choices" }),
  ).toHaveLength(1);
});

test("a flow that cannot be put away still lists the issues waiting for a choice", () => {
  const finished = entry({
    followups: [item("f1")],
    put_away: { can: false, why: "At the merge gate.", command: "flow3 x" },
  });
  const snapshot = { view: { repos: {} } } as unknown as Parameters<
    typeof SetAsideList
  >[0]["snapshot"];
  render(
    <QueryClientProvider client={client}>
      <SetAsideList
        snapshot={snapshot}
        entries={[finished]}
        title="Finished"
        testId="finished"
        putAway
      />
    </QueryClientProvider>,
  );
  expect(
    screen.getByText(/1 issue still needs your choice/),
  ).toBeInTheDocument();
  expect(screen.getByTestId("followup-f1")).toBeInTheDocument();
});

test("a confirmed stop is a separate button, dropped when the branch moves", async () => {
  const { rerender } = render(row(entry({ waited_on_by: [13] })));
  const first = button("Stop");
  await userEvent.click(first);
  expect(button("Confirm stop")).not.toBe(first);
  rerender(row(entry({ waited_on_by: [13], head: "fff9999aaa" })));
  expect(screen.queryByRole("button", { name: "Confirm stop" })).toBeNull();
  expect(button("Stop")).toBeInTheDocument();
  expect(posts).toHaveLength(0);
});

test("the save's state stays after the list empties", async () => {
  const { rerender } = render(row(stop({ followups: [item("f1")] })));
  await choose("f1", /start nothing/);
  await click("Save these choices");
  await waitFor(() => expect(posts).toHaveLength(1));
  rerender(row(stop()));
  expect(await screen.findByText(/Sent, waiting/)).toBeInTheDocument();
});

test("the merge gate says when the choices are applied", () => {
  const { rerender } = render(row(entry({ followups: [item("f1")] })));
  expect(screen.getByText(/applied only when you merge/)).toBeInTheDocument();
  rerender(row(entry()));
  expect(screen.queryByText(/applied only when you merge/)).toBeNull();
});

test("a title match or a duplicate is named before a yes, and an exact match is not", () => {
  render(
    row(
      entry({
        followups: [
          item("f1", { issue: 40, matched: "likely" }),
          item("f2", { issue: 41, matched: true, duplicates: "r0-1" }),
          item("f3", { issue: 42, matched: true }),
        ],
      }),
    ),
  );
  expect(
    within(screen.getByTestId("followup-f1")).getByText(
      /^Likely already tracked as #40 \(title match\)\. Check that it is the same problem before choosing now or blocked\./,
    ),
  ).toBeVisible();
  expect(
    within(screen.getByTestId("followup-f2")).getByText(
      /^Already tracked as #41 \(it duplicates r0-1\)\. Check that it is the same problem/,
    ),
  ).toBeVisible();
  expect(
    within(screen.getByTestId("followup-f3")).getByText(
      "Already tracked as #42. A yes uses that issue, not a new one.",
    ),
  ).toBeVisible();
});
