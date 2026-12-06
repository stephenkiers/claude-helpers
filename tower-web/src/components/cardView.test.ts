// Tests for cardView.ts: pickImpact and partition helpers (tests 18-20 from plan)
//
// pickImpact(card) -> {source, text, label} | null
//   Returns the impact line, using truthiness after trim, with labels from IMPACT_SOURCES.
//   impact "" (empty after trim) is falsy, so falls through to risk or outcome.
//
// partition(card, option) -> {supporters, opposers, others}
//   Supporters have favours === option.id.
//   Opposers have a criticisms entry with option === option.id (first match).
//   Others are everyone else.
//   Unknown or malformed shapes are ignored and never throw.
import { expect, test } from "vitest";
import type { Expert, QuestionCard } from "../types";
import { partition, pickImpact } from "./cardView";

const baseCard: QuestionCard = {
  id: "q1",
  status: "open",
  kind: "approach",
  stage: "plan",
  ticket: { issue: 12, title: "Test", purpose: "Purpose", stage: "plan" },
  decision: "Question?",
  why: "Context",
  options: [
    { id: "a", label: "Alpha", consequence: "does a" },
    { id: "b", label: "Beta", consequence: "does b" },
  ],
  experts: [],
  recommended: "a",
  themes: [],
  similar: [],
};

// Test 18: pickImpact behavior
test("pickImpact returns impact when present and non-empty", () => {
  const result = pickImpact({ ...baseCard, impact: "X", risk: "R" });
  expect(result).toEqual({ source: "impact", text: "X", label: "" });
});

test("pickImpact falls through empty impact to risk", () => {
  const result = pickImpact({ ...baseCard, impact: "", risk: "R" });
  expect(result).toEqual({ source: "risk", text: "R", label: "from the risk" });
});

test("pickImpact trims whitespace and treats spaces as falsy", () => {
  const result = pickImpact({
    ...baseCard,
    impact: "  ",
    risk: "",
    outcome: "O",
  });
  expect(result).toEqual({
    source: "outcome",
    text: "O",
    label: "from what you get under the recommendation",
  });
});

test("pickImpact returns null when all fields are empty", () => {
  const result = pickImpact({ ...baseCard, impact: "", risk: "", outcome: "" });
  expect(result).toBeNull();
});

test("pickImpact returns null when impact/risk/outcome are absent", () => {
  const result = pickImpact(baseCard);
  expect(result).toBeNull();
});

// Test 19: partition behavior
test("partition identifies supporters and opposers correctly", () => {
  const card = {
    ...baseCard,
    experts: [
      {
        who: "A",
        favours: "a",
        why: "",
        reply: undefined,
        was: undefined,
        absent_reason: undefined,
      },
      {
        who: "B",
        favours: "b",
        why: "",
        criticisms: [{ option: "a", problem: "too slow" }],
        reply: undefined,
        was: undefined,
        absent_reason: undefined,
      },
      {
        who: "C",
        favours: "b",
        why: "",
        reply: undefined,
        was: undefined,
        absent_reason: undefined,
      },
    ],
  };
  const result = partition(card, { id: "a", label: "A", consequence: "" });
  expect(result.supporters).toHaveLength(1);
  expect(result.supporters[0]?.expert.who).toBe("A");
  expect(result.opposers).toHaveLength(1);
  expect(result.opposers[0]?.expert.who).toBe("B");
  expect(result.opposers[0]?.problem).toBe("too slow");
  expect(result.others).toHaveLength(1);
  expect(result.others[0]?.who).toBe("C");
});

// Test 20: Defensive parsing
test("partition handles missing criticisms gracefully", () => {
  const card = {
    ...baseCard,
    experts: [
      {
        who: "A",
        favours: "a",
        why: "",
        reply: undefined,
        was: undefined,
        absent_reason: undefined,
      },
    ],
  };
  const result = partition(card, { id: "b", label: "B", consequence: "" });
  expect(result.supporters).toHaveLength(0);
  expect(result.opposers).toHaveLength(0);
  expect(result.others).toHaveLength(1);
});

test("partition handles criticisms as non-array without throwing", () => {
  const card = {
    ...baseCard,
    experts: [
      {
        who: "A",
        favours: "a",
        why: "",
        criticisms: "not-an-array" as unknown as Expert["criticisms"],
        reply: undefined,
        was: undefined,
        absent_reason: undefined,
      },
    ],
  };
  expect(() =>
    partition(card, { id: "b", label: "B", consequence: "" }),
  ).not.toThrow();
});

test("partition handles entries missing option field without throwing", () => {
  const card = {
    ...baseCard,
    experts: [
      {
        who: "A",
        favours: "a",
        why: "",
        criticisms: [
          { problem: "too slow" },
        ] as unknown as Expert["criticisms"],
        reply: undefined,
        was: undefined,
        absent_reason: undefined,
      },
    ],
  };
  expect(() =>
    partition(card, { id: "b", label: "B", consequence: "" }),
  ).not.toThrow();
  const result = partition(card, { id: "b", label: "B", consequence: "" });
  expect(result.opposers).toHaveLength(0);
});
