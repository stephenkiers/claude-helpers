import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { stepsSummary } from "../needsRule";
import type { HumanStepsView } from "../types";
import { HumanSteps, yourTurnLabel } from "./HumanSteps";

type StepView = HumanStepsView["steps"][number];
type Post = { repo: string; kind: string; payload: Record<string, unknown> };

const PROMPT = "Help me with this step. Get a clear yes before recording it.";
const PLACEHOLDER = "paste result here";

function step(id: string, over: Partial<StepView> = {}): StepView {
  return {
    id,
    text: `Task ${id}`,
    asks: null,
    when: "before_build",
    source: "issue",
    status: "open",
    reason: null,
    via: null,
    ticked_in_issue: false,
    in_issue: true,
    has_result: false,
    can_reopen: false,
    stale: false,
    ...over,
  };
}

function view(
  steps: StepView[],
  over: Partial<HumanStepsView> = {},
): HumanStepsView {
  const count = (s: StepView["status"]) =>
    steps.filter((x) => x.status === s).length;
  return {
    gate: "before_build",
    total: steps.length,
    done: count("done"),
    dropped: count("dropped"),
    open: count("open"),
    steps_only: false,
    notes: [],
    proposal: null,
    steps,
    ...over,
  };
}

function found(id: string, text: string) {
  return {
    id,
    text,
    asks: null,
    when: "before_build" as const,
  };
}

function setup(v: HumanStepsView, commandStatus = "pending") {
  const posts: Post[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      const ok = (body: unknown) => ({
        ok: true,
        status: 200,
        statusText: "OK",
        json: async () => body,
      });
      if (init?.method === "POST") {
        posts.push(JSON.parse(String(init.body)) as Post);
        return ok({ id: "c1" });
      }
      if (String(url).startsWith("/api/step-prompt"))
        return ok({ prompt: PROMPT });
      // By default the command stays unclaimed, so a sent step stays "saving".
      return ok({ id: "c1", kind: "step_done", status: commandStatus });
    }),
  );
  const ui = () =>
    render(
      <QueryClientProvider client={new QueryClient()}>
        <HumanSteps repo="alpha" issue={12} view={v} />
      </QueryClientProvider>,
    );
  return { posts, ui, ...ui() };
}

const buttons = (name: string) =>
  screen.queryAllByRole<HTMLButtonElement>("button", { name });
const resultBoxes = () =>
  screen.queryAllByPlaceholderText<HTMLTextAreaElement>(PLACEHOLDER);
/** The element at an index, failing the test with a clear message when it is missing. */
function at<T>(list: readonly T[], index: number): T {
  const item = list.at(index);
  if (item === undefined) throw new Error(`no element at index ${index}`);
  return item;
}
const pageText = () => document.body.textContent ?? "";
const type = (el: Element, value: string) =>
  fireEvent.change(el, { target: { value } });

/** The reason box that "Drop..." opens: any text box other than a result box. */
const reasonBox = () => {
  const box = screen
    .getAllByRole<HTMLInputElement>("textbox")
    .find((el) => el.placeholder !== PLACEHOLDER);
  if (!box) throw new Error("no reason box is open");
  return box;
};

/** Press whatever submits the open drop form (its label is not fixed). */
function submitDrop() {
  const other =
    /^(Done|Do it with Claude|Drop\.\.\.|Finished|Not happening)$|cancel|keep|back|close/i;
  for (const b of screen
    .getAllByRole("button")
    .filter((b) => !other.test(b.textContent ?? ""))) {
    fireEvent.click(b);
  }
}

/** A build choice, whether drawn as a radio or a button. */
const choice = (name: string) =>
  screen.queryByRole("radio", { name }) ?? screen.getByRole("button", { name });

beforeEach(() => localStorage.clear());
afterEach(() => vi.unstubAllGlobals());

