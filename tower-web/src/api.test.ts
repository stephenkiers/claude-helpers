// Assumed interface (the implementer writes api.ts and types.ts to match; this file cannot be edited):
//
//   // api.ts, the only module that calls fetch
//   export const TOKEN_KEY: string;                 // the key holding the token in localStorage (and in sessionStorage, the old store)
//   export function captureToken(): void;           // reads "#token=<value>" (or bare "#<value>" on "/") from location.hash,
//                                                   // saves it in localStorage under TOKEN_KEY (replacing any saved token), clears the fragment
//   export class ApiError extends Error { status: number }   // thrown for any non-2xx answer; message is the
//                                                   // server's {"error": "..."} text when present
//   export function getSnapshot(): Promise<Snapshot>                                 // GET  /api/snapshot
//   export function postCommand(repo: string, kind: CommandKind,
//                               payload: Record<string, unknown>): Promise<{ id: string }>
//                                                   // POST /api/command, JSON body {repo, kind, payload}
//   export function getReceipt(repo: string, id: string): Promise<Receipt>           // GET  /api/receipt?repo=&id=
//   export function setRepoShown(repo: string, shown: boolean): Promise<unknown>     // POST /api/view {repo, shown}
//
//   Every request is made with fetch(url, init), url a relative string ("/api/..."), carries the header
//   X-Tower-Token read at call time from localStorage, then sessionStorage, and POSTs also send Content-Type: application/json.
//
//   // types.ts (shapes mirror scripts/tower/server.py)
//   type CommandKind = "reply" | "answer_option" | "merge" | "resume" | "add" | "set_priority" | "pause"
//                    | "retire_precedent";
//   interface Receipt { command: string; issue: number;
//                       cards: { card: string; question: string; before: string; after: string;
//                                answer: string | null }[] }
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import {
  ApiError,
  captureToken,
  getReceipt,
  getSnapshot,
  postCommand,
  setRepoShown,
  TOKEN_KEY,
} from "./api";

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

const fetchMock = vi.fn();

beforeEach(() => {
  fetchMock.mockReset();
  vi.stubGlobal("fetch", fetchMock);
  localStorage.clear();
  sessionStorage.clear();
  localStorage.setItem(TOKEN_KEY, "tok-123");
});

afterEach(() => {
  vi.unstubAllGlobals();
  window.location.hash = "";
});

function lastCall(): { url: string; init: RequestInit; headers: Headers } {
  const call = fetchMock.mock.calls.at(-1);
  if (!call) throw new Error("fetch was not called");
  const init = (call[1] ?? {}) as RequestInit;
  return { url: String(call[0]), init, headers: new Headers(init.headers) };
}

test("captureToken stores the fragment token in localStorage and clears the fragment", () => {
  localStorage.clear();
  window.location.hash = "#token=abc-XYZ_9";
  captureToken();
  expect(localStorage.getItem(TOKEN_KEY)).toBe("abc-XYZ_9");
  expect(window.location.hash).toBe("");
});

test("captureToken keeps an existing token when the fragment has none", () => {
  window.location.hash = "";
  captureToken();
  expect(localStorage.getItem(TOKEN_KEY)).toBe("tok-123");
});

test("getSnapshot sends GET /api/snapshot with the X-Tower-Token header", async () => {
  const snap = {
    repos: ["alpha"],
    view: { repos: {} },
    flows: {},
    needs: { top: [], rest: {} },
    counts: {},
  };
  fetchMock.mockResolvedValue(jsonResponse(snap));
  const got = await getSnapshot();
  const { url, init, headers } = lastCall();
  expect(url).toBe("/api/snapshot");
  expect((init.method ?? "GET").toUpperCase()).toBe("GET");
  expect(headers.get("X-Tower-Token")).toBe("tok-123");
  expect(got.repos).toEqual(["alpha"]);
});

test("the token is read from localStorage at call time, not cached at import", async () => {
  fetchMock.mockResolvedValue(jsonResponse({}));
  localStorage.setItem(TOKEN_KEY, "rotated");
  await getSnapshot();
  expect(lastCall().headers.get("X-Tower-Token")).toBe("rotated");
});

test("postCommand POSTs {repo, kind, payload} as JSON with the token and returns the id", async () => {
  fetchMock.mockResolvedValue(jsonResponse({ id: "abc123" }));
  const got = await postCommand("alpha", "reply", {
    issue: 12,
    text: "go with option b",
  });
  const { url, init, headers } = lastCall();
  expect(url).toBe("/api/command");
  expect(init.method).toBe("POST");
  expect(headers.get("X-Tower-Token")).toBe("tok-123");
  expect(headers.get("Content-Type")).toMatch(/application\/json/);
  expect(JSON.parse(String(init.body))).toEqual({
    repo: "alpha",
    kind: "reply",
    payload: { issue: 12, text: "go with option b" },
  });
  expect(got).toEqual({ id: "abc123" });
});

test("getReceipt requests /api/receipt with the repo and id as query parameters", async () => {
  const receipt = { command: "abc123", issue: 12, cards: [] };
  fetchMock.mockResolvedValue(jsonResponse(receipt));
  const got = await getReceipt("alpha", "abc123");
  const url = new URL(lastCall().url, "http://127.0.0.1");
  expect(url.pathname).toBe("/api/receipt");
  expect(url.searchParams.get("repo")).toBe("alpha");
  expect(url.searchParams.get("id")).toBe("abc123");
  expect(lastCall().headers.get("X-Tower-Token")).toBe("tok-123");
  expect(got).toEqual(receipt);
});

test("setRepoShown POSTs {repo, shown} to /api/view", async () => {
  fetchMock.mockResolvedValue(
    jsonResponse({ ok: true, view: { repos: { alpha: { shown: false } } } }),
  );
  await setRepoShown("alpha", false);
  const { url, init, headers } = lastCall();
  expect(url).toBe("/api/view");
  expect(init.method).toBe("POST");
  expect(headers.get("X-Tower-Token")).toBe("tok-123");
  expect(JSON.parse(String(init.body))).toEqual({
    repo: "alpha",
    shown: false,
  });
});

test("a non-2xx answer throws ApiError carrying the status and the server's message", async () => {
  fetchMock.mockResolvedValue(
    jsonResponse({ error: "missing or wrong X-Tower-Token" }, 401),
  );
  const err = await getSnapshot().then(
    () => null,
    (e: unknown) => e,
  );
  expect(err).toBeInstanceOf(ApiError);
  expect((err as ApiError).status).toBe(401);
  expect((err as ApiError).message).toContain("wrong X-Tower-Token");
});

test("a receipt that is not written yet (404) rejects with ApiError status 404", async () => {
  fetchMock.mockResolvedValue(jsonResponse({ error: "no such receipt" }, 404));
  const err = await getReceipt("alpha", "abc123").then(
    () => null,
    (e: unknown) => e,
  );
  expect(err).toBeInstanceOf(ApiError);
  expect((err as ApiError).status).toBe(404);
});
