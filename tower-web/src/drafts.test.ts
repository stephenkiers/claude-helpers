import { expect, test } from "vitest";
import { composeReply, draftKey, type Draft } from "./drafts";
import type { QuestionCard } from "./types";

function card(id: string): QuestionCard {
  return {
    id,
    status: "open",
    kind: "behaviour",
    stage: "plan",
    ticket: { issue: 1, title: "t", purpose: "p", stage: "plan" },
    decision: `Decide ${id}?`,
    why: "w",
    options: [
      { id: "a", label: "A", consequence: "ca" },
      { id: "b", label: "B", consequence: "cb" },
    ],
    experts: [],
    themes: [],
    similar: [],
  };
}

const cards = [card("q1"), card("q2"), card("q3")];
const [q1, q2, q3] = cards as [QuestionCard, QuestionCard, QuestionCard];

function reply(picks: [QuestionCard, Draft][], text = ""): string {
  const drafts = Object.fromEntries(picks.map(([c, d]) => [draftKey(c), d]));
  return composeReply(cards, drafts, text);
}

const typed = "Use the cache.\nBut only for reads.\n\nNever for writes.";

test("a typed answer is marked as own words and keeps its line breaks", () => {
  expect(reply([[q1, { text: typed }]])).toBe(`q1 (own words): ${typed}`);
});

test("picks, a noted pick, typed words and general text go in one reply", () => {
  const out = reply(
    [
      [q1, { option: "a" }],
      [q2, { option: "b", text: "keep it small" }],
      [q3, { text: "Neither.\nAsk the owner." }],
    ],
    "Ship this week.\nThanks.",
  );

  // The number of blank lines between entries is not part of the format.
  expect(out).toMatch(
    /^q1: a\n+q2: b — keep it small\n+q3 \(own words\): Neither\.\nAsk the owner\.\n+\(general\): Ship this week\.\nThanks\.$/,
  );
});