test("shows the checklist in the ticket's wording", () => {
  setup(
    view([
      step("aaaa1111", { status: "done" }),
      step("bbbb2222", { asks: "the client ID" }),
      step("cccc3333", { when: "before_merge" }),
    ]),
  );
  for (const words of [
    "1 of 3 done",
    "before the build",
    "before the merge",
    "Bring back:",
    "the client ID",
  ])
    expect(pageText()).toContain(words);
  // The heading that repeated the summary is gone (#1292 ruling).
  expect(pageText()).not.toContain("You need to do");
  expect(resultBoxes()).toHaveLength(1);
  for (const name of ["Done", "Do it with Claude", "Drop..."])
    expect(buttons(name).length).toBeGreaterThan(0);
});

test("a before-the-merge step is locked while the flow waits before the build", () => {
  setup(view([step("aaaa1111"), step("bbbb2222", { when: "before_merge" })]));
  // Done and Do it with Claude: the build step is live, the merge step is locked; Drop stays open.
  expect(buttons("Done")[0]).toBeEnabled();
  expect(buttons("Done")[1]).toBeDisabled();
  expect(buttons("Do it with Claude")[1]).toBeDisabled();
  expect(buttons("Drop...")[1]).toBeEnabled();
  expect(pageText()).toContain("Available once the build is done");
});

test("Done waits for a required result, and typed text survives a remount", () => {
  const first = setup(view([step("aaaa1111", { asks: "the client ID" })]));
  expect(buttons("Done")[0]).toBeDisabled();
  type(at(resultBoxes(), 0), "client-42");
  expect(buttons("Done")[0]).toBeEnabled();
  first.unmount();
  first.ui();
  expect(resultBoxes()[0]).toHaveValue("client-42");
});

test("saving one step sends its result and leaves the others usable", async () => {
  const { posts } = setup(
    view([
      step("aaaa1111", { asks: "the client ID" }),
      step("bbbb2222", { asks: "the URL" }),
    ]),
  );
  type(at(resultBoxes(), 0), "client-42");
  fireEvent.click(at(buttons("Done"), 0));
  await waitFor(() => expect(posts).toHaveLength(1));
  expect(posts[0]).toMatchObject({
    repo: "alpha",
    kind: "step_done",
    payload: {
      repo: "alpha",
      issue: 12,
      step: "aaaa1111",
      result: "client-42",
    },
  });
  const other = at(resultBoxes(), -1);
  expect(other).toBeEnabled();
  type(other, "https://example.test");
  expect(buttons("Done").at(-1)).toBeEnabled();
});

test("a saved step stays saving, not back to Done, until the snapshot shows it done", async () => {
  const stale = view([step("aaaa1111"), step("bbbb2222")]);
  const { rerender } = setup(stale, "ok");
  fireEvent.click(at(buttons("Done"), 0));
  // flow3 saves it, but the snapshot still shows the step open.
  await waitFor(() => expect(screen.getByText("saving")).toBeVisible(), {
    timeout: 3000,
  });
  await new Promise((r) => setTimeout(r, 1600));
  expect(screen.getByText("saving")).toBeVisible();
  expect(at(buttons("Done"), 0)).toBeDisabled();
  // The snapshot arrives with the step done: saving goes away.
  rerender(
    <QueryClientProvider client={new QueryClient()}>
      <HumanSteps
        repo="alpha"
        issue={12}
        view={view([{ ...step("aaaa1111"), status: "done" }, step("bbbb2222")])}
      />
    </QueryClientProvider>,
  );
  await waitFor(() => expect(screen.queryByText("saving")).toBeNull());
});

test("a save flow3 refuses shows the error and gives the step its buttons back", async () => {
  setup(view([step("aaaa1111")]), "error");
  fireEvent.click(at(buttons("Done"), 0));
  await waitFor(() => expect(screen.getByRole("alert")).toBeVisible(), {
    timeout: 3000,
  });
  expect(screen.queryByText("saving")).toBeNull();
  expect(at(buttons("Done"), 0)).toBeEnabled();
});

test("a finished step is one compact line with no Done button or result box", () => {
  setup(
    view([
      { ...step("aaaa1111", { text: "Sign the form" }), status: "done" },
      step("bbbb2222"),
    ]),
  );
  expect(pageText()).toContain("Sign the form");
  expect(buttons("Done")).toHaveLength(1);
  expect(resultBoxes()).toHaveLength(0);
});

