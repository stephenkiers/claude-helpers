import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { usePriorityMutation, useRepoControls } from "./mutations";
import { useSnapshot } from "./queries";

const snapshot = {
  repos: ["alpha"],
  view: { repos: {} },
  flows: {},
  needs: { top: [], rest: {} },
  counts: {},
};

const fetchMock = vi.fn();
let refusal: string | null = null;
let client: QueryClient;

function posts(): [string, unknown][] {
  return fetchMock.mock.calls
    .filter((c) => (c[1] as RequestInit | undefined)?.method === "POST")
    .map((c) => [String(c[0]), JSON.parse(String((c[1] as RequestInit).body))]);
}

function snapshotReads(): number {
  return fetchMock.mock.calls.filter((c) => String(c[0]) === "/api/snapshot")
    .length;
}

function wrapper({ children }: { children: ReactNode }) {
  return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
}

async function flush(ms = 10) {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });
}

beforeEach(() => {
  vi.useFakeTimers();
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  refusal = null;
  fetchMock.mockReset();
  fetchMock.mockImplementation(async (url: unknown, init?: RequestInit) => {
    if (init?.method === "POST") {
      if (refusal !== null) {
        return new Response(JSON.stringify({ error: refusal }), {
          status: 409,
        });
      }
      return new Response(JSON.stringify({ ok: true, id: "cmd1" }));
    }
    if (String(url) === "/api/snapshot") {
      return new Response(JSON.stringify(snapshot));
    }
    // GET /api/command for a command the server does not know yet.
    return new Response("{}", { status: 404 });
  });
  vi.stubGlobal("fetch", fetchMock);
});

afterEach(() => {
  client.clear();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

type Controls = ReturnType<typeof useRepoControls>;

const mutations: [
  string,
  keyof Controls,
  (c: Controls) => void,
  string,
  unknown,
][] = [
  [
    "start with a checkout path",
    "control",
    (c) =>
      c.control.mutate({ repo: "beta", action: "start", root: "/src/beta" }),
    "/api/orchestrator",
    { repo: "beta", action: "start", repo_root: "/src/beta" },
  ],
  [
    "stop",
    "control",
    (c) => c.control.mutate({ repo: "alpha", action: "stop" }),
    "/api/orchestrator",
    { repo: "alpha", action: "stop" },
  ],
  [
    "pause",
    "pause",
    (c) => c.pause.mutate({ repo: "beta", paused: true }),
    "/api/command",
    { repo: "beta", kind: "pause", payload: { paused: true } },
  ],
  [
    "shown",
    "shown",
    (c) => c.shown.mutate({ repo: "alpha", shown: false }),
    "/api/view",
    { repo: "alpha", shown: false },
  ],
  [
    "color",
    "color",
    (c) => c.color.mutate({ repo: "beta", color: "teal" }),
    "/api/view",
    { repo: "beta", color: "teal" },
  ],
  [
    "clearing the color",
    "color",
    (c) => c.color.mutate({ repo: "alpha", color: null }),
    "/api/view",
    { repo: "alpha", color: null },
  ],
  [
    "remove",
    "remove",
    (c) => c.remove.mutate({ repo: "beta" }),
    "/api/repo/remove",
    { repo: "beta" },
  ],
];

async function renderControls() {
  const view = renderHook(
    () => ({ snap: useSnapshot(), controls: useRepoControls() }),
    { wrapper },
  );
  await flush();
  expect(snapshotReads()).toBe(1);
  return view;
}

test.each(mutations)(
  "%s posts its path and body, then refetches the snapshot",
  async (_name, key, send, path, body) => {
    const { result } = await renderControls();
    act(() => send(result.current.controls));
    await flush();
    expect(posts()).toEqual([[path, body]]);
    expect(result.current.controls[key].isSuccess).toBe(true);
    expect(snapshotReads()).toBe(2);
  },
);

test.each(mutations)(
  "a refused %s exposes its error and does not refetch",
  async (_name, key, send) => {
    refusal = "not allowed";
    const { result } = await renderControls();
    act(() => send(result.current.controls));
    await flush();
    expect(result.current.controls[key].error?.message).toBe("not allowed");
    expect(snapshotReads()).toBe(1);
  },
);

test("setPriority posts a set_priority command for the given repo and issue", async () => {
  const { result } = renderHook(() => usePriorityMutation(), { wrapper });
  act(() => result.current.setPriority("alpha", 12, 100));
  await flush();
  expect(posts()).toEqual([
    [
      "/api/command",
      {
        repo: "alpha",
        kind: "set_priority",
        payload: { issue: 12, priority: 100 },
      },
    ],
  ]);
});
