// The window view's pure rules: reading and writing the `repos` address value, and applying it to a snapshot.
import { expect, test } from "vitest";
import { snapshotOf } from "./test-tower";
import {
  applyWindowView,
  formatReposParam,
  parseReposParam,
  withRepos,
} from "./windowView";

test.each([
  [undefined, null],
  ["", []],
  ["alpha,beta", ["alpha", "beta"]],
  [2048, ["2048"]], // the router JSON-parses a repo named 2048
])("parseReposParam(%j) is %j", (raw, list) => {
  expect(parseReposParam(raw)).toEqual(list);
});

test("formatReposParam leaves the value out when every known repo is listed, and is empty for none", () => {
  expect(formatReposParam(["alpha", "beta"], ["alpha", "beta"])).toBe(
    undefined,
  );
  expect(formatReposParam(["alpha"], ["alpha", "beta"])).toBe("alpha");
  expect(formatReposParam([], ["alpha"])).toBe("");
});

test("names holding a comma or a percent sign survive the round trip", () => {
  const odd = ["a,b", "50%", "x%2Cy", "alpha"];
  const value = formatReposParam(odd, [...odd, "beta"]);
  expect(parseReposParam(value)).toEqual(odd);
});

const snapshot = () =>
  snapshotOf({
    repos: ["alpha", "beta"],
    view: { repos: { beta: { shown: false, color: "teal" } } },
  });

test("applyWindowView shows exactly the listed repos, whatever is stored, and keeps colours", () => {
  const stored = snapshot();
  expect(applyWindowView(stored, "beta").view.repos).toEqual({
    alpha: { shown: false },
    beta: { shown: true, color: "teal" },
  });
  expect(applyWindowView(stored, undefined).view.repos).toEqual({
    alpha: { shown: true },
    beta: { shown: true, color: "teal" },
  });
  expect(stored).toEqual(snapshot());
});

test("applyWindowView ignores names Tower does not know", () => {
  expect(applyWindowView(snapshot(), "alpha,gone").view.repos).toEqual({
    alpha: { shown: true },
    beta: { shown: false, color: "teal" },
  });
});

test("applyWindowView returns the same object for the same snapshot and value", () => {
  const stored = snapshot();
  const first = applyWindowView(stored, "alpha");
  expect(applyWindowView(stored, "alpha")).toBe(first);
  expect(applyWindowView(stored, "beta")).not.toBe(first);
});

test.each([
  ["/board", "alpha", "/board?repos=alpha"],
  ["/board?repos=beta#x", "alpha", "/board?repos=alpha#x"],
  ["/board?repos=beta", undefined, "/board"],
  ["/board", "", "/board?repos="],
  ["https://x.test/board", "alpha", "https://x.test/board"],
  ["//x.test/board", "alpha", "//x.test/board"],
])("withRepos(%s) in a window with repos %j is %s", (href, param, want) => {
  expect(withRepos(href, { param })).toBe(want);
});