test("Drop... needs a reason", async () => {
  const { posts } = setup(view([step("aaaa1111")]));
  fireEvent.click(at(buttons("Drop..."), 0));
  submitDrop();
  expect(posts).toEqual([]);
  type(reasonBox(), "not needed any more");
  submitDrop();
  await waitFor(() => expect(posts).toHaveLength(1));
  expect(posts[0]).toMatchObject({
    kind: "step_drop",
    payload: {
      repo: "alpha",
      issue: 12,
      step: "aaaa1111",
      reason: "not needed any more",
    },
  });
});

test("dropping the last step of a steps-only ticket asks how the ticket ends", async () => {
  const { posts } = setup(
    view(
      [
        step("aaaa1111", { status: "dropped", reason: "moot" }),
        step("bbbb2222"),
      ],
      { steps_only: true },
    ),
  );
  fireEvent.click(at(buttons("Drop..."), 0));
  type(reasonBox(), "plans changed");
  if (!screen.queryByText("Not happening")) submitDrop();
  expect(await screen.findByText("Finished")).toBeInTheDocument();
  fireEvent.click(screen.getByText("Not happening"));
  if (posts.length === 0) submitDrop();
  await waitFor(() => expect(posts.length).toBeGreaterThan(0));
  expect(posts[0]?.payload).toMatchObject({
    step: "bbbb2222",
    reason: "plans changed",
    outcome: "not_happening",
  });
});

test("Do it with Claude copies the loaded prompt", async () => {
  const writeText = vi.fn(async () => {});
  Object.defineProperty(navigator, "clipboard", {
    value: { writeText },
    configurable: true,
  });
  setup(view([step("aaaa1111")]));
  await waitFor(() => {
    fireEvent.click(at(buttons("Do it with Claude"), 0));
    expect(writeText).toHaveBeenCalledWith(PROMPT);
  });
});

test("Reopen shows only when the step allows it", () => {
  const closed = setup(view([step("aaaa1111", { status: "done" })]));
  expect(buttons("Reopen")).toHaveLength(0);
  closed.unmount();
  setup(view([step("aaaa1111", { status: "done", can_reopen: true })]));
  expect(buttons("Reopen")).toHaveLength(1);
});

test("a step ticked in the issue says so and still offers Done", () => {
  setup(view([step("aaaa1111", { ticked_in_issue: true })]));
  expect(pageText()).toContain("ticked in the issue");
  expect(buttons("Done")[0]).toBeEnabled();
});

test("only a stale step warns that the code changed", () => {
  const warning = "The code changed since you did this";
  const done = { status: "done" as const, when: "before_merge" as const };
  const fresh = setup(view([step("aaaa1111", done)]));
  expect(pageText()).not.toContain(warning);
  fresh.unmount();
  setup(view([step("aaaa1111", { ...done, stale: true })]));
  expect(pageText()).toContain(warning);
});

test("'All done, resuming' shows only for a flow parked before the build", () => {
  const done = [step("aaaa1111", { status: "done" })];
  const parked = setup(view(done));
  expect(pageText()).toContain("All done, resuming");
  parked.unmount();
  const merge = setup(view(done, { gate: "before_merge" }));
  expect(pageText()).not.toContain("All done, resuming");
  merge.unmount();
  setup(view(done, { gate: null }));
  expect(pageText()).not.toContain("All done, resuming");
});

test("an open before-merge step does not hide 'All done, resuming' before the build", () => {
  setup(
    view([
      step("aaaa1111", { status: "done" }),
      step("bbbb2222", { when: "before_merge" }),
    ]),
  );
  expect(pageText()).toContain("All done, resuming");
});

test("a proposal-only view is 'your turn' with no count", () => {
  const proposal = { found: [], preselect_build: false, more: false };
  expect(yourTurnLabel(view([], { proposal }))).toBe("your turn");
});

