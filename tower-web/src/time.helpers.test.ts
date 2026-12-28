import { expect, test } from "vitest";
import {
  formatAgoFrom,
  formatDay,
  formatOptionalDuration,
  formatWaited,
  formatWhen,
} from "./time";

test.each([
  [89, "89s"],
  [90, "2m"],
  [5400, "1.5h"],
])("formatWaited(%s) is %s", (secs, text) => {
  expect(formatWaited(secs)).toBe(text);
});

test.each([
  [null, false, ""],
  [undefined, false, ""],
  [null, true, ""],
  [undefined, true, ""],
  [100, false, "1m 40s"],
  [100, true, "~1m 40s"],
  [0, false, "0s"],
])("formatOptionalDuration(%s, %s) is %j", (secs, estimated, text) => {
  expect(formatOptionalDuration(secs, estimated)).toBe(text);
});

test("formatOptionalDuration is not estimated by default", () => {
  expect(formatOptionalDuration(100)).toBe("1m 40s");
});

test("formatDay keeps the first 10 characters", () => {
  expect(formatDay("2026-03-04T05:06:07Z")).toBe("2026-03-04");
});

test("formatWhen handles missing and unparseable input", () => {
  expect(formatWhen(null)).toBe("unknown");
  expect(formatWhen("not a date")).toBe("not a date");
});

test("formatAgoFrom", () => {
  const now = Date.parse("2026-03-04T05:06:07Z");
  expect(formatAgoFrom(null, now)).toBe("never");
  expect(formatAgoFrom("not a date", now)).toBe("not a date");
  expect(formatAgoFrom(new Date(now - 100_000).toISOString(), now)).toBe(
    "1m 40s ago",
  );
});
