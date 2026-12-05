// Receipt renders each card's question and its answer: "open" when after === "open", the answer string
// otherwise, `after` when the answer is empty, and a non-string answer as JSON instead of crashing.
import { render, screen } from "@testing-library/react";
import { expect, test } from "vitest";
import type { Receipt as ReceiptData } from "../types";
import { Receipt } from "./Receipt";

function receipt(cards: ReceiptData["cards"]): ReceiptData {
  return { command: "c1", issue: 1, cards };
}

test("shows the answer, open, or the after state", () => {
  render(
    <Receipt
      receipt={receipt([
        {
          card: "q1",
          question: "One?",
          before: "open",
          after: "answered",
          answer: "Use sqlite",
        },
        {
          card: "q2",
          question: "Two?",
          before: "open",
          after: "open",
          answer: null,
        },
        {
          card: "q3",
          question: "Three?",
          before: "open",
          after: "dismissed",
          answer: "",
        },
      ])}
    />,
  );
  const items = screen.getAllByRole("listitem").map((li) => li.textContent);
  expect(items).toEqual(["One? Use sqlite", "Two? open", "Three? dismissed"]);
});

test("a structured answer is shown as text, not a crash", () => {
  render(
    <Receipt
      receipt={receipt([
        {
          card: "q1",
          question: "One?",
          before: "open",
          after: "answered",
          answer: { option: "a" } as unknown as string,
        },
      ])}
    />,
  );
  expect(screen.getByRole("listitem")).toHaveTextContent('One? {"option":"a"}');
});
