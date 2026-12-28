import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, test, vi } from "vitest";
import type { Snapshot } from "../types";
import { Orchestrators } from "./Orchestrators";

afterEach(() => vi.unstubAllGlobals());

const orch = {
  alive: false,
  last_tick: null,
  last_error: null,
  repo_root: "/r/alpha",
  suggested_root: null,
  root_exists: true,
  controllable: true,
};

const snapshot = {
  repos: ["alpha", "beta"],
  view: { repos: { beta: { shown: false } } },
  flows: {},
  needs: { top: [], rest: {} },
  counts: {},
  paused: {},
  orchestrators: { alpha: orch, beta: orch },
  commands: {},
} as unknown as Snapshot;

const reply = (status: number, body: unknown) => ({
  ok: status < 400,
  status,
  statusText: "",
  json: async () => body,
});

/** Render the page. Every POST is recorded and stays open until `answer` is called. */
async function show() {
  const posts: unknown[] = [];
  const open: ((res: unknown) => void)[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (_url: string, init?: RequestInit) => {
      if (init?.method !== "POST") return reply(200, snapshot);
      posts.push(JSON.parse(String(init.body)));
      return new Promise((resolve) => open.push(resolve));
    }),
  );
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  render(
    <QueryClientProvider client={client}>
      <Orchestrators />
    </QueryClientProvider>,
  );
  const alpha = await screen.findByTestId("orchestrator-card-alpha");
  const answer = (status: number, body: unknown) =>
    open.shift()?.(reply(status, body));
  return { alpha, posts, answer };
}

async function saveHex(card: HTMLElement, repo: string, hex: string) {
  await userEvent.click(
    within(card).getByRole("button", { name: "Custom…" }),
  );
  const input = within(card).getByRole("textbox", {
    name: `Hex colour for ${repo}`,
  });
  await userEvent.clear(input);
  await userEvent.type(input, `${hex}{Enter}`);
}

test("T18: each card offers Custom… and saves a hex for its own repo", async () => {
  const { posts, answer } = await show();
  for (const repo of ["alpha", "beta"]) {
    const card = screen.getByTestId(`orchestrator-card-${repo}`);
    await saveHex(card, repo, "#AABBCC");
    await waitFor(() =>
      expect(posts).toContainEqual({ repo, color: "#aabbcc" }),
    );
    answer(200, {});
  }
  expect(posts).toHaveLength(2);
});

test("T18: a held colour save disables only that card, and its failure shows one alert there", async () => {
  const { alpha, posts, answer } = await show();
  const hide = screen.getByRole("button", { name: "Hide alpha" });
  const showBeta = screen.getByRole("button", { name: "Show beta" });
  expect(hide).toBeEnabled();

  await saveHex(alpha, "alpha", "#123456");
  await waitFor(() => expect(posts).toHaveLength(1));
  await waitFor(() => expect(hide).toBeDisabled());
  expect(showBeta).toBeEnabled();

  answer(400, { error: "bad colour" });
  await waitFor(() => expect(hide).toBeEnabled());
  const alerts = await within(alpha).findAllByRole("alert");
  expect(alerts).toHaveLength(1);
  expect(alerts[0]).toHaveTextContent("bad colour");
  expect(screen.getAllByRole("alert")).toHaveLength(1);
});
