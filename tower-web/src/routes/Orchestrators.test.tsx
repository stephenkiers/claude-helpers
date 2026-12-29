import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import type { Snapshot } from "../types";
import { Orchestrators } from "./Orchestrators";

function orch(over: Record<string, unknown> = {}) {
  return {
    alive: false,
    last_tick: null,
    last_error: null,
    repo_root: "/r/alpha",
    suggested_root: null,
    root_exists: true,
    controllable: true,
    ...over,
  };
}

function flow(issue: number, status: string) {
  return {
    name: `${issue}-a`,
    repo: "alpha",
    issue,
    title: "t",
    stage: "plan",
    status,
  };
}

function snap(over: Record<string, unknown> = {}): Snapshot {
  return {
    repos: ["alpha", "beta"],
    view: { repos: { beta: { shown: false } } },
    flows: {
      alpha: [
        flow(1, "running"),
        flow(2, "done"),
        flow(3, "waiting_human"),
        flow(4, "stopped"),
      ],
    },
    needs: { top: [], rest: {} },
    counts: {},
    paused: {},
    orchestrators: {
      alpha: orch({ alive: true }),
      beta: orch({ repo_root: null }),
    },
    commands: {
      alpha: [
        { id: "c1", kind: "pause", status: "pending" },
        { id: "c2", kind: "pause", status: "ok" },
        { id: "c3", kind: "pause", status: "running" },
      ],
    },
    ...over,
  } as unknown as Snapshot;
}

function reply(body: unknown, status = 200) {
  return {
    ok: status < 400,
    status,
    statusText: "x",
    json: async () => body,
  };
}

const fetchMock = vi.fn();
let current: Snapshot;
let postResult: { body: unknown; status: number };

function posts(url: string): Record<string, unknown>[] {
  return fetchMock.mock.calls
    .filter((c) => String(c[0]) === url)
    .map((c) => JSON.parse(String((c[1] as RequestInit).body)));
}

async function show(s: Snapshot) {
  current = s;
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  render(
    <QueryClientProvider client={client}>
      <Orchestrators />
    </QueryClientProvider>,
  );
  await screen.findByTestId("orchestrator-card-alpha");
}

beforeEach(() => {
  postResult = { body: { ok: true }, status: 200 };
  fetchMock.mockReset();
  fetchMock.mockImplementation(async (url: string, init?: RequestInit) => {
    if (String(url) === "/api/snapshot") return reply(current);
    if (init?.method === "POST")
      return reply(postResult.body, postResult.status);
    return reply({});
  });
  vi.stubGlobal("fetch", fetchMock);
});

afterEach(() => {
  vi.unstubAllGlobals();
});

test("renders a card per repo, hidden ones included, with ids matching the repo", async () => {
  await show(snap());
  for (const repo of ["alpha", "beta"]) {
    expect(screen.getByTestId(`orchestrator-card-${repo}`).id).toBe(repo);
  }
  expect(screen.getByRole("heading", { name: "Orchestrators" })).toBeTruthy();
  expect(screen.getByRole("button", { name: "Show beta" })).toBeTruthy();
  expect(screen.getByRole("button", { name: "Hide alpha" })).toBeTruthy();
});

test("state labels and counts", async () => {
  await show(
    snap({
      orchestrators: {
        alpha: orch({ alive: true }),
        beta: orch({ last_error: "boom" }),
      },
      paused: { alpha: true },
    }),
  );
  expect(screen.getByTestId("orchestrator-state-alpha").textContent).toBe(
    "running",
  );
  expect(screen.getByTestId("orchestrator-state-beta").textContent).toBe(
    "errored",
  );
  expect(screen.getByText("Last tick error (may be old): boom")).toBeTruthy();
  expect(screen.getByText("paused")).toBeTruthy();
  expect(screen.getByTestId("orchestrator-counts-alpha").textContent).toBe(
    "2 live flows, 2 open commands",
  );
  expect(screen.getByTestId("orchestrator-counts-beta").textContent).toBe(
    "0 live flows, 0 open commands",
  );
});

test("a stopped repo with no error is stopped", async () => {
  await show(snap());
  expect(screen.getByTestId("orchestrator-state-beta").textContent).toBe(
    "stopped",
  );
});

