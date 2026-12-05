import { captureToken, TOKEN_KEY } from "./api";

// `python3 -m scripts.tower up` prints http://127.0.0.1:<port>/#<token> (a bare fragment, fixed by the CLI's tests).
test("captureToken accepts the bare-fragment token that tower up prints", () => {
  sessionStorage.clear();
  window.location.hash = "#abc-XYZ_9";
  captureToken();
  expect(sessionStorage.getItem(TOKEN_KEY)).toBe("abc-XYZ_9");
  expect(window.location.hash).toBe("");
});

test("captureToken ignores a fragment that is not a token", () => {
  sessionStorage.setItem(TOKEN_KEY, "keep");
  window.location.hash = "#not a token";
  captureToken();
  expect(sessionStorage.getItem(TOKEN_KEY)).toBe("keep");
});
