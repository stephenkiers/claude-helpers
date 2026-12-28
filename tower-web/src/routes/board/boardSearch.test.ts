import { expect, test } from "vitest";
import {
  BOARD_DEFAULTS,
  type BoardSearch,
  parseBoardSearch,
  toBoardParams,
} from "./boardSearch";

test.each<[string, unknown, Partial<BoardSearch>]>([
  ["nothing", {}, {}],
  ["not an object", "q=1", {}],
  ["null", null, {}],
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
  ["boolean words", { needsMe: "true", blocked: "false" }, { needsMe: true }],
  ["1 and 0", { needsMe: 1, blocked: 0 }, { needsMe: true }],
  ["a junk flag", { needsMe: "maybe", blocked: 7, blocking: {} }, {}],
  ["junk text", { q: { a: 1 }, epic: ["x"] }, {}],
  ["a priority number", { minPriority: 65 }, { minPriority: 65 }],
  ["a priority number as text", { minPriority: "65" }, { minPriority: 65 }],
  ["the highest priority", { minPriority: 100 }, { minPriority: 100 }],
  ["a priority above the range", { minPriority: 101 }, {}],
  ["a priority below the range", { minPriority: -1 }, {}],
  ["a fraction", { minPriority: 6.5 }, {}],
  ["a junk priority", { minPriority: "high" }, {}],
  [
    "a band and an order",
    { priority: "high", order: "arrival" },
    { priority: "high", order: "arrival" },
  ],
  ["an unknown band and order", { priority: "huge", order: 3 }, {}],
  ["an unknown param", { other: "x" }, {}],
])("%s", (_name, raw, notDefault) => {
  const search = parseBoardSearch(raw);
  expect(search).toEqual({ ...BOARD_DEFAULTS, ...notDefault });
  expect(toBoardParams(search)).toEqual(notDefault);
});