test("a waiting panel with no steps shows no counts, and notes show as written", () => {
  setup(
    view([], {
      notes: ["Could not read this line: x", "Could not read this line: x"],
      proposal: { found: [], preselect_build: false, more: false },
    }),
  );
  expect(pageText()).not.toContain("0 things");
  expect(pageText()).not.toContain("0 of 0");
  expect(screen.getAllByText("Could not read this line: x")).toHaveLength(2);
});

test("the result box and the drop reason have names", () => {
  setup(view([step("aaaa1111", { asks: "the client ID" })]));
  expect(
    screen.getByRole("textbox", { name: "Result for: Task aaaa1111" }),
  ).toBeInTheDocument();
  fireEvent.click(at(buttons("Drop..."), 0));
  expect(screen.getByRole("textbox", { name: "Reason" })).toBeInTheDocument();
});

test("the panel asks about building with no found steps, and waits for a choice", async () => {
  const { posts } = setup(
    view([step("aaaa1111")], {
      proposal: { found: [], preselect_build: false, more: false },
    }),
  );
  expect(pageText()).toContain("Is there also something to build?");
  for (const name of ["Build it", "Only these steps", "Don't build"])
    expect(choice(name)).toBeInTheDocument();
  expect(
    document.querySelector(
      'input[type="radio"]:checked, [aria-pressed="true"], [aria-checked="true"]',
    ),
  ).toBeNull();
  const confirm = screen.getByRole("button", { name: "Confirm" });
  expect(confirm).toBeDisabled();
  fireEvent.click(choice("Only these steps"));
  expect(confirm).toBeEnabled();
  fireEvent.click(confirm);
  await waitFor(() => expect(posts).toHaveLength(1));
  expect(posts[0]).toMatchObject({
    kind: "step_confirm",
    payload: { repo: "alpha", issue: 12, keep: [], build: "steps_only" },
  });
});

test("found steps can be removed one by one and only kept ids are sent", async () => {
  const { posts } = setup(
    view([], {
      proposal: {
        found: [
          found("aaaa1111", "Create the account"),
          found("bbbb2222", "Buy the domain"),
          found("cccc3333", "Sign the form"),
        ],
        preselect_build: false,
        more: false,
      },
    }),
  );
  expect(pageText()).toContain("The check found these steps");
  fireEvent.click(at(screen.getAllByRole("button", { name: /remove/i }), 1));
  expect(pageText()).not.toContain("Buy the domain");
  expect(pageText()).toContain("Sign the form");
  fireEvent.click(choice("Build it"));
  fireEvent.click(screen.getByRole("button", { name: "Confirm" }));
  await waitFor(() => expect(posts).toHaveLength(1));
  expect(posts[0]?.payload).toMatchObject({
    keep: ["aaaa1111", "cccc3333"],
    build: "build",
  });
});

test("the summary, the count line and the card label agree on what is done", () => {
  const v = view([
    step("aaaa1111", { status: "done" }),
    step("bbbb2222", { status: "dropped", reason: "moot" }),
    step("cccc3333"),
  ]);
  setup(v);
  expect(stepsSummary(v)).toBe("3 things for you to do, 2 done");
  expect(pageText()).toContain("3 things for you to do, 2 done");
  expect(pageText()).toContain("2 of 3 done (1 dropped)");
  expect(yourTurnLabel(v)).toBe("your turn (2/3)");
});

test("the result box says where the result goes, and for a steps-only ticket that nothing uses it", () => {
  const ask = [step("aaaa1111", { asks: "the client ID" })];
  const build = setup(view(ask));
  expect(pageText()).toContain(
    "This stays on this machine. It goes to this ticket's plan and build, and nowhere else.",
  );
  expect(pageText()).not.toContain("steps only");
  expect(pageText()).toContain("shorter than 12 characters");
  build.unmount();
  setup(view(ask, { steps_only: true }));
  expect(pageText()).toContain(
    "This stays on this machine. This ticket is steps only, so nothing is planned or built and nothing will use the result.",
  );
  expect(pageText()).not.toContain("plan and build, and nowhere else");
});

