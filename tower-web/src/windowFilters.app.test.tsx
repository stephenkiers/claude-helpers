// The saved filters through the whole app: the address names one, and every page follows it.
import { fireEvent, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { SNAPSHOT_POLL_MS } from "./queries";
import { TEXT_DEBOUNCE_MS } from "./routes/board/useBoardSearch";
import {
  asking,
  FakeTower,
  flowRow,
  flush,
  needsEntry,
  openApp,
  resetTower,
  savedFilter,
  ticketRow,
} from "./test-tower";
import { PLAIN_DEFAULT } from "./windowView";

beforeEach(() => {
  vi.useFakeTimers();
  vi.stubGlobal("scrollTo", vi.fn());
  document.title = "";
});
afterEach(resetTower);

const ALPHA = savedFilter({
  id: "f-0000000a",
  name: "Alpha",
  repos: ["alpha"],
  board: { ...PLAIN_DEFAULT.board, q: "walls" },
  needs: { q: "kind:decision", byEpic: false },
});
const BETA = savedFilter({ id: "f-0000000b", name: "Beta", repos: ["beta"] });

const GONE = "That filter no longer exists. Showing Default.";
const FAILED = "Saved filters could not be loaded: disk on fire";

/** alpha has Walls (1) and Doors (2), beta has Roof (3); 1 and 3 need a decision, 2 waits at its merge. */
function tower() {
  const row = (repo: string, issue: number, title: string) =>
    flowRow({ repo, issue, title, name: `${issue}-thing-aaaa` });
  const need = (repo: string, issue: number, title: string) =>
    needsEntry({ repo, issue, title, flow: `${issue}-thing-aaaa` });
  const ticket = (issue: number, title: string) =>
    ticketRow({ issue, title, state: "started", needs_you: true });
  const fake = new FakeTower(
    asking(
      [
        need("alpha", 1, "Walls"),
        { ...need("alpha", 2, "Doors"), kind: "merge", cards: [] },
        need("beta", 3, "Roof"),
      ],
      {
        repos: ["alpha", "beta"],
        flows: {
          alpha: [row("alpha", 1, "Walls"), row("alpha", 2, "Doors")],
          beta: [row("beta", 3, "Roof")],
        },
        tickets: {
          alpha: [ticket(1, "Walls"), ticket(2, "Doors")],
          beta: [ticket(3, "Roof")],
        },
      },
    ),
  );
  fake.save(ALPHA, BETA);
  return fake;
}

/** Which of the three tickets the page names. */
const shown = () =>
  ["Walls", "Doors", "Roof"].filter(
    (title) => screen.queryAllByText(title, { exact: false }).length > 0,
  );
const box = () => screen.getByRole("searchbox", { name: "Search" });
const type = (value: string) => fireEvent.change(box(), { target: { value } });
const trigger = () => screen.getByRole("button", { name: /^Filter: / });

async function pick(name: string) {
  fireEvent.click(trigger());
  const row = screen
    .getAllByRole("button", { name: new RegExp(`^${name}`) })
    .find((b) => screen.getByRole("dialog").contains(b));
  if (!row) throw new Error(`no filter ${name}`);
  fireEvent.click(row);
  await flush();
}

async function follow(name: string) {
  fireEvent.click(screen.getByRole("link", { name }));
  await flush();
}

test("picking a filter clears every change, applies its values, and Back restores what was there", async () => {
  const fake = tower();
  const app = await openApp(
    fake,
    "/?repos=beta&nq=Roof&byEpic=true&q=x&minPriority=5&needsMe=true&blocked=true&blocking=true&epic=e",
  );
  expect(shown()).toEqual(["Roof"]);
  const before = app.at();
  await pick("Alpha");
  expect(app.at()).toBe(`/?view=${ALPHA.id}`);
  expect(shown()).toEqual(["Walls"]);
  expect(box()).toHaveValue("kind:decision");
  await follow("Board");
  expect(app.at()).toBe(`/board?view=${ALPHA.id}`);
  expect(box()).toHaveValue("walls");
  expect(shown()).toEqual(["Walls"]);
  app.history.go(-2);
  await flush();
  expect(app.at()).toBe(before);
  expect(shown()).toEqual(["Roof"]);
  const snapshots = fake.gets.filter((g) => g.startsWith("/api/snapshot"));
  expect(new Set(snapshots)).toEqual(new Set(["/api/snapshot"]));
});

test("picking Default takes the filter out of the address, and picking again clears the changes", async () => {
  const app = await openApp(tower(), `/?view=${BETA.id}`);
  await pick("Default");
  expect(app.at()).toBe("/");
  expect(shown()).toEqual(["Walls", "Doors", "Roof"]);
  await app.go("/?repos=alpha&nq=Doors");
  await pick("Default");
  expect(app.at()).toBe("/");
});

test("an address opens its filter, and a change saved elsewhere reaches the window with the next poll", async () => {
  const fake = tower();
  const app = await openApp(fake, `/?view=${BETA.id}`);
  expect(shown()).toEqual(["Roof"]);
  fake.save(ALPHA, {
    ...BETA,
    repos: ["alpha"],
    needs: { q: "Doors", byEpic: false },
  });
  await flush(SNAPSHOT_POLL_MS + 50);
  expect(shown()).toEqual(["Doors"]);
  expect(app.at()).toBe(`/?view=${BETA.id}`);
});

test("a filter that is gone shows Default with a notice and leaves the address alone", async () => {
  const app = await openApp(tower(), "/?view=f-99999999");
  expect(screen.getByText(GONE)).toHaveAttribute("role", "status");
  expect(shown()).toEqual(["Walls", "Doors", "Roof"]);
  expect(app.at()).toBe("/?view=f-99999999");
});

test.each([
  [
    "unreadable",
    "The saved filters file could not be read: bad JSON. Saving is off.",
  ],
  [
    "newer",
    "The saved filters file was written by a newer Tower. Saving is off.",
  ],
] as const)(
  "with an %s file nothing is called gone, and saving is off",
  async (state, text) => {
    const fake = tower();
    fake.views = { state, filters: [PLAIN_DEFAULT], error: "bad JSON" };
    await openApp(fake, `/?view=${ALPHA.id}&repos=alpha`);
    expect(screen.queryByText(GONE)).toBeNull();
    fireEvent.click(trigger());
    const dialog = screen.getByRole("dialog", { name: "Quick filters" });
    expect(within(dialog).getByText(text)).toBeInTheDocument();
    for (const name of ["Update Default", "Save as new filter"])
      expect(screen.getByRole("button", { name })).toBeDisabled();
  },
);

test("before the filters are known nothing is shown or announced", async () => {
  const fake = tower();
  fake.viewsDown = "silent";
  await openApp(fake, "/");
  expect(shown()).toEqual([]);
  expect(screen.getByText("Loading.")).toBeInTheDocument();
  expect(screen.queryByTestId("repo-chip-name-alpha")).toBeNull();
  expect(screen.queryByRole("button", { name: /^Filter: / })).toBeNull();
  expect(document.title).toBe("");
});

test("when the filters cannot be loaded every repo shows, and a second failure disturbs nothing", async () => {
  const fake = tower();
  fake.viewsDown = { error: "disk on fire" };
  await openApp(fake, "/");
  const loads = () =>
    vi.mocked(fetch).mock.calls.filter(([url]) => url === "/api/views").length;
  expect(loads()).toBe(1);
  expect(screen.getByText(FAILED)).toHaveAttribute("role", "alert");
  expect(shown()).toEqual(["Walls", "Doors", "Roof"]);
  await flush(SNAPSHOT_POLL_MS - 100);
  const line = screen.getByText(FAILED);
  const input = box();
  type("Roo");
  await flush(150);
  expect(loads()).toBe(2);
  expect(screen.getByText(FAILED)).toBe(line);
  expect(box()).toBe(input);
  expect(input).toHaveValue("Roo");
  await flush(TEXT_DEBOUNCE_MS);
  expect(shown()).toEqual(["Roof"]);
  fake.viewsDown = null;
  await flush(SNAPSHOT_POLL_MS);
  expect(screen.queryByText(FAILED)).toBeNull();
});

test.each(["/", "/board"])(
  "on %s, text typed just before a switch never comes back",
  async (path) => {
    const app = await openApp(tower(), path);
    type("Doors");
    await flush(TEXT_DEBOUNCE_MS - 100);
    await pick("Beta");
    await flush(TEXT_DEBOUNCE_MS * 2);
    expect(box()).toHaveValue("");
    expect(app.at()).toBe(`${path}?view=${BETA.id}`);
    // The same when the filter picked is the current one, whose values stay as they were.
    type("Doors");
    await pick("Beta");
    await flush(TEXT_DEBOUNCE_MS * 2);
    expect(box()).toHaveValue("");
    expect(app.at()).toBe(`${path}?view=${BETA.id}`);
  },
);

test("changes on both tabs survive a tab switch and the way back to the Board", async () => {
  const app = await openApp(tower(), "/");
  type("Walls");
  await flush(TEXT_DEBOUNCE_MS + 20);
  expect(app.at()).toBe("/?nq=Walls");
  await follow("Board");
  type("Doors");
  await flush(TEXT_DEBOUNCE_MS + 20);
  expect(app.at()).toBe("/board?q=Doors&nq=Walls");
  await follow("#2 Doors");
  expect(app.history.location.pathname).toBe("/ticket/alpha/2");
  await follow("‹ Board");
  expect(box()).toHaveValue("Doors");
  await follow("Needs you");
  expect(box()).toHaveValue("Walls");
});

test("clearing a filter's own search is kept in the address", async () => {
  const app = await openApp(tower(), `/board?view=${ALPHA.id}`);
  type("");
  await flush(TEXT_DEBOUNCE_MS + 20);
  expect(app.at()).toBe(`/board?q=&view=${ALPHA.id}`);
  expect(shown()).toEqual(["Walls", "Doors"]);
  type("walls");
  await flush(TEXT_DEBOUNCE_MS + 20);
  expect(app.at()).toBe(`/board?view=${ALPHA.id}`);
});

test("a Board address saved under another filter does not bring that filter back", async () => {
  const app = await openApp(tower(), `/board?view=${ALPHA.id}&minPriority=10`);
  await app.go(`/ticket/beta/3?view=${BETA.id}`);
  await follow("‹ Board");
  expect(app.at()).toBe(`/board?view=${BETA.id}`);
  expect(shown()).toEqual(["Roof"]);
});

test("the tab title names the filter, and Default names the only repo shown", async () => {
  const fake = tower();
  const app = await openApp(fake, `/?view=${ALPHA.id}`);
  expect(document.title).toBe("(2) Alpha · Tower");
  // Only the name changes.
  fake.save({ ...ALPHA, name: "Mine" }, BETA);
  await flush(SNAPSHOT_POLL_MS + 50);
  expect(document.title).toBe("(2) Mine · Tower");
  await app.go("/?repos=beta");
  expect(document.title).toBe("(1) beta · Tower");
  fake.snapshot = asking([], { repos: ["alpha", "beta"] });
  await flush(SNAPSHOT_POLL_MS + 50);
  await app.go(`/?view=${ALPHA.id}`);
  expect(document.title).toBe("Mine · Tower");
});