test("warns when the directory does not exist", async () => {
  await show(
    snap({
      orchestrators: { alpha: orch({ root_exists: false }), beta: orch() },
    }),
  );
  expect(screen.getAllByText("Directory does not exist")).toHaveLength(1);
});

test("path editing is disabled while running and enabled when stopped", async () => {
  await show(snap());
  const alive = screen.getByLabelText(
    "Checkout path for alpha",
  ) as HTMLInputElement;
  expect(alive.disabled).toBe(true);
  expect(
    screen.getByText("Stop the orchestrator first to change its path"),
  ).toBeTruthy();
  expect(
    (
      screen.getByRole("button", {
        name: "Save path for alpha",
      }) as HTMLButtonElement
    ).disabled,
  ).toBe(true);
  const stopped = screen.getByLabelText(
    "Checkout path for beta",
  ) as HTMLInputElement;
  expect(stopped.disabled).toBe(false);
});

test("Save posts /api/repo with the edited path and shows a server error", async () => {
  await show(snap());
  postResult = {
    body: { error: "repo_root is not a directory: /nope" },
    status: 400,
  };
  fireEvent.change(screen.getByLabelText("Checkout path for beta"), {
    target: { value: "/nope" },
  });
  fireEvent.click(screen.getByRole("button", { name: "Save path for beta" }));
  await waitFor(() =>
    expect(posts("/api/repo")).toEqual([{ repo: "beta", repo_root: "/nope" }]),
  );
  expect((await screen.findByRole("alert")).textContent).toContain(
    "is not a directory",
  );
});

test("Add repo validates, posts, shows a server 400 and clears on success", async () => {
  await show(snap());
  fireEvent.click(screen.getByRole("button", { name: "Add repo" }));
  expect((await screen.findByRole("alert")).textContent).toContain("required");
  expect(posts("/api/repo")).toEqual([]);
  fireEvent.change(screen.getByLabelText("Repo name"), {
    target: { value: "gamma" },
  });
  fireEvent.change(screen.getByLabelText("Checkout path"), {
    target: { value: "/g" },
  });
  postResult = { body: { error: "invalid repo" }, status: 400 };
  fireEvent.click(screen.getByRole("button", { name: "Add repo" }));
  await screen.findByText("invalid repo");
  expect(posts("/api/repo")).toEqual([{ repo: "gamma", repo_root: "/g" }]);
  postResult = { body: { ok: true }, status: 200 };
  fireEvent.click(screen.getByRole("button", { name: "Add repo" }));
  await waitFor(() =>
    expect((screen.getByLabelText("Repo name") as HTMLInputElement).value).toBe(
      "",
    ),
  );
});

test("Stop calls /api/orchestrator; Start is disabled without a saved path", async () => {
  await show(snap());
  fireEvent.click(
    screen.getByRole("button", { name: "Stop orchestrator for alpha" }),
  );
  await waitFor(() =>
    expect(posts("/api/orchestrator")).toContainEqual({
      repo: "alpha",
      action: "stop",
    }),
  );
  expect(
    (
      screen.getByRole("button", {
        name: "Start orchestrator for beta",
      }) as HTMLButtonElement
    ).disabled,
  ).toBe(true);
});

test("Start posts for a stopped repo with a saved path", async () => {
  await show(
    snap({ orchestrators: { alpha: orch(), beta: orch({ repo_root: null }) } }),
  );
  fireEvent.click(
    screen.getByRole("button", { name: "Start orchestrator for alpha" }),
  );
  await waitFor(() =>
    expect(posts("/api/orchestrator")).toEqual([
      { repo: "alpha", action: "start" },
    ]),
  );
});

test("Pause is disabled when not alive and posts a pause command when alive", async () => {
  await show(snap());
  expect(
    (
      screen.getByRole("button", {
        name: "Pause launches for beta",
      }) as HTMLButtonElement
    ).disabled,
  ).toBe(true);
  fireEvent.click(
    screen.getByRole("button", { name: "Pause launches for alpha" }),
  );
  await waitFor(() =>
    expect(posts("/api/command")).toEqual([
      { repo: "alpha", kind: "pause", payload: { paused: true } },
    ]),
  );
});

