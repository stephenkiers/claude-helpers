// The Quick filters dropdown, through the whole app: what it posts, and what it asks first.
import { fireEvent, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import fixture from "../fixtures/views-posts.json";
import { filterCount } from "../needsYouView";
import {
  asking,
  FakeTower,
  flush,
  needsEntry,
  openApp,
  resetTower,
  savedFilter,
  snapshotOf,
  ticketRow,
} from "../test-tower";
import type { ViewsRequest } from "../types";
import { PLAIN_DEFAULT } from "../windowView";

const ALPHA = savedFilter({
  id: "f-0000000a",
  name: "First",
  repos: ["alpha", "gone"],
});
const BETA = savedFilter({
  id: "f-0000000b",
  name: "Second",
  repos: ["beta"],
});
const warning = (leftOut: string) =>
  `Mac stop alerts and flow3 inbox will follow these repos. Left out: ${leftOut}, and any repo added later.`;

beforeEach(() => {
  vi.useFakeTimers();
  vi.stubGlobal("scrollTo", vi.fn());
});
afterEach(resetTower);

function tower() {
  const fake = new FakeTower(snapshotOf({ repos: ["alpha", "beta"] }));
  fake.save(ALPHA, BETA);
  return fake;
}

const trigger = () => screen.getByRole("button", { name: /^Filter: / });
const dialog = () => screen.getByRole("dialog", { name: "Quick filters" });
const isOpen = () => screen.queryByRole("dialog") !== null;
const find = () => within(dialog()).getByLabelText("Find a filter");
const button = (name: string) => within(dialog()).getByRole("button", { name });
/** The filters listed, by name. */
const listed = () =>
  ["Default", "First", "Second"].filter(
    (name) => within(dialog()).queryByRole("button", { name }) !== null,
  );

async function press(name: string) {
  fireEvent.click(button(name));
  await flush();
}

type App = Awaited<ReturnType<typeof openApp>>;

/** Holds every reply to a filter write until the returned function is called. */
function holdWrites() {
  const answer = globalThis.fetch;
  let release = () => {};
  const held = new Promise<void>((resolve) => {
    release = resolve;
  });
  vi.stubGlobal("fetch", async (input: string, init?: RequestInit) => {
    const response = await answer(input, init);
    if (init?.method === "POST") await held;
    return response;
  });
  return async () => {
    release();
    await flush();
  };
}

/** The keys of an object at every level. */
function shape(value: unknown): unknown {
  if (typeof value !== "object" || value === null || Array.isArray(value))
    return true;
  return Object.fromEntries(
    Object.entries(value).map(([key, inner]) => [key, shape(inner)]),
  );
}

/** Every body has the keys the server's own tests accept, so neither side can drift alone. */
function expectKnownShapes(bodies: ViewsRequest[]) {
  for (const body of bodies) {
    const like = fixture.find((f) => f.op === body.op);
    expect(shape(body)).toEqual(shape(like));
  }
}

test("Save as new filter posts what the window shows and switches to the new filter", async () => {
  const fake = tower();
  const app = await openApp(fake, "/board?repos=alpha&blocked=true&nq=walls");
  expect(trigger()).toHaveAccessibleName("Filter: Default, changed");
  expect(trigger()).toHaveTextContent("Default · changed");
  fireEvent.click(trigger());
  await press("Save as new filter");
  const name = screen.getByLabelText("Name of the new filter");
  expect(name).toHaveFocus();
  fireEvent.change(name, { target: { value: " Third " } });
  await press("Save");
  expect(fake.viewPosts).toEqual([
    {
      op: "create",
      name: "Third",
      repos: ["alpha"],
      board: { ...PLAIN_DEFAULT.board, blocked: true },
      needs: { q: "walls", byEpic: false },
    },
  ]);
  expectKnownShapes(fake.viewPosts);
  expect(app.at()).toBe("/board?view=f-00000003");
  expect(isOpen()).toBe(false);
  expect(trigger()).toHaveAccessibleName("Filter: Third");
});

test("with every repo shown a new filter is saved for all repos, later ones included", async () => {
  const fake = tower();
  await openApp(fake, `/?view=${ALPHA.id}&repos=*`);
  fireEvent.click(trigger());
  await press("Save as new filter");
  fireEvent.change(screen.getByLabelText("Name of the new filter"), {
    target: { value: "All" },
  });
  await press("Save");
  expect(fake.viewPosts).toMatchObject([{ op: "create", repos: null }]);
});

test("Update keeps the filter's repos when they were not changed, one Tower does not know included", async () => {
  const fake = tower();
  const app = await openApp(fake, `/?view=${ALPHA.id}&nq=walls`);
  fireEvent.click(trigger());
  await press("Update First");
  expect(fake.viewPosts).toEqual([
    {
      op: "update",
      id: ALPHA.id,
      repos: ["alpha", "gone"],
      board: PLAIN_DEFAULT.board,
      needs: { q: "walls", byEpic: false },
    },
  ]);
  expectKnownShapes(fake.viewPosts);
  expect(app.at()).toBe(`/?view=${ALPHA.id}`);
  expect(trigger()).toHaveAccessibleName("Filter: First");
});

test("Update with other repos keeps the one Tower does not know, and is not offered when nothing changed", async () => {
  const fake = tower();
  const app = await openApp(fake, `/?view=${ALPHA.id}`);
  fireEvent.click(trigger());
  expect(within(dialog()).queryByText("Update First")).toBeNull();
  await app.go(`/?view=${ALPHA.id}&repos=beta`);
  await press("Update First");
  expect(fake.viewPosts).toMatchObject([{ repos: ["beta", "gone"] }]);
});

test("Rename asks for the name in place and stays open", async () => {
  const fake = tower();
  await openApp(fake, "/");
  fireEvent.click(trigger());
  await press("Rename Second");
  const input = screen.getByLabelText("New name for Second");
  expect(input).toHaveValue("Second");
  fireEvent.change(input, { target: { value: "Other" } });
  await press("Rename");
  expect(fake.viewPosts).toEqual([
    { op: "rename", id: BETA.id, name: "Other" },
  ]);
  expectKnownShapes(fake.viewPosts);
  expect(button("Other")).toBeInTheDocument();
  expect(button("Rename Other")).toHaveFocus();
});

test("Delete asks first, and Escape or Cancel gives the focus back to its button", async () => {
  const fake = tower();
  const app = await openApp(fake, `/?view=${ALPHA.id}`);
  fireEvent.click(trigger());
  await press("Delete Second");
  expect(screen.getByText("Delete Second?")).toBeInTheDocument();
  fireEvent.keyDown(document.activeElement ?? document.body, { key: "Escape" });
  expect(isOpen()).toBe(true);
  expect(button("Delete Second")).toHaveFocus();
  await press("Delete Second");
  await press("Cancel");
  expect(button("Delete Second")).toHaveFocus();
  expect(fake.viewPosts).toEqual([]);
  await press("Delete Second");
  await press("Delete");
  expect(fake.viewPosts).toEqual([{ op: "delete", id: BETA.id }]);
  expectKnownShapes(fake.viewPosts);
  expect(listed()).toEqual(["Default", "First"]);
  expect(app.at()).toBe(`/?view=${ALPHA.id}`);
});

test("deleting the filter in use goes to Default without saying it is gone", async () => {
  const fake = tower();
  const app = await openApp(fake, `/?view=${ALPHA.id}&nq=x`);
  // Whatever is on the page at any moment, not only at the end.
  let wasCalledGone = false;
  const watch = new MutationObserver(() => {
    wasCalledGone ||= screen.queryByText(/no longer exists/) !== null;
  });
  watch.observe(document.body, { childList: true, subtree: true });
  fireEvent.click(trigger());
  await press("Delete First");
  await press("Delete");
  watch.disconnect();
  expect(app.at()).toBe("/");
  expect(trigger()).toHaveAccessibleName("Filter: Default");
  expect(wasCalledGone).toBe(false);
});

test("Default has no Rename or Delete", async () => {
  await openApp(tower(), "/");
  fireEvent.click(trigger());
  expect(within(dialog()).queryByLabelText("Rename Default")).toBeNull();
  expect(within(dialog()).queryByLabelText("Delete Default")).toBeNull();
});

test.each([
  ["a Default never saved", null, "/?repos=alpha", ["alpha"], "beta"],
  [
    "a Default of both repos",
    ["alpha", "beta"],
    "/?repos=beta",
    ["beta"],
    "alpha",
  ],
])(
  "taking a repo out of %s is confirmed first",
  async (_, repos, url, saved, leftOut) => {
    const fake = tower();
    fake.save({ ...PLAIN_DEFAULT, repos }, ALPHA);
    const app = await openApp(fake, url);
    fireEvent.click(trigger());
    await press("Update Default");
    expect(screen.getByText(warning(leftOut))).toBeInTheDocument();
    expect(fake.viewPosts).toEqual([]);
    await press("Cancel");
    expect(fake.viewPosts).toEqual([]);
    expect(button("Update Default")).toHaveFocus();
    await press("Update Default");
    await press("Update Default");
    expect(fake.viewPosts).toMatchObject([
      { op: "update", id: "default", repos: saved },
    ]);
    expect(app.at()).toBe("/");
  },
);

test("a Default that loses no repo is updated without a question", async () => {
  const fake = tower();
  fake.save({ ...PLAIN_DEFAULT, repos: ["alpha"] });
  await openApp(fake, "/?repos=*");
  fireEvent.click(trigger());
  await press("Update Default");
  expect(fake.viewPosts).toMatchObject([{ id: "default", repos: null }]);
});

test("a refused save shows the server's words and changes nothing", async () => {
  const fake = tower();
  fake.viewsRefusal = 'A filter named "First" already exists.';
  const app = await openApp(fake, "/?repos=beta");
  fireEvent.click(trigger());
  await press("Save as new filter");
  fireEvent.change(screen.getByLabelText("Name of the new filter"), {
    target: { value: "First" },
  });
  await press("Save");
  expect(within(dialog()).getByRole("alert")).toHaveTextContent(
    'A filter named "First" already exists.',
  );
  expect(screen.getByLabelText("Name of the new filter")).toHaveValue("First");
  expect(app.at()).toBe("/?repos=beta");
});

test("with nothing saved the dropdown says so and can save", async () => {
  await openApp(new FakeTower(snapshotOf()), "/");
  fireEvent.click(trigger());
  expect(within(dialog()).getByText("No saved filters yet.")).toBeVisible();
  expect(button("Save as new filter")).toBeEnabled();
});

test("Cmd+K opens and closes the dropdown; Ctrl+K and other combinations do not", async () => {
  await openApp(tower(), "/");
  for (const keys of [
    { ctrlKey: true },
    {},
    { metaKey: true, shiftKey: true },
  ]) {
    fireEvent.keyDown(document.body, { key: "k", ...keys });
    expect(isOpen()).toBe(false);
  }
  // false: the browser's own Cmd+K was prevented.
  expect(fireEvent.keyDown(document.body, { key: "k", metaKey: true })).toBe(
    false,
  );
  expect(find()).toHaveFocus();
  fireEvent.keyDown(find(), { key: "k", metaKey: true });
  expect(isOpen()).toBe(false);
  expect(trigger()).toHaveFocus();
});

test("the arrows stop at the ends, and Enter switches unless a word is being composed", async () => {
  const app = await openApp(tower(), "/");
  fireEvent.keyDown(document.body, { key: "k", metaKey: true });
  fireEvent.keyDown(find(), { key: "ArrowUp" });
  for (let i = 0; i < 5; i++) fireEvent.keyDown(find(), { key: "ArrowDown" });
  fireEvent.keyDown(find(), { key: "ArrowUp" });
  fireEvent.keyDown(find(), { key: "Enter", isComposing: true });
  expect(isOpen()).toBe(true);
  fireEvent.keyDown(find(), { key: "Enter" });
  await flush();
  expect(app.at()).toBe(`/?view=${ALPHA.id}`);
  expect(isOpen()).toBe(false);
});

test("typing finds a filter by name or by a repo in its list", async () => {
  const app = await openApp(tower(), "/");
  fireEvent.click(trigger());
  expect(listed()).toEqual(["Default", "First", "Second"]);
  expect(button("Default")).toHaveAttribute("aria-current", "true");
  fireEvent.change(find(), { target: { value: "fir" } });
  expect(listed()).toEqual(["First"]);
  fireEvent.change(find(), { target: { value: "zzz" } });
  expect(within(dialog()).getByText("No filter matches.")).toBeVisible();
  // Default shows beta too, but has no list that names it.
  fireEvent.change(find(), { target: { value: "BETA" } });
  expect(listed()).toEqual(["Second"]);
  fireEvent.keyDown(find(), { key: "Enter" });
  await flush();
  expect(app.at()).toBe(`/?view=${BETA.id}`);
});

test("Escape and a click elsewhere close the dropdown; a click inside does not", async () => {
  await openApp(tower(), "/");
  fireEvent.click(trigger());
  fireEvent.click(find());
  expect(isOpen()).toBe(true);
  fireEvent.keyDown(find(), { key: "Escape" });
  expect(isOpen()).toBe(false);
  expect(trigger()).toHaveFocus();
  fireEvent.click(trigger());
  fireEvent.click(document.body);
  expect(isOpen()).toBe(false);
  expect(trigger()).toHaveFocus();
});

test("each filter counts the unblocked tickets that need you and match its search, and shows none at zero", async () => {
  const waiting = (issue: number, over = {}) =>
    ticketRow({ issue, state: "started", needs_you: true, ...over });
  const snapshot = asking(
    [
      needsEntry({ issue: 1, title: "Walls" }),
      needsEntry({ issue: 2, title: "Doors" }),
    ],
    {
      repos: ["alpha", "beta"],
      tickets: {
        alpha: [
          waiting(1, { title: "Walls" }),
          waiting(2, { title: "Doors" }),
          waiting(3, { title: "Walls again", blocked: true }),
          waiting(4, { title: "Old walls", state: "removed" }),
        ],
      },
    },
  );
  const walls = { ...ALPHA, needs: { q: "walls", byEpic: false } };
  expect(filterCount(snapshot, walls)).toBe(1);
  expect(filterCount(snapshot, ALPHA)).toBe(2);
  const fake = new FakeTower(snapshot);
  fake.save(walls, BETA);
  await openApp(fake, "/");
  fireEvent.click(trigger());
  expect(button("Default 2")).toBeInTheDocument();
  expect(button("First 1")).toBeInTheDocument();
  expect(button("Second")).toHaveTextContent(/^Second$/);
});

test("a save refused after the dropdown closed is still shown, once, and can be dismissed", async () => {
  const fake = tower();
  fake.viewsRefusal = "The disk is full.";
  await openApp(fake, `/?view=${ALPHA.id}&nq=walls`);
  const release = holdWrites();
  fireEvent.click(trigger());
  await press("Update First");
  fireEvent.keyDown(document.body, { key: "Escape" });
  await release();
  expect(isOpen()).toBe(false);
  expect(screen.getByRole("alert")).toHaveTextContent("The disk is full.");
  fireEvent.click(trigger());
  expect(screen.getAllByRole("alert")).toHaveLength(1);
  expect(within(dialog()).getByRole("alert")).toBeVisible();
  await press("Dismiss");
  expect(screen.queryByRole("alert")).toBeNull();
});

test.each([
  ["picked in the dropdown", () => press("Second")],
  // Such as the browser's Back button: the dropdown stays open.
  ["opened by address", (app: App) => app.go(`/?view=${BETA.id}`)],
])("a late update does not leave a filter %s since", async (_, leave) => {
  const app = await openApp(tower(), `/?view=${ALPHA.id}&nq=walls`);
  const release = holdWrites();
  fireEvent.click(trigger());
  await press("Update First");
  await leave(app);
  await release();
  expect(app.at()).toBe(`/?view=${BETA.id}`);
});

test("a new filter whose reply is late is not switched to once the dropdown was closed", async () => {
  const app = await openApp(tower(), "/?nq=walls");
  const release = holdWrites();
  fireEvent.click(trigger());
  await press("Save as new filter");
  fireEvent.change(screen.getByLabelText("Name of the new filter"), {
    target: { value: "Third" },
  });
  await press("Save");
  fireEvent.click(document.body);
  await release();
  expect(app.at()).toBe("/?nq=walls");
});

test("a late reply does not close a dropdown that was opened again", async () => {
  await openApp(tower(), `/?view=${ALPHA.id}&nq=walls`);
  const release = holdWrites();
  fireEvent.click(trigger());
  await press("Update First");
  fireEvent.click(trigger());
  fireEvent.click(trigger());
  await release();
  expect(isOpen()).toBe(true);
});

test.each([
  ["stays on the filter picked since", "First", ALPHA, BETA, BETA],
  ["leaves the deleted filter picked since", "Second", BETA, BETA, null],
])("a late delete %s", async (_, name, deleted, picked, end) => {
  const app = await openApp(tower(), `/?view=${ALPHA.id}`);
  const release = holdWrites();
  fireEvent.click(trigger());
  await press(`Delete ${name}`);
  await press("Delete");
  await app.go(`/?view=${picked.id}`);
  await release();
  expect(app.at()).toBe(end ? `/?view=${end.id}` : "/");
  expect(listed()).not.toContain(deleted.name);
});

test("the highlighted filter is named to a screen reader and scrolled into view", async () => {
  await openApp(tower(), "/");
  const scrolled: string[] = [];
  HTMLElement.prototype.scrollIntoView = function (this: HTMLElement) {
    scrolled.push(this.id);
  };
  try {
    fireEvent.click(trigger());
    const active = () => find().getAttribute("aria-activedescendant") ?? "";
    const list = find().getAttribute("aria-controls") ?? "";
    expect(document.getElementById(list)?.tagName).toBe("UL");
    expect(document.getElementById(active())).toHaveTextContent("Default");
    fireEvent.keyDown(find(), { key: "ArrowDown" });
    expect(document.getElementById(active())).toHaveTextContent("First");
    expect(scrolled.at(-1)).toBe(active());
    fireEvent.change(find(), { target: { value: "zzz" } });
    expect(find()).not.toHaveAttribute("aria-activedescendant");
  } finally {
    // jsdom has none of its own.
    Reflect.deleteProperty(HTMLElement.prototype, "scrollIntoView");
  }
});

test("the first save says which repos it will no longer hide", async () => {
  const fake = new FakeTower(snapshotOf({ repos: ["alpha", "beta"] }));
  fake.views = {
    state: "missing",
    filters: [PLAIN_DEFAULT],
    muted: ["alpha", "beta"],
  };
  await openApp(fake, "/");
  fireEvent.click(trigger());
  const ending = /Saving a filter ends the old hiding/;
  expect(within(dialog()).getByText(ending)).toHaveTextContent(
    "Saving a filter ends the old hiding of alpha, beta: alerts and flow3 inbox will include them until you hide them and update Default.",
  );
  await press("Save as new filter");
  fireEvent.change(screen.getByLabelText("Name of the new filter"), {
    target: { value: "Third" },
  });
  await press("Save");
  fireEvent.click(trigger());
  expect(within(dialog()).queryByText(ending)).toBeNull();
});
