// #1513 T19: the confirm view says what putting a flow away drops, and sends what the person looked at.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { PutAway } from "./PutAway";

const TOKEN = "0a1b2c3d4e5f";

/** A put-away summary as flow3 reports it (put_away.summary). */
function drops(over: Record<string, unknown> = {}) {
  return {
    status: "waiting_human",
    questions: [{ id: "q1", text: "Which store should hold it?" }],
    pr: 4711,
    steps: [] as { id: string; text: string }[],
    panel_waiting: false,
    agents: [{ role: "reviewer", pid: 4242, verified: true }],
    unknown: [] as string[],
    merged_hint: false,
    token: TOKEN,
    ...over,
  };
}

const STEPS = { steps: [{ id: "aaaa1111", text: "Sign the form" }] };

let client: QueryClient;
let posts: { kind: string; payload: Record<string, unknown> }[];

beforeEach(() => {
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  posts = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      const json = (body: unknown, status = 200) =>
        new Response(JSON.stringify(body), { status });
      if (init?.method === "POST" && url === "/api/command") {
        posts.push(JSON.parse(String(init.body)));
        return json({ id: "cmd-1" });
      }
      return json({ error: "not found" }, 404);
    }),
  );
});

afterEach(() => vi.unstubAllGlobals());

function view(summary: ReturnType<typeof drops>) {
  const info = {
    can: true,
    why: "",
    command: "flow3 abandon 12 --repo alpha",
    drops: summary,
    merged_command: "",
  };
  return (
    <QueryClientProvider client={client}>
      <PutAway
        repo="alpha"
        issue={12}
        info={info}
        flow="12-ticket-aaaa"
        followups={[]}
        waitedOnBy={[]}
      />
    </QueryClientProvider>
  );
}

const button = (name: string) => screen.getByRole("button", { name });
const open = () => userEvent.click(button("Put away"));
const pageText = () => document.body.textContent ?? "";

/** The one button of the open confirm view that is not Cancel. */
function confirmButton() {
  const found = screen
    .getAllByRole<HTMLButtonElement>("button")
    .filter((b) => b.textContent !== "Cancel");
  expect(found).toHaveLength(1);
  return found[0] as HTMLButtonElement;
}

test("the confirm view lists the questions, PR, steps and agents it drops", async () => {
  render(view(drops(STEPS)));
  await open();
  for (const words of [
    "Which store should hold it?",
    "4711",
    "Sign the form",
    "reviewer",
  ])
    expect(pageText()).toContain(words);
});

test("the confirm view says which parts could not be read", async () => {
  const shown: string[] = [];
  for (const unknown of [[], ["pr"], ["agents"]]) {
    const { unmount } = render(
      view(drops({ questions: [], pr: null, agents: [], unknown })),
    );
    await open();
    shown.push(pageText());
    unmount();
  }
  expect(new Set(shown).size).toBe(3);
});

test.each([
  { name: "no open steps", over: {}, dropSteps: undefined },
  { name: "open steps", over: STEPS, dropSteps: true },
])(
  "with $name the only confirm button sends yes, the token and drop_steps $dropSteps",
  async ({ over, dropSteps }) => {
    render(view(drops(over)));
    await open();
    expect(posts).toHaveLength(0);
    await userEvent.click(confirmButton());
    await waitFor(() => expect(posts).toHaveLength(1));
    expect(posts[0]?.kind).toBe("abandon");
    expect(posts[0]?.payload).toMatchObject({
      issue: 12,
      yes: true,
      expect: TOKEN,
    });
    expect(posts[0]?.payload.drop_steps).toBe(dropSteps);
  },
);

test("a token that changes while the view is open blocks the confirm", async () => {
  const { rerender } = render(view(drops()));
  await open();
  const name = confirmButton().textContent ?? "";
  rerender(view(drops({ token: "ffffffffffff" })));
  const after = screen.queryByRole("button", { name });
  if (after) {
    expect(after).toBeDisabled();
    await userEvent.click(after);
  }
  expect(posts).toHaveLength(0);
});

test("Escape closes the confirm view and returns focus to Put away", async () => {
  render(view(drops()));
  await open();
  fireEvent.keyDown(button("Cancel"), { key: "Escape" });
  expect(screen.queryByRole("button", { name: "Cancel" })).toBeNull();
  expect(pageText()).not.toContain("Which store should hold it?");
  expect(button("Put away")).toHaveFocus();
  expect(posts).toHaveLength(0);
});
