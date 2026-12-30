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
  await userEvent.click(within(card).getByRole("button", { name: "Custom…" }));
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

test("T18: while another card action is held, the picker sends no colour POST", async () => {
  const { alpha, posts, answer } = await show();

  // Set a custom colour on alpha and let it finish, so the card is idle again.
  await saveHex(alpha, "alpha", "#123456");
  await waitFor(() => expect(posts).toHaveLength(1));
  answer(200, {});
  const save = screen.getByRole("button", { name: "Save path for alpha" });
  await waitFor(() => expect(save).toBeEnabled());

  // Hold a Save path POST in flight, then try every colour path.
  await userEvent.click(save);
  await waitFor(() => expect(posts).toHaveLength(2));
  await waitFor(() =>
    expect(
      within(alpha).getByRole("button", { name: "No colour" }),
    ).toBeDisabled(),
  );
  expect(within(alpha).getByRole("button", { name: "Apply" })).toBeDisabled();

  const input = within(alpha).getByRole("textbox", {
    name: "Hex colour for alpha",
  });
  await userEvent.clear(input);
  await userEvent.type(input, "#654321{Enter}");
  await userEvent.click(within(alpha).getByRole("radio", { name: "red" }));
  await userEvent.click(
    within(alpha).getByRole("button", { name: "No colour" }),
  );

  // Only the held Save path POST was sent; no colour POST went out.
  expect(posts).toHaveLength(2);
  expect(posts.filter((p) => "color" in (p as object))).toHaveLength(1);

  answer(200, {});
});

test("T18: a held colour save disables only that card, and its failure shows one alert there", async () => {
  const { alpha, posts, answer } = await show();
  const save = screen.getByRole("button", { name: "Save path for alpha" });
  const saveBeta = screen.getByRole("button", { name: "Save path for beta" });
  expect(save).toBeEnabled();

  await saveHex(alpha, "alpha", "#123456");
  await waitFor(() => expect(posts).toHaveLength(1));
  await waitFor(() => expect(save).toBeDisabled());
  expect(saveBeta).toBeEnabled();

  answer(400, { error: "bad colour" });
  await waitFor(() => expect(save).toBeEnabled());
  const alerts = await within(alpha).findAllByRole("alert");
  expect(alerts).toHaveLength(1);
  expect(alerts[0]).toHaveTextContent("bad colour");
  expect(screen.getAllByRole("alert")).toHaveLength(1);
});