test("each step says its status in words for a screen reader", () => {
  setup(
    view([
      step("aaaa1111", { status: "done" }),
      step("bbbb2222", { status: "dropped", reason: "moot" }),
      step("cccc3333"),
    ]),
  );
  for (const words of [
    "Status: done.",
    "Status: dropped.",
    "Status: not done yet.",
  ])
    expect(screen.getByText(words)).toHaveClass("sr-only");
});

test("every id a button or box points at exists, and repeated buttons name their step", () => {
  setup(
    view([
      step("aaaa1111", { asks: "the client ID" }),
      step("bbbb2222", { when: "before_merge", asks: "the URL" }),
    ]),
  );
  const refs = [...document.querySelectorAll("[aria-describedby]")].flatMap(
    (el) => (el.getAttribute("aria-describedby") ?? "").split(" "),
  );
  expect(refs.length).toBeGreaterThan(0);
  for (const id of refs) expect(document.getElementById(id)).not.toBeNull();
  // The locked step's Done says why it is off, and both Done buttons say which step they are for.
  expect(buttons("Done")[0]).toHaveAccessibleDescription(
    /Task aaaa1111.*Paste the result to finish/,
  );
  expect(buttons("Done")[1]).toHaveAccessibleDescription(
    /Task bbbb2222.*Available once the build is done/,
  );
  expect(buttons("Drop...")[0]).toHaveAccessibleDescription("Task aaaa1111");
});

test("a command in flight is announced in a live region", async () => {
  setup(view([step("aaaa1111")]));
  const regions = screen.getAllByRole("status");
  expect(regions.some((r) => r.textContent?.includes("saving"))).toBe(false);
  fireEvent.click(at(buttons("Done"), 0));
  await waitFor(() =>
    expect(screen.getByText("saving")).toHaveAttribute("role", "status"),
  );
});

test("a save that is never confirmed says so after a while, and gives the buttons back", async () => {
  vi.useFakeTimers();
  try {
    setup(view([step("aaaa1111")]));
    fireEvent.click(at(buttons("Done"), 0));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(20500);
    });
    expect(screen.getByRole("alert")).toHaveTextContent(
      "Check the step before trying again.",
    );
    expect(screen.queryByText("saving")).toBeNull();
    expect(at(buttons("Done"), 0)).toBeEnabled();
  } finally {
    vi.useRealTimers();
  }
});

test("a saved step the snapshot never shows says so, and does not quietly go back", async () => {
  vi.useFakeTimers();
  try {
    setup(view([step("aaaa1111")]), "ok");
    fireEvent.click(at(buttons("Done"), 0));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2500);
    });
    expect(screen.getByText("saving")).toBeVisible();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(20500);
    });
    expect(screen.getByRole("alert")).toHaveTextContent(
      "Check the step before trying again.",
    );
  } finally {
    vi.useRealTimers();
  }
});

test("Drop... puts the cursor in Reason, Enter confirms and Escape cancels back to Drop...", async () => {
  const { posts } = setup(view([step("aaaa1111")]));
  const drop = at(buttons("Drop..."), 0);
  fireEvent.click(drop);
  expect(screen.getByRole("textbox", { name: "Reason" })).toHaveFocus();
  fireEvent.keyDown(reasonBox(), { key: "Escape" });
  expect(screen.queryByRole("textbox", { name: "Reason" })).toBeNull();
  expect(drop).toHaveFocus();
  fireEvent.click(drop);
  fireEvent.keyDown(reasonBox(), { key: "Enter" });
  expect(posts).toEqual([]);
  type(reasonBox(), "not needed");
  fireEvent.keyDown(reasonBox(), { key: "Enter" });
  await waitFor(() => expect(posts).toHaveLength(1));
  expect(posts[0]).toMatchObject({
    kind: "step_drop",
    payload: { reason: "not needed" },
  });
});