// What Show does to the address is tested with the whole app in windowView.app.test.tsx.
test("Show sends nothing: it changes this window only", async () => {
  await show(snap());
  fireEvent.click(screen.getByRole("button", { name: "Show beta" }));
  await act(async () => {});
  expect(
    fetchMock.mock.calls.filter(
      (c) => (c[1] as RequestInit | undefined)?.method === "POST",
    ),
  ).toEqual([]);
});

test("banner with the restart command when not controllable", async () => {
  await show(
    snap({
      orchestrators: {
        alpha: orch({ controllable: false }),
        beta: orch({
          controllable: false,
          repo_root: null,
          suggested_root: "/s/beta",
        }),
      },
    }),
  );
  const banner = screen.getByTestId("not-controllable-banner");
  expect(banner.textContent).toContain(
    "python3 -m scripts.tower up --live --repo alpha --repo-root /r/alpha",
  );
  expect(banner.textContent).toContain("--repo beta --repo-root /s/beta");
  expect(banner.textContent).toContain("claude-helpers checkout");
});

test("no banner when controllable", async () => {
  await show(snap());
  expect(screen.queryByTestId("not-controllable-banner")).toBeNull();
});

// Test 39: Color radiogroup on orchestrators
test("repo card has radiogroup with 8 color radios and no colour option", async () => {
  await show(snap());
  const alphaPicker = screen.getByRole("radiogroup", {
    name: /Colour for alpha/i,
  });
  expect(alphaPicker).toBeInTheDocument();
  const radios = within(alphaPicker).getAllByRole("radio");
  expect(radios).toHaveLength(8); // the plan's 8 swatches; "No colour" is a separate control
  expect(
    screen.getAllByRole("button", { name: "No colour" }).length,
  ).toBeGreaterThan(0);
});

test("choosing yellow posts color parameter", async () => {
  postResult = { body: {}, status: 200 };
  await show(snap());
  const alphaPicker = screen.getByRole("radiogroup", {
    name: /Colour for alpha/i,
  });
  const yellowRadio = within(alphaPicker).getByRole("radio", {
    name: /yellow/,
  });
  fireEvent.click(yellowRadio);
  await waitFor(() => {
    expect(posts("/api/view")).toContainEqual({
      repo: "alpha",
      color: "yellow",
    });
  });
  expect(posts("/api/view")[0]).not.toHaveProperty("shown");
});

test("400 response shows inline error on color picker", async () => {
  postResult = { body: { error: "bad color" }, status: 400 };
  await show(snap());
  const alphaPicker = screen.getByRole("radiogroup", {
    name: /Colour for alpha/i,
  });
  const redRadio = within(alphaPicker).getByRole("radio", { name: /red/ });
  fireEvent.click(redRadio);
  // The error renders inline in the same repo card, just below the picker.
  const repoCard = alphaPicker.closest("section") as HTMLElement;
  await waitFor(() => {
    expect(within(repoCard).getByRole("alert")).toHaveTextContent(/bad color/);
  });
});

test("No colour posts color null with no shown key", async () => {
  await show(
    snap({ repo_meta: { alpha: { color: "blue", issue_url_base: null } } }),
  );
  const repoCard = screen.getByTestId("orchestrator-card-alpha");
  fireEvent.click(within(repoCard).getByRole("button", { name: "No colour" }));
  await waitFor(() => {
    expect(posts("/api/view")).toEqual([{ repo: "alpha", color: null }]);
  });
});

