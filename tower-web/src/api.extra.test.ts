import { beforeEach, vi } from "vitest";
import { captureToken, registerRepo, TOKEN_KEY } from "./api";

// `python3 -m scripts.tower up` prints http://127.0.0.1:<port>/#<token> (a bare fragment, fixed by the CLI's tests).
beforeEach(() => {
  localStorage.clear();
  sessionStorage.clear();
  window.location.hash = "";
});

test("captureToken accepts the bare-fragment token that tower up prints", () => {
  localStorage.clear();
  window.location.hash = "#abc-XYZ_9";
  captureToken();
  expect(localStorage.getItem(TOKEN_KEY)).toBe("abc-XYZ_9");
  expect(window.location.hash).toBe("");
});

test("captureToken ignores a fragment that is not a token", () => {
  localStorage.setItem(TOKEN_KEY, "keep");
  window.location.hash = "#not a token";
  captureToken();
  expect(localStorage.getItem(TOKEN_KEY)).toBe("keep");
});

test("registerRepo posts {repo, repo_root} to /api/repo and surfaces the server error", async () => {
  const fetchMock = vi.fn();
  vi.stubGlobal("fetch", fetchMock);
  fetchMock.mockResolvedValueOnce(
    new Response(JSON.stringify({ ok: true, repo: "a", repo_root: "/x" })),
  );
  await expect(registerRepo("a", "/x")).resolves.toMatchObject({ ok: true });
  const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
  expect(url).toBe("/api/repo");
  expect(init.method).toBe("POST");
  expect(JSON.parse(String(init.body))).toEqual({ repo: "a", repo_root: "/x" });
  fetchMock.mockResolvedValueOnce(
    new Response(JSON.stringify({ error: "invalid repo" }), { status: 400 }),
  );
  await expect(registerRepo("..", "/x")).rejects.toThrow("invalid repo");
  vi.unstubAllGlobals();
});
