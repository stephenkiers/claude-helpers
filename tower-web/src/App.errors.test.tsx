// Error notices through the whole app (#1564): the copied folder, and when a dismissed error comes back.
import { fireEvent, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import {
  FakeTower,
  flowRow,
  flush,
  needsEntry,
  openApp,
  resetTower,
  snapshotOf,
  ticketRow,
} from "./test-tower";
import type { OrchestratorState, Snapshot } from "./types";
import { PLAIN_DEFAULT } from "./windowView";

const PATHS = {
  tower_home: "/tmp/x/tower",
  helpers: "/tmp/x/helpers",
  repos: { alpha: "/tmp/x/alpha" },
  tickets: { alpha: { "12": "/tmp/x/wt" } },
};
const POLL = 5_100;

let copied: string[];
let snapshotDown: string | null;

beforeEach(() => {
  vi.useFakeTimers();
  copied = [];
  snapshotDown = null;
  Object.defineProperty(navigator, "clipboard", {
    configurable: true,
    value: { writeText: async (text: string) => void copied.push(text) },
  });
});
afterEach(resetTower);

/** Opens the app on a server whose snapshot fails while `snapshotDown` is set. */
async function open(snapshot: Partial<Snapshot>, url = "/board") {
  const tower = new FakeTower(snapshotOf({ paths: PATHS, ...snapshot }));
  const install = tower.install.bind(tower);
  tower.install = () => {
    install();
    const answer = globalThis.fetch;
    vi.stubGlobal("fetch", async (input: unknown, init?: RequestInit) =>
      snapshotDown !== null && String(input).includes("/api/snapshot")
        ? new Response(JSON.stringify({ error: snapshotDown }), { status: 500 })
        : answer(input as string, init),
    );
  };
  await openApp(tower, url);
  return tower;
}

function notice(text: string | RegExp): HTMLElement {
  const alert = screen
    .getAllByRole("alert")
    .find((el) =>
      typeof text === "string"
        ? el.textContent?.includes(text)
        : text.test(el.textContent ?? ""),
    );
  if (!alert?.parentElement) throw new Error(`No error with ${text}`);
  return alert.parentElement;
}

async function press(text: string, button: string) {
  fireEvent.click(within(notice(text)).getByRole("button", { name: button }));
  await flush();
}

const shown = (text: string) =>
  screen.queryAllByRole("alert").some((el) => el.textContent?.includes(text));

function orchestrator(last_error: string | null): Partial<Snapshot> {
  return {
    orchestrators: {
      alpha: {
        alive: false,
        running: false,
        last_tick: null,
        repo_root: "/tmp/x/alpha",
        last_error,
      } as OrchestratorState,
    },
  };
}

test("a snapshot that fails to load gives a command for Tower's own code", async () => {
  await open({});
  snapshotDown = "snapshot broke";
  await flush(POLL);
  await press("snapshot broke", "Copy Claude prompt");
  expect(copied[0]).toMatch(/^cd '\/tmp\/x\/helpers' && claude '/);
});

test.each([
  ["with earlier data", false],
  ["when it never loaded", true],
])(
  "a dismissed load error stays away until a success, %s",
  async (_name, downAtStart) => {
    if (downAtStart) snapshotDown = "snapshot broke";
    await open({});
    snapshotDown = "snapshot broke";
    await flush(POLL);
    await press("snapshot broke", "Dismiss");
    for (let poll = 0; poll < 3; poll++) {
      await flush(POLL);
      expect(shown("snapshot broke")).toBe(false);
    }
    snapshotDown = null;
    await flush(POLL);
    snapshotDown = "snapshot broke";
    await flush(POLL);
    expect(shown("snapshot broke")).toBe(true);
  },
);

test("a dismissed tick error comes back when it changes or recurs", async () => {
  const tower = await open(orchestrator("disk full"), "/orchestrators");
  const say = async (error: string | null) => {
    tower.snapshot = snapshotOf({ paths: PATHS, ...orchestrator(error) });
    await flush(POLL);
  };
  const posts = tower.posts.length;
  await press("disk full", "Dismiss");
  expect(tower.posts.length).toBe(posts);
  await say("disk full");
  expect(shown("disk full")).toBe(false);
  expect(screen.getByTestId("orchestrator-state-alpha")).toHaveTextContent(
    "errored",
  );
  await say("disk gone");
  expect(shown("disk gone")).toBe(true);
  await press("disk gone", "Dismiss");
  await say(null);
  await say("disk gone");
  expect(shown("disk gone")).toBe(true);
});

test("a damaged settings file gives a command that names it", async () => {
  const path = "/tmp/x/tower/view.json";
  await open({
    file_errors: [
      {
        name: "view.json",
        path,
        repo: null,
        message: "Tower can't read its view settings.",
      },
    ],
  });
  await press("view settings", "Copy Claude prompt");
  expect(copied[0]).toMatch(/^cd '\/tmp\/x\/tower' && claude '/);
  expect(copied[0]).toContain(`Involved: file ${path}`);
});

test("a failed priority change gives a command for the ticket's worktree", async () => {
  const tower = await open(
    {
      flows: { alpha: [flowRow({ issue: 12 })] },
      tickets: { alpha: [ticketRow({ issue: 12 })] },
    },
    "/ticket/alpha/12",
  );
  tower.commands.cmd1 = {
    id: "cmd1",
    status: "error",
    detail: "priority refused",
  } as (typeof tower.commands)[string];
  const select = screen.getAllByRole("combobox", {
    name: "Priority for #12",
  })[0];
  if (!select) throw new Error("no priority control");
  fireEvent.change(select, { target: { value: "65" } });
  await flush(3_000);
  await press("priority refused", "Copy Claude prompt");
  expect(copied[0]).toMatch(/^cd '\/tmp\/x\/wt' && claude '/);
});

test("dismissing a tick error leaves the not running notice in place", async () => {
  await open(
    {
      ...orchestrator("disk full"),
      needs: {
        top: [],
        rest: {},
        entries: [needsEntry({ repo: "alpha", issue: 12 })],
      },
    } as Partial<Snapshot>,
    "/",
  );
  await press("disk full", "Dismiss");
  expect(shown("disk full")).toBe(false);
  expect(screen.getByRole("status")).toHaveTextContent(
    "alpha: orchestrator not running",
  );
});

test("an unreadable filters file is said on the page, and one dismissal hides it in the dropdown too", async () => {
  const tower = await open({});
  tower.views = {
    state: "unreadable",
    filters: [PLAIN_DEFAULT],
    error: "bad JSON",
  };
  await flush(POLL);
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(notice("bad JSON")).toHaveTextContent(
    "Saving filters is off until the file can be read.",
  );
  await press("bad JSON", "Dismiss");
  expect(shown("bad JSON")).toBe(false);
  fireEvent.click(screen.getByRole("button", { name: /^Filter: / }));
  expect(shown("bad JSON")).toBe(false);
  expect(screen.getByRole("dialog")).toHaveTextContent(
    "Saving filters is off.",
  );
});

test("a filters file from a newer Tower is said on the page", async () => {
  const tower = await open({});
  tower.views = {
    state: "newer",
    filters: [PLAIN_DEFAULT],
    error: "version 9",
  };
  await flush(POLL);
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(screen.getByRole("status")).toHaveTextContent(
    "The saved filters file was written by a newer Tower. Saving is off.",
  );
});

test("a dismissed first load error leaves a plain line", async () => {
  snapshotDown = "snapshot broke";
  await open({});
  await press("snapshot broke", "Dismiss");
  expect(shown("snapshot broke")).toBe(false);
  expect(
    screen.getByText("Tower's data could not be loaded."),
  ).toBeInTheDocument();
});

test("dismissed saved filters that did not load leave a plain line on the page and in the dropdown", async () => {
  const tower = new FakeTower(snapshotOf({ paths: PATHS }));
  tower.viewsDown = { error: "no answer" };
  await openApp(tower, "/board");
  await press("no answer", "Dismiss");
  expect(
    screen.getByText("Saved filters could not be loaded."),
  ).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: /^Filter: / }));
  expect(screen.getByRole("dialog")).toHaveTextContent(
    "Saving filters is off.",
  );
});