test("an arrow key picks and focuses the next swatch, and aria-checked follows the pick", async () => {
  await show(
    snap({ repo_meta: { alpha: { color: "red", issue_url_base: null } } }),
  );
  let release: (v: unknown) => void = () => {};
  const held = new Promise((resolve) => {
    release = resolve;
  });
  fetchMock.mockImplementation(async (url: string, init?: RequestInit) => {
    if (String(url) === "/api/snapshot") return reply(current);
    if (init?.method === "POST") return held;
    return reply({});
  });
  const alphaPicker = screen.getByRole("radiogroup", {
    name: /Colour for alpha/i,
  });
  const red = within(alphaPicker).getByRole("radio", { name: "red" });
  const orange = within(alphaPicker).getByRole("radio", { name: "orange" });
  expect(red).toHaveAttribute("aria-checked", "true");
  fireEvent.keyDown(red, { key: "ArrowRight" });
  await waitFor(() => {
    expect(posts("/api/view")).toEqual([{ repo: "alpha", color: "orange" }]);
  });
  await waitFor(() => {
    expect(orange).toHaveFocus();
  });
  // The POST is held open: the picker shows the pending orange, and the server's red still has the check mark.
  expect(orange).toHaveAttribute("aria-checked", "true");
  expect(red).toHaveAttribute("aria-checked", "false");
  expect(red).toHaveTextContent("✓");
  // Let the server store the pick, then release the POST.
  current = snap({
    repo_meta: { alpha: { color: "orange", issue_url_base: null } },
  });
  release(reply({}));
  await waitFor(() => {
    expect(orange).toHaveTextContent("✓");
  });
  expect(orange).toHaveAttribute("aria-checked", "true");
  expect(red).toHaveAttribute("aria-checked", "false");
  expect(red).not.toHaveTextContent("✓");
});

test("a second pick while a colour POST is in flight sends nothing", async () => {
  let release: (v: unknown) => void = () => {};
  await show(snap());
  fetchMock.mockImplementation(async (url: string, init?: RequestInit) => {
    if (String(url) === "/api/snapshot") return reply(current);
    if (init?.method === "POST")
      return new Promise((resolve) => {
        release = resolve;
      });
    return reply({});
  });
  const alphaPicker = screen.getByRole("radiogroup", {
    name: /Colour for alpha/i,
  });
  fireEvent.click(within(alphaPicker).getByRole("radio", { name: "green" }));
  await waitFor(() => {
    expect(posts("/api/view")).toHaveLength(1);
  });
  fireEvent.click(within(alphaPicker).getByRole("radio", { name: "blue" }));
  fireEvent.keyDown(within(alphaPicker).getByRole("radio", { name: "green" }), {
    key: "ArrowRight",
  });
  // Give an ignored pick's fetch time to start before asserting it never did.
  await new Promise((r) => setTimeout(r, 20));
  expect(posts("/api/view")).toEqual([{ repo: "alpha", color: "green" }]);
  release(reply({}));
});

test("Remove is only enabled for an idle repo and posts after a confirm", async () => {
  await show(snap());
  const button = (name: string) =>
    screen.getByRole("button", { name }) as HTMLButtonElement;
  expect(button("Remove alpha").disabled).toBe(true);
  fireEvent.click(button("Remove beta"));
  expect(posts("/api/repo/remove")).toEqual([]);
  postResult = {
    body: { ok: true, moved_to: "/x/_removed/beta" },
    status: 200,
  };
  fireEvent.click(button("Confirm removing beta"));
  await screen.findByText("Removed beta. Its files are in /x/_removed/beta");
  expect(posts("/api/repo/remove")).toEqual([{ repo: "beta" }]);
});

test("the removed message still shows when the snapshot refetched after removal drops the repo", async () => {
  await show(snap());
  const withoutBeta = snap({ repos: ["alpha"] });
  // The server moves the files aside and the next snapshot no longer lists beta,
  // so the beta Card unmounts before the POST's promise settles.
  fetchMock.mockImplementation(async (url: string, init?: RequestInit) => {
    if (String(url) === "/api/snapshot") return reply(current);
    if (init?.method === "POST" && String(url) === "/api/repo/remove") {
      current = withoutBeta;
      return reply({ ok: true, moved_to: "/x/_removed/beta" });
    }
    if (init?.method === "POST")
      return reply(postResult.body, postResult.status);
    return reply({});
  });
  fireEvent.click(screen.getByRole("button", { name: "Remove beta" }));
  fireEvent.click(
    screen.getByRole("button", { name: "Confirm removing beta" }),
  );
  await screen.findByText("Removed beta. Its files are in /x/_removed/beta");
  expect(screen.queryByTestId("orchestrator-card-beta")).toBeNull();
  expect(posts("/api/repo/remove")).toEqual([{ repo: "beta" }]);
});
