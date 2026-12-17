// A card left open after a typed answer says what was heard (open_reason), not the generic sent line.
import { render, screen } from "@testing-library/react";
import { expect, test } from "vitest";
import type { QuestionCard } from "../types";
import { Card } from "./Card";

const heard = "This is what I heard: maybe drop the yak";

const card: QuestionCard = {
  id: "q1",
  status: "open",
  kind: "approach",
  stage: "plan",
  ticket: { issue: 12, title: "Ticket", purpose: "Purpose", stage: "plan" },
  decision: "Question text Zed?",
  why: "Context zed",
  options: [
    { id: "a", label: "Alpha", consequence: "does a" },
    { id: "b", label: "Beta", consequence: "does b" },
  ],
  experts: [],
  recommended: "a",
  themes: [],
  similar: [],
  reversible: false,
};

test.each([
  ["just sent", { text: "maybe drop the yak" }],
  ["loaded again, with nothing sent from this page", undefined],
])("T21: a card with open_reason shows what was heard (%s)", (_, sentOpen) => {
  render(
    <Card
      card={{ ...card, open_reason: heard }}
      onDraft={() => {}}
      sentOpen={sentOpen}
    />,
  );
  expect(screen.getByText(heard)).toBeInTheDocument();
  expect(
    screen.queryByText("Sent, but this question is still open."),
  ).not.toBeInTheDocument();
});