test("the outcome question can be cancelled and says what each answer does", async () => {
  const { posts } = setup(view([step("aaaa1111")], { steps_only: true }));
  fireEvent.click(at(buttons("Drop..."), 0));
  type(reasonBox(), "plans changed");
  fireEvent.click(screen.getByRole("button", { name: "Confirm" }));
  expect(await screen.findByText("Finished")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Finished" })).toHaveFocus();
  expect(
    screen.getByRole("button", { name: "Finished" }),
  ).toHaveAccessibleDescription("Closes the issue. Nothing is built.");
  expect(
    screen.getByRole("button", { name: "Not happening" }),
  ).toHaveAccessibleDescription(
    "Stops the flow and leaves the issue open. Nothing is built.",
  );
  fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
  expect(screen.queryByText("Finished")).toBeNull();
  expect(posts).toEqual([]);
  expect(at(buttons("Drop..."), 0)).toBeEnabled();
});

test("a result typed for a step is forgotten from the browser once the step is done", () => {
  const key = "tower:step:alpha#12:aaaa1111";
  localStorage.setItem(key, "client-42");
  setup(view([step("aaaa1111", { asks: "the client ID", status: "done" })]));
  expect(localStorage.getItem(key)).toBeNull();
});

test("a result that looks like a secret is never written to browser storage", () => {
  const key = "tower:step:alpha#12:aaaa1111";
  setup(view([step("aaaa1111", { asks: "the key" })]));
  type(at(resultBoxes(), 0), "client-42");
  expect(localStorage.getItem(key)).toBe("client-42");
  type(at(resultBoxes(), 0), `sk-${"a1".repeat(12)}`);
  expect(localStorage.getItem(key)).toBeNull();
  expect(screen.getByRole("alert")).toHaveTextContent("looks like a secret");
});

test("the prompt is fetched only for an open step that is not locked", async () => {
  const { posts: _posts } = setup(
    view([step("aaaa1111"), step("bbbb2222", { when: "before_merge" })]),
  );
  await waitFor(() => {
    const urls = (fetch as ReturnType<typeof vi.fn>).mock.calls
      .map((c) => String(c[0]))
      .filter((u) => u.startsWith("/api/step-prompt"));
    expect(urls.some((u) => u.includes("aaaa1111"))).toBe(true);
    expect(urls.some((u) => u.includes("bbbb2222"))).toBe(false);
  });
});

test("a server refusal of a step command shows its message", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (_url: string, init?: RequestInit) => {
      if (init?.method === "POST")
        return new Response(
          JSON.stringify({
            error:
              "This step comes after the build, so it can't be marked done yet. You can still drop it.",
          }),
          {
            status: 409,
          },
        );
      return new Response(JSON.stringify({ prompt: PROMPT }), { status: 200 });
    }),
  );
  render(
    <QueryClientProvider client={new QueryClient()}>
      <HumanSteps
        repo="alpha"
        issue={12}
        view={view([step("aaaa1111", { when: "before_merge" })], {
          gate: "before_merge",
        })}
      />
    </QueryClientProvider>,
  );
  fireEvent.click(at(buttons("Done"), 0));
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "This step comes after the build, so it can't be marked done yet. You can still drop it.",
  );
});

test("a repeated done that the server refuses shows why, and the step keeps its buttons", async () => {
  const refusal =
    "This step is already done, so the new result was not recorded and the old one is kept. To replace it, reopen the step (that clears the old result), then mark it done again.";
  vi.stubGlobal(
    "fetch",
    vi.fn(async (_url: string, init?: RequestInit) =>
      init?.method === "POST"
        ? new Response(JSON.stringify({ error: refusal }), { status: 409 })
        : new Response(JSON.stringify({ prompt: PROMPT }), { status: 200 }),
    ),
  );
  render(
    <QueryClientProvider client={new QueryClient()}>
      <HumanSteps repo="alpha" issue={12} view={view([step("aaaa1111")])} />
    </QueryClientProvider>,
  );
  fireEvent.click(at(buttons("Done"), 0));
  expect(await screen.findByRole("alert")).toHaveTextContent(refusal);
  expect(at(buttons("Done"), 0)).toBeEnabled();
});
