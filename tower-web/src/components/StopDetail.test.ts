import { expect, test } from "vitest";
import { EVIDENCE_MAX_CHARS, evidenceText } from "./StopDetail";

test("evidence is shown whole up to the bound, then cut with a note", () => {
  expect(evidenceText("x".repeat(5000))).toHaveLength(5000);
  const cut = evidenceText("y".repeat(EVIDENCE_MAX_CHARS + 10));
  expect(cut).toContain("[truncated: 10 more characters]");
  expect(cut.startsWith("y".repeat(EVIDENCE_MAX_CHARS))).toBe(true);
});

test("non-string evidence is indented JSON", () => {
  expect(evidenceText({ a: 1 })).toBe('{\n  "a": 1\n}');
});
