import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import {
  qk,
  useInvalidateSnapshot,
  useLiveSnapshot,
  useReceipt,
  useSaveViews,
  useSnapshot,
  useViews,
} from "./queries";
import { PLAIN_DEFAULT } from "./windowView";

const snapshot = {
  repos: ["alpha"],
  view: { repos: {} },
  flows: {},
  needs: { top: [], rest: {} },
  counts: {},
};
const receipt = { command: "cmd1", issue: 12, ok: true, cards: [] };

const fetchMock = vi.fn();
let receiptFailures = 0;
let client: QueryClient;

function calls(path: string): number {
  return fetchMock.mock.calls.filter((c) => String(c[0]).startsWith(path))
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
  receiptFailures = 0;
  fetchMock.mockReset();
  fetchMock.mockImplementation(async (url: unknown) => {
    if (String(url).startsWith("/api/receipt") && receiptFailures > 0) {
      receiptFailures -= 1;
      return new Response("{}", { status: 404 });
    }
    const body = String(url) === "/api/snapshot" ? snapshot : receipt;
    return new Response(JSON.stringify(body), { status: 200 });
  });
  vi.stubGlobal("fetch", fetchMock);
});

afterEach(() => {
  client.clear();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

test("each qk builder returns its key tuple", () => {
  const cases: [readonly unknown[], unknown[]][] = [
    [qk.snapshot, ["snapshot"]],
    [qk.flow("r", "f"), ["flow", "r", "f"]],
    [qk.flowPrefix("r"), ["flow", "r"]],
    [qk.receipt("r", "i"), ["receipt", "r", "i"]],
    [qk.command("r", "i"), ["command", "r", "i"]],
    [qk.checkQueue, ["check-queue"]],
    [qk.checkLimits, ["check-limits"]],
    [qk.timeline("r", "f"), ["timeline", "r", "f"]],
    [qk.holdPreview("r", "ticket", 3), ["hold-preview", "r", "ticket", 3]],
    [qk.mergeRecap("r", "f"), ["merge-recap", "r", "f"]],
    [qk.ref("r", "t", 3), ["ref", "r", "t", 3]],
    [qk.flowLog("r", "f", "n"), ["flow-log", "r", "f", "n"]],
    [qk.heldStop("r", 3), ["held-stop", "r", 3]],
    [qk.disk("r"), ["disk", "r"]],
    [qk.precedents("r"), ["precedents", "r"]],
  ];
  for (const [actual, expected] of cases) expect(actual).toEqual(expected);
});

test("useSnapshot stores its data under the snapshot key", async () => {
  renderHook(() => useSnapshot(), { wrapper });
  await flush();
  expect(client.getQueryData(["snapshot"])).toEqual(snapshot);
});

test("useInvalidateSnapshot is stable and resolves after the refetch", async () => {
  const { result, rerender } = renderHook(
    () => ({ snap: useSnapshot(), invalidate: useInvalidateSnapshot() }),
    { wrapper },
  );
  await flush();
  const first = result.current.invalidate;
  rerender();
  expect(result.current.invalidate).toBe(first);

  // Hold the refetch open, so an early resolve shows.
  let release = () => {};
  fetchMock.mockImplementationOnce(
    () =>
      new Promise<Response>((resolve) => {
        release = () => resolve(new Response(JSON.stringify(snapshot)));
      }),
  );
  let done = false;
  act(() => {
    void result.current.invalidate().then(() => {
      done = true;
    });
  });
  await flush();
  expect(calls("/api/snapshot")).toBe(2);
  expect(done).toBe(false);
  release();
  await flush();
  expect(done).toBe(true);
});

test.each([
  ["useSnapshot alone", [useSnapshot], 1],
  ["useLiveSnapshot alone", [useLiveSnapshot], 3],
  ["both", [useSnapshot, useLiveSnapshot], 3],
])("requests in 11 s with %s", async (_name, hooks, expected) => {
  for (const hook of hooks) renderHook(() => hook(), { wrapper });
  await flush(11_000);
  expect(calls("/api/snapshot")).toBe(expected);
});

test.each([
  ["a null id", null, true],
  ["enabled false", "cmd1", false],
])("useReceipt makes no request for %s", async (_name, id, enabled) => {
  renderHook(() => useReceipt("alpha", id, { enabled, pollUntilData: true }), {
    wrapper,
  });
  await flush(5000);
  expect(calls("/api/receipt")).toBe(0);
});

test("useReceipt with pollUntilData repeats until data arrives, then stops", async () => {
  receiptFailures = 2;
  const { result } = renderHook(
    () => useReceipt("alpha", "cmd1", { enabled: true, pollUntilData: true }),
    { wrapper },
  );
  await flush(10_000);
  expect(result.current.data).toEqual(receipt);
  expect(calls("/api/receipt")).toBe(3);
});

test("useReceipt without pollUntilData requests once", async () => {
  receiptFailures = 1;
  renderHook(
    () => useReceipt("alpha", "cmd1", { enabled: true, pollUntilData: false }),
    { wrapper },
  );
  await flush(10_000);
  expect(calls("/api/receipt")).toBe(1);
});

test("filters asked for while a save was under way do not replace its reply", async () => {
  const old = { state: "ok", filters: [PLAIN_DEFAULT] };
  const added = { ...PLAIN_DEFAULT, id: "f-00000001", name: "New" };
  let reply = (_: Response) => {};
  let lateRead = (_: Response) => {};
  let reads = 0;
  fetchMock.mockImplementation((_url: string, init?: RequestInit) => {
    if (init?.method === "POST")
      return new Promise<Response>((resolve) => {
        reply = resolve;
      });
    reads += 1;
    if (reads === 1) return Promise.resolve(Response.json(old));
    return new Promise<Response>((resolve) => {
      lateRead = resolve;
    });
  });
  const { result } = renderHook(
    () => ({ views: useViews(), save: useSaveViews() }),
    { wrapper },
  );
  await flush();
  const names = () => result.current.views.data?.filters.map((f) => f.name);
  expect(names()).toEqual(["Default"]);
  act(() => result.current.save.mutate({ body: { op: "create", ...added } }));
  await flush();
  act(() => void client.refetchQueries({ queryKey: qk.views }));
  await flush();
  expect(reads).toBe(2);
  reply(Response.json({ state: "ok", filters: [PLAIN_DEFAULT, added] }));
  await flush();
  expect(names()).toEqual(["Default", "New"]);
  lateRead(Response.json(old));
  await flush();
  expect(names()).toEqual(["Default", "New"]);
});
