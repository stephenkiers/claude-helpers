// The window view's pure rules: reading and writing the `repos` address value, and applying it to a snapshot.
import { expect, test } from "vitest";
import { savedFilter, snapshotOf } from "./test-tower";
import {
  applyWindowView,
  formatReposParam,
  PLAIN_DEFAULT,
  parseReposParam,
  parseWindowAddress,
  reposLeftOut,
  reposToSave,
  resolveWindowView,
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
  expect(formatReposParam(["alpha", "beta"], ["alpha", "beta"], null)).toBe(
    undefined,
  );
  expect(formatReposParam(["alpha"], ["alpha", "beta"], null)).toBe("alpha");
  expect(formatReposParam([], ["alpha"], null)).toBe("");
});

test.each([
  [["alpha", "beta"], "*"],
  [["alpha"], undefined],
  [["beta"], "beta"],
  [[], ""],
])("under a filter of alpha, showing %j writes repos %j", (list, want) => {
  expect(formatReposParam(list, ["alpha", "beta"], ["alpha"])).toBe(want);
});

test("a filter's unknown repo does not count as a difference", () => {
  expect(
    formatReposParam(["alpha"], ["alpha", "beta"], ["alpha", "gone"]),
  ).toBe(undefined);
});

test("names holding a comma, a percent sign or a star survive the round trip", () => {
  const odd = ["a,b", "50%", "x%2Cy", "*", "%2A", "alpha"];
  const value = formatReposParam(odd, [...odd, "beta"], null);
  expect(parseReposParam(value)).toEqual(odd);
  expect(parseReposParam(formatReposParam(["*"], odd, null))).toEqual(["*"]);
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
  const address = param === undefined ? {} : { repos: param };
  expect(withRepos(href, resolveWindowView([PLAIN_DEFAULT], address))).toBe(
    want,
  );
});

test("withRepos carries the chosen filter and its changes, and drops an older address's own", () => {
  const view = resolveWindowView([PLAIN_DEFAULT], {
    view: "f-00000001",
    nq: "kind:merge",
    blocked: false,
  });
  expect(withRepos("/board?view=f-00000002&q=walls&tab=x", view)).toBe(
    "/board?view=f-00000001&tab=x&blocked=false&nq=kind%3Amerge",
  );
});

const alpha = savedFilter({
  id: "f-00000001",
  name: "Alpha",
  repos: ["alpha", "gone"],
  board: { ...PLAIN_DEFAULT.board, q: "walls", needsMe: true, minPriority: 40 },
  needs: { q: "kind:merge", byEpic: true },
});
const under = (raw: Record<string, unknown>) =>
  resolveWindowView(
    [PLAIN_DEFAULT, alpha],
    parseWindowAddress({ view: alpha.id, ...raw }),
  );

test("a filter's values apply, and the address changes them one by one, also to false, empty and zero", () => {
  expect(under({})).toMatchObject({
    param: "alpha,gone",
    board: alpha.board,
    needs: alpha.needs,
    valuesDiffer: false,
  });
  const changed = under({ needsMe: false, q: "", minPriority: 0, nq: "" });
  expect(changed.board).toEqual({
    ...alpha.board,
    needsMe: false,
    q: "",
    minPriority: 0,
  });
  expect(changed.needs).toEqual({ q: "", byEpic: true });
  expect(changed.valuesDiffer).toBe(true);
});

test("a minimum priority that is no number is ignored", () => {
  expect(under({ minPriority: "high" }).board.minPriority).toBe(40);
});

test("a filter that is not there gives Default and says so", () => {
  const view = resolveWindowView([PLAIN_DEFAULT, alpha], { view: "f-gone" });
  expect(view.isUnknown).toBe(true);
  expect(view.filter).toBe(PLAIN_DEFAULT);
});

test.each<[string, string[], string[] | null, string[] | null]>([
  ["every repo shown is no list at all", [], ["alpha"], null],
  ["a hidden repo makes a list of the others", ["beta"], null, ["alpha"]],
  [
    "a repo of the filter that Tower does not know now stays in it",
    ["beta"],
    ["beta", "gone"],
    ["alpha", "gone"],
  ],
  ["all hidden is an empty list, not every repo", ["alpha", "beta"], null, []],
])("reposToSave: %s", (_, hidden, repos, expected) => {
  const snapshot = snapshotOf({ repos: ["alpha", "beta"] });
  const shown = ["alpha", "beta"].filter((r) => !hidden.includes(r));
  const filter = savedFilter({ id: "f-1", name: "One", repos });
  expect(
    reposToSave(applyWindowView(snapshot, shown.join(",")), filter),
  ).toEqual(expected);
});

test.each<[string[] | null, string[] | null, string[]]>([
  [null, ["alpha"], ["beta"]],
  [["alpha"], ["beta"], ["alpha"]],
  [["alpha"], ["alpha", "beta"], []],
  [["alpha"], null, []],
  // Not known now, so there is nothing to silence.
  [["alpha", "gone"], ["alpha"], []],
])("reposLeftOut: from %j to %j leaves out %j", (before, after, out) => {
  expect(reposLeftOut(["alpha", "beta"], before, after)).toEqual(out);
});
