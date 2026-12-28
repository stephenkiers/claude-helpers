import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { ApiError, captureToken, getSnapshot, TOKEN_KEY } from "./api";

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

const fetchMock = vi.fn();

beforeEach(() => {
  fetchMock.mockReset();
  fetchMock.mockImplementation(async () => jsonResponse({}));
  vi.stubGlobal("fetch", fetchMock);
  localStorage.clear();
  sessionStorage.clear();
  window.history.replaceState(null, "", "/");
});

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

function open(url: string): void {
  window.history.replaceState(null, "", url);
  captureToken();
}

async function sentToken(): Promise<string | null> {
  await getSnapshot();
  const init = fetchMock.mock.calls.at(-1)?.[1] as RequestInit;
  return new Headers(init.headers).get("X-Tower-Token");
}

test.each([
  "/#tok-new_1",
  "/#token=tok-new_1",
  "/orchestrators#token=tok-new_1",
])(
  "captureToken on %s saves the token in localStorage and clears the fragment",
  (url) => {
    open(url);
    expect(localStorage.getItem(TOKEN_KEY)).toBe("tok-new_1");
    expect(window.location.hash).toBe("");
  },
);

test("a later load in a new tab still sends the saved token", async () => {
  open("/#tok-saved");
  sessionStorage.clear();
  captureToken();
  expect(await sentToken()).toBe("tok-saved");
});

test("a token held only in sessionStorage is sent", async () => {
  sessionStorage.setItem(TOKEN_KEY, "tok-session");
  expect(await sentToken()).toBe("tok-session");
});

test("the localStorage token wins over the sessionStorage one", async () => {
  localStorage.setItem(TOKEN_KEY, "tok-local");
  sessionStorage.setItem(TOKEN_KEY, "tok-session");
  expect(await sentToken()).toBe("tok-local");
});

test("a newly captured token replaces the old saved one", async () => {
  localStorage.setItem(TOKEN_KEY, "tok-old");
  open("/#tok-new");
  expect(localStorage.getItem(TOKEN_KEY)).toBe("tok-new");
  expect(await sentToken()).toBe("tok-new");
});

test("a wrong saved token is sent and the 401 is reported as an ApiError", async () => {
  const message = "missing or wrong X-Tower-Token";
  localStorage.setItem(TOKEN_KEY, "tok-wrong");
  fetchMock.mockImplementation(async (_url: string, init: RequestInit) =>
    new Headers(init.headers).get("X-Tower-Token") === "tok-right"
      ? jsonResponse({})
      : jsonResponse({ error: message }, 401),
  );

  const err = await getSnapshot().catch((e: unknown) => e);

  expect(err).toBeInstanceOf(ApiError);
  expect(err).toMatchObject({ status: 401, message });
  const init = fetchMock.mock.calls.at(-1)?.[1] as RequestInit;
  expect(new Headers(init.headers).get("X-Tower-Token")).toBe("tok-wrong");
});

test("a page anchor off the root path is not taken as a token", () => {
  localStorage.setItem(TOKEN_KEY, "tok-good");
  open("/orchestrators#alpha");
  expect(localStorage.getItem(TOKEN_KEY)).toBe("tok-good");
  expect(window.location.hash).toBe("#alpha");
});

test("when localStorage cannot be written the new token is still used", async () => {
  localStorage.setItem(TOKEN_KEY, "tok-old");
  const setItem = Storage.prototype.setItem;
  vi.spyOn(Storage.prototype, "setItem").mockImplementation(function (
    this: Storage,
    key: string,
    value: string,
  ) {
    if (this === localStorage)
      throw new DOMException("full", "QuotaExceededError");
    setItem.call(this, key, value);
  });

  expect(() => open("/#tok-new")).not.toThrow();
  expect(window.location.hash).toBe("");
  expect(await sentToken()).toBe("tok-new");
});
