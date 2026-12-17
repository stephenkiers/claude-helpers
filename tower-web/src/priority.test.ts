// Spec 16 (#1129): toPriority passes a number in 0-100 through, maps a preset word, and gives 30 otherwise.
import { expect, test } from "vitest";
import { toPriority } from "./priority";

test("toPriority keeps 70, maps high to 65 and gives 30 for junk", () => {
  expect(toPriority(70)).toBe(70);
  expect(toPriority("high")).toBe(65);
  expect(toPriority("junk")).toBe(30);
});
