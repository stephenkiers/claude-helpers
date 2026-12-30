// Which repos a window shows, through the whole app: the address decides, the controls change the address, and
// nothing is sent to the server.
import { fireEvent, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import {
  asking,
  FakeTower,
  flowRow,
  flush,
  needsEntry,
  openApp,
  resetTower,
  snapshotOf,
  ticketRow,
} from "./test-tower";
import type { NeedsEntry, Snapshot } from "./types";

beforeEach(() => {
  vi.useFakeTimers();
  document.title = "";
});
afterEach(resetTower);

const entry = (repo: string, issue: number) =>
  needsEntry({
    repo,
    issue,
    title: `Ticket ${issue}`,
    flow: `${issue}-thing-aaaa`,
  });

/** Two repos, each with a ticket row, and the given needs-you list. */
function tower(entries: NeedsEntry[] = [], over: Partial<Snapshot> = {}) {
  return new FakeTower(
    asking(entries, {
      repos: ["alpha", "beta"],
      tickets: {
        alpha: [ticketRow({ issue: 1 })],
        beta: [ticketRow({ issue: 2 })],
      },
      ...over,
    }),
  );
}

const both = () => [entry("alpha", 1), entry("beta", 2)];
const rows = () => [
  ...(screen.queryAllByText("Ticket 1").length > 0 ? ["alpha"] : []),
  ...(screen.queryAllByText("Ticket 2").length > 0 ? ["beta"] : []),
];

function chip(repo: string): HTMLElement {
  const menu = screen.getByTestId(`repo-chip-name-${repo}`).closest("details");
  if (!menu) throw new Error(`no chip for ${repo}`);
  return menu;
}

async function choose(repo: string, name: string) {
  const menu = chip(repo);
  const summary = menu.querySelector("summary");
  if (!summary) throw new Error("no summary");
  if (!menu.hasAttribute("open")) fireEvent.click(summary);
  fireEvent.click(within(menu).getByRole("button", { name }));
  await flush();
}

async function click(role: "button" | "link", name: string | RegExp) {
  fireEvent.click(screen.getByRole(role, { name }));
  await flush();
}

/** Clicks a button of the page itself; the chips in the top bar have buttons of the same name. */
async function onPage(name: string) {
  const bar = screen.getByTestId("top-bar");
  const [button, ...more] = screen
    .getAllByRole("button", { name })
    .filter((b) => !bar.contains(b));
  if (!button || more.length > 0) throw new Error(`not one ${name}`);
  fireEvent.click(button);
  await flush();
}

test("without repos in the address every repo is shown, whatever the server has stored", async () => {
  await openApp(
    tower(both(), { view: { repos: { beta: { shown: false } } } }),
    "/",
  );
  expect(rows()).toEqual(["alpha", "beta"]);
  expect(screen.queryByRole("button", { name: "Show all" })).toBeNull();
});

test("the address keeps its repos across tabs, tickets and the way back to the Board", async () => {
  // A Board address saved while the window showed something else.
  sessionStorage.setItem("tower:board-href", "/board?repos=beta");
  const app = await openApp(tower(both()), "/?repos=alpha");
  expect(rows()).toEqual(["alpha"]);

  await click("link", "Board");
  expect(app.at()).toBe("/board?repos=alpha");
  expect(rows()).toEqual(["alpha"]);
  expect(screen.getByRole("link", { name: /^Queue: / })).toHaveAttribute(
    "href",
    "/monitor/lineup?repos=alpha",
  );

  sessionStorage.setItem("tower:board-href", "/board?repos=beta");
  await app.go("/ticket/alpha/1?repos=alpha");
  const back = screen.getByRole("link", { name: "‹ Board" });
  expect(back).toHaveAttribute("href", "/board?repos=alpha");
  fireEvent.click(back);
  await flush();
  expect(app.at()).toBe("/board?repos=alpha");
});

test("a ticket link carries the window's repos and so does the page it opens", async () => {
  const app = await openApp(tower(both()), "/board?repos=alpha");
  const link = screen
    .getAllByRole("link")
    .find((a) => a.getAttribute("href")?.startsWith("/ticket/alpha/1"));
  if (!link) throw new Error("no ticket link");
  expect(link.getAttribute("href")).toContain("repos=alpha");
  fireEvent.click(link);
  await flush();
  expect(app.history.location.pathname).toBe("/ticket/alpha/1");
  expect(app.at()).toContain("repos=alpha");
});

test("a flow page's redirect to its ticket keeps the window's repos", async () => {
  const app = await openApp(
    tower([], { flows: { alpha: [flowRow({ issue: 1 })] } }),
    "/flow/alpha/1-thing-aaaa?repos=alpha",
  );
  expect(app.history.location.pathname).toBe("/ticket/alpha/1");
  expect(app.at()).toContain("repos=alpha");
});

test("Only show adds one history entry, Back undoes it, and a second click adds nothing", async () => {
  const app = await openApp(tower(both()), "/");
  const before = app.history.length;
  await choose("alpha", "Only show alpha");
  expect(app.at()).toBe("/?repos=alpha");
  expect(rows()).toEqual(["alpha"]);
  expect(app.history.length).toBe(before + 1);

  await choose("alpha", "Only show alpha");
  expect(app.at()).toBe("/?repos=alpha");
  expect(app.history.length).toBe(before + 1);

  app.history.back();
  await flush();
  expect(app.at()).toBe("/");
  expect(rows()).toEqual(["alpha", "beta"]);
});

test("Show all takes repos out of the address and then goes away", async () => {
  const app = await openApp(tower(both()), "/?repos=alpha");
  await click("button", "Show all");
  expect(app.at()).toBe("/");
  expect(rows()).toEqual(["alpha", "beta"]);
  expect(screen.queryByRole("button", { name: "Show all" })).toBeNull();
});

test("showing the last hidden repo takes repos out of the address, and unknown names are dropped", async () => {
  const app = await openApp(tower(both()), "/?repos=gone");
  expect(rows()).toEqual([]);
  await choose("beta", "Show beta in this window");
  expect(app.at()).toBe("/?repos=beta");
  await choose("alpha", "Show alpha in this window");
  expect(app.at()).toBe("/");
});

test("hiding the last shown repo leaves an empty repos that a reload keeps", async () => {
  const app = await openApp(tower(both()), "/?repos=alpha");
  await choose("alpha", "Hide alpha in this window");
  expect(app.at()).toBe("/?repos=");
  const none = "Nothing is waiting for you, based on current filters.";
  expect(screen.getByText(none)).toBeInTheDocument();
  app.unmount();

  const again = await openApp(tower(both()), "/?repos=");
  expect(again.at()).toBe("/?repos=");
  expect(rows()).toEqual([]);
  expect(screen.getByText(none)).toBeInTheDocument();
});

test("with every repo shown and nothing waiting, Needs you says so without mentioning filters", async () => {
  await openApp(tower(), "/");
  expect(screen.getByText("Nothing is waiting on you.")).toBeInTheDocument();
});

test("no control writes the stored view, and the snapshot is always asked for whole", async () => {
  const t = tower(both(), {
    orchestrators: {
      alpha: { alive: false, controllable: true },
      beta: { alive: false, controllable: true },
    } as unknown as Snapshot["orchestrators"],
  });
  const app = await openApp(t, "/");
  await choose("alpha", "Only show alpha");
  await click("button", "Show all");
  await choose("beta", "Hide beta in this window");
  await app.go("/orchestrators?repos=alpha");
  await onPage("Show beta");
  expect(app.at()).toBe("/orchestrators");
  await onPage("Hide alpha");
  expect(app.at()).toBe("/orchestrators?repos=beta");
  await flush(5001);

  expect(t.posts).toEqual([]);
  const snapshots = t.gets.filter((g) => g.startsWith("/api/snapshot"));
  expect(snapshots.length).toBeGreaterThan(1);
  expect(new Set(snapshots)).toEqual(new Set(["/api/snapshot"]));
});

test("each chip counts its repo's waiting tickets, shown or hidden, and shows none at zero", async () => {
  const t = new FakeTower(
    snapshotOf({
      repos: ["alpha", "beta", "gamma"],
      tickets: {
        alpha: [ticketRow({ issue: 1, needs_you: true })],
        beta: [
          ticketRow({ issue: 2, needs_you: true }),
          ticketRow({ issue: 3, needs_you: true }),
          ticketRow({ issue: 4 }),
        ],
        gamma: [ticketRow({ issue: 5 })],
      },
    }),
  );
  await openApp(t, "/?repos=alpha,gamma");
  const count = (repo: string) =>
    screen.queryByTestId(`hidden-count-${repo}`)?.getAttribute("title");
  expect(count("alpha")).toBe("1 ticket needs you in this repo");
  expect(count("beta")).toBe("2 tickets need you in this hidden repo");
  expect(count("gamma")).toBeUndefined();
});

test.each([
  ["/", both(), "(2) Tower"],
  ["/?repos=alpha", [...both(), entry("alpha", 3)], "(2) alpha · Tower"],
  ["/?repos=alpha", [entry("beta", 2)], "alpha · Tower"],
  ["/?repos=", both(), "Tower"],
])(
  "the title at %s follows the shown repos (case %#)",
  async (url, entries, title) => {
    await openApp(tower(entries), url);
    expect(document.title).toBe(title);
  },
);
