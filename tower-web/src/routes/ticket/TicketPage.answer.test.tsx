// Answering from the ticket page is the same as answering from Needs you.
import { cleanup, fireEvent, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import {
  asking,
  FakeTower,
  flush,
  needsEntry,
  openApp,
  resetTower,
  ticketRow,
} from "../../test-tower";
import type { CommandRecord, NeedsEntry } from "../../types";

beforeEach(() => {
  vi.useFakeTimers();
});
afterEach(resetTower);

const PAGE = "/ticket/alpha/12?tab=needs";
const tickets = { alpha: [ticketRow({ issue: 12, ticket_state: "running" })] };
const waitingFor = (entry: NeedsEntry) =>
  new FakeTower(asking([entry], { tickets }));
const reply = () => screen.getByRole("textbox", { name: /reply/i });

async function press(name: string) {
  fireEvent.click(screen.getByRole("button", { name }));
  await flush();
}

test("a reply sends the same command from the ticket page as from Needs you", async () => {
  const sent = [];
  for (const url of ["/", PAGE]) {
    const tower = waitingFor(needsEntry());
    await openApp(tower, url);
    fireEvent.click(
      within(screen.getByRole("group", { name: /Beta q1/ })).getByRole(
        "button",
        { name: /^Select this option: / },
      ),
    );
    fireEvent.change(reply(), { target: { value: "keep it small" } });
    await press("Send reply");
    sent.push(tower.sent);
    cleanup();
    localStorage.clear();
  }
  expect(sent[1]).toEqual([
    {
      repo: "alpha",
      kind: "reply",
      payload: { issue: 12, text: "q1: b\n\nkeep it small" },
    },
  ]);
  expect(sent[1]).toEqual(sent[0]);
});

test("a draft is shared both ways with Needs you", async () => {
  const app = await openApp(waitingFor(needsEntry()), "/");
  fireEvent.change(reply(), { target: { value: "from the list" } });
  await app.go(PAGE);
  expect(reply()).toHaveValue("from the list");
  fireEvent.change(reply(), { target: { value: "from the ticket" } });
  await app.go("/");
  expect(reply()).toHaveValue("from the ticket");
});

test("the receipt shows once the reply is read", async () => {
  const tower = waitingFor(needsEntry());
  await openApp(tower, PAGE);
  fireEvent.change(reply(), { target: { value: "take a" } });
  await press("Send reply");
  tower.receipts.cmd1 = {
    command: "cmd1",
    issue: 12,
    cards: [
      {
        card: "q1",
        question: "Question q1?",
        before: "open",
        after: "answered",
        answer: "Alpha q1 chosen",
      },
    ],
  };
  tower.commands.cmd1 = {
    id: "cmd1",
    kind: "reply",
    status: "ok",
    detail: null,
    submitted_at: "2026-12-01T10:00:00+00:00",
    finished_at: "2026-12-01T10:00:01+00:00",
    receipt_id: "cmd1",
    issue: 12,
  };
  tower.snapshot = asking([], { tickets });
  await flush(6000);
  expect(screen.getByText(/Alpha q1 chosen/)).toBeVisible();
});

const inFlight: [string, NeedsEntry, string[], Partial<CommandRecord>][] = [
  [
    "Merge",
    needsEntry({
      kind: "merge",
      status: "merge_gate",
      cards: [],
      stage: "merge",
    }),
    ["Merge", "Confirm merge"],
    { kind: "merge", action: "merge" },
  ],
  [
    "Resume",
    needsEntry({
      kind: "problem",
      status: "stopped",
      cards: [],
      reason: "check failed twice",
    }),
    ["Resume"],
    { kind: "resume" },
  ],
];

test.each(inFlight)(
  "a %s on its way is not offered again, even after a reload",
  async (name, entry, presses, record) => {
    const tower = waitingFor(entry);
    await openApp(tower, PAGE);
    for (const p of presses) await press(p);
    expect(tower.sent).toHaveLength(1);
    expect(
      screen.getByRole("region", { name: "In progress" }),
    ).toBeInTheDocument();
    expect(screen.queryByRole("button", { name })).toBeNull();

    cleanup();
    tower.snapshot = {
      ...tower.snapshot,
      commands: {
        alpha: [
          {
            id: "cmd1",
            status: "pending",
            detail: null,
            submitted_at: new Date().toISOString(),
            finished_at: null,
            receipt_id: null,
            issue: 12,
            ...record,
          } as CommandRecord,
        ],
      },
    };
    await openApp(tower, PAGE);
    expect(
      screen.getByRole("region", { name: "In progress" }),
    ).toBeInTheDocument();
    expect(screen.queryByRole("button", { name })).toBeNull();
  },
);

test("a blocked ticket says what it waits on, above its cards", async () => {
  const tower = new FakeTower(
    asking([needsEntry()], {
      tickets: {
        alpha: [
          ticketRow({
            issue: 12,
            ticket_state: "running",
            blocked: true,
            requires: [
              { issue: 13, title: "Walls", met: false, why: "open" },
              { issue: 14, title: "Doors", met: true, why: "closed" },
            ],
          }),
        ],
      },
    }),
  );
  await openApp(tower, PAGE);
  const line = screen.getByTestId("ticket-blocked");
  expect(line).toHaveTextContent("Blocked: waits on #13 Walls");
  expect(line).not.toHaveTextContent("#14");
  expect(
    line.compareDocumentPosition(screen.getByText("Question q1?")) &
      Node.DOCUMENT_POSITION_FOLLOWING,
  ).toBeTruthy();
});
