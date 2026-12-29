import { render, screen, within } from "@testing-library/react";
import { describe, expect, test } from "vitest";
import { StopSummary } from "./StopDetail";

const copy = {
  headline: "The check still fails",
  what_happened: "The check still fails after 1 automatic fix round.",
  recommended: "Open Details to see what fails.",
  choices: ["Fix it by hand and commit, then resume"],
};

const card = {
  source: "model",
  why_blocked: "A test fails.",
  why_matters: "The change cannot merge.",
  decision: "Fix it or put it away?",
  recommended_why: "The fix looks small.",
};

const names = [
  "tests/test_widget.py::test_spin",
  "tests/test_widget.py::test_stop",
];

const props = { stage: "fix", cls: "check", reason: "raw" };

describe.each([
  ["without a model card", null],
  ["with a model card", card],
])("failing tests %s", (_label, stopCard) => {
  test.each([
    { more: 0, at_least: false, tail: null },
    { more: 3, at_least: false, tail: "and 3 more" },
    { more: 5, at_least: true, tail: "and at least 5 more" },
  ])(
    "lists the names outside Details (more=$more, at_least=$at_least)",
    ({ more, at_least, tail }) => {
      const failing = { names, more, at_least };
      render(
        <StopSummary {...props} card={stopCard} copy={{ ...copy, failing }} />,
      );
      const list = screen.getByTestId("stop-failing");
      expect(list).toHaveTextContent("Failing tests");
      const items = within(list).getAllByRole("listitem");
      expect(items.map((li) => li.textContent)).toEqual(names);
      expect(screen.getByTestId("stop-details")).not.toContainElement(list);
      if (tail) expect(list).toHaveTextContent(tail);
      else expect(list).not.toHaveTextContent(/more/);
      if (!at_least) expect(list).not.toHaveTextContent("at least");
    },
  );
});

test("a failing test name containing HTML is shown as plain text", () => {
  const name = "tests/test_widget.py::test_tag[<img src=x>]";
  const failing = { names: [name], more: 0, at_least: false };
  render(<StopSummary {...props} copy={{ ...copy, failing }} />);
  const list = screen.getByTestId("stop-failing");
  expect(within(list).getByRole("listitem").textContent).toBe(name);
  expect(list.querySelector("img")).toBeNull();
});

test.each([
  ["copy.failing is absent", copy],
  [
    "there are no names",
    { ...copy, failing: { names: [], more: 0, at_least: false } },
  ],
])("no failing list when %s", (_label, stopCopy) => {
  render(<StopSummary {...props} copy={stopCopy} />);
  expect(screen.queryByTestId("stop-failing")).toBeNull();
  expect(screen.queryByText("Failing tests")).toBeNull();
});
