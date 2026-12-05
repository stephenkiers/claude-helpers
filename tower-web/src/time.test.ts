// Assumed interface (the implementer writes time.ts to match):
//
//   export function formatDuration(secs: number): string
//
//   Whole seconds are floored. Format by magnitude:
//     under 60 s     "45s"
//     under 1 hour   "2m 5s"
//     under 1 day    "1h 1m"   (seconds dropped)
//     a day or more  "1d 1h"   (minutes dropped)
//   Negative, NaN or infinite input is shown as "0s".
import { expect, test } from "vitest";
import { formatDuration } from "./time";

test("seconds under a minute", () => {
  expect(formatDuration(0)).toBe("0s");
  expect(formatDuration(45)).toBe("45s");
  expect(formatDuration(59.9)).toBe("59s");
});

test("minutes keep their seconds", () => {
  expect(formatDuration(60)).toBe("1m 0s");
  expect(formatDuration(125)).toBe("2m 5s");
  expect(formatDuration(3599)).toBe("59m 59s");
});

test("hours keep minutes but not seconds", () => {
  expect(formatDuration(3600)).toBe("1h 0m");
  expect(formatDuration(3661)).toBe("1h 1m");
  expect(formatDuration(86399)).toBe("23h 59m");
});

test("days keep hours but not minutes", () => {
  expect(formatDuration(86400)).toBe("1d 0h");
  expect(formatDuration(90000)).toBe("1d 1h");
});

test("bad input shows zero", () => {
  expect(formatDuration(-5)).toBe("0s");
  expect(formatDuration(Number.NaN)).toBe("0s");
  expect(formatDuration(Number.POSITIVE_INFINITY)).toBe("0s");
});
