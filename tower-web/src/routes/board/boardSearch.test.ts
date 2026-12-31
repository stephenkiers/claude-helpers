import { expect, test } from "vitest";
import { type BoardSearch, parseBoardOverrides } from "./boardSearch";

test.each<[string, Record<string, unknown>, Partial<BoardSearch>]>([
  ["nothing", {}, {}],
  ["a number typed as text", { q: 12 }, { q: "12" }],
  ["a boolean typed as text", { q: true }, { q: "true" }],
  [
    "plain text",
    { q: "walls", epic: "#100 Walls" },
    { q: "walls", epic: "#100 Walls" },
  ],
  [
    "booleans",
    { needsMe: true, blocked: true, blocking: true },
    { needsMe: true, blocked: true, blocking: true },
  ],
  [
    "boolean words",
    { needsMe: "true", blocked: "false" },
    { needsMe: true, blocked: false },
  ],
  ["1 and 0", { needsMe: 1, blocked: 0 }, { needsMe: true, blocked: false }],
  [
    "values equal to the defaults",
    { q: "", epic: "", minPriority: 0, needsMe: false },
    { q: "", epic: "", minPriority: 0, needsMe: false },
  ],
  ["a junk flag", { needsMe: "maybe", blocked: 7, blocking: {} }, {}],
  ["junk text", { q: { a: 1 }, epic: ["x"] }, {}],
  ["a priority number", { minPriority: 65 }, { minPriority: 65 }],
  ["a priority number as text", { minPriority: "65" }, { minPriority: 65 }],
  ["the highest priority", { minPriority: 100 }, { minPriority: 100 }],
  ["a priority above the range", { minPriority: 101 }, {}],
  ["a priority below the range", { minPriority: -1 }, {}],
  ["a fraction", { minPriority: 6.5 }, {}],
  ["a junk priority", { minPriority: "high" }, {}],
  ["the old band and order params", { priority: "high", order: "arrival" }, {}],
  ["an unknown param", { other: "x" }, {}],
])("%s", (_name, raw, understood) => {
  // Strict: a key that is there but undefined would clear a saved filter's value.
  expect(parseBoardOverrides(raw)).toStrictEqual(understood);
});
