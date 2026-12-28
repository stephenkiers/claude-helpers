import { expect, test } from "vitest";
import { composeReply, draftKey } from "./drafts";
import type { QuestionCard } from "./types";

const card = { id: "q1", decision: "Which?" } as unknown as QuestionCard;

test("typed words are sent as the card's words", () => {
  const key = draftKey(card);
  expect(composeReply([card], { [key]: { text: "my own" } }, "")).toBe(
    "q1: my own",
  );
});
