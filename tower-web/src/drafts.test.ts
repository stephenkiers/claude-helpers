import { expect, test } from "vitest";
import { composeReply, draftKey } from "./drafts";
import type { QuestionCard } from "./types";

const card = { id: "q1", decision: "Which?" } as unknown as QuestionCard;

test("a feedback draft is sent as a feedback line, a plain one as the words", () => {
  const key = draftKey(card);
  expect(
    composeReply(
      [card],
      { [key]: { text: "it breaks CI", feedback: true } },
      "",
    ),
  ).toBe("q1: feedback: it breaks CI");
  expect(composeReply([card], { [key]: { text: "my own" } }, "")).toBe(
    "q1: my own",
  );
});
