import { render, screen, within } from "@testing-library/react";
import { expect, test } from "vitest";
import { StopSummary } from "./StopDetail";

const copy = {
  headline: "The check still fails",
  what_happened: "The project's check kept failing after the fixes ran out.",
  recommended: "Fix it in the worktree and commit, then resume.",
  choices: ["Fix it by hand, then resume", "Put it away"],
};

test("a stop leads with its plain wording and keeps the raw facts under a closed Details", () => {
  render(
    <StopSummary
      stage="fix"
      cls="check"
      reason="tests/test_widget.py::test_spin FAILED"
      evidence="Traceback (most recent call last)"
      worktree="/tmp/example-wt"
      lastRefusal="refused: dirty tree"
      copy={copy}
    />,
  );
  expect(screen.getByTestId("stop-headline")).toHaveTextContent(
    "The check still fails",
  );
  expect(screen.getByTestId("stop-recommended")).toHaveTextContent(
    "Recommended: Fix it in the worktree and commit, then resume.",
  );
  const choices = within(screen.getByTestId("stop-choices")).getAllByRole(
    "listitem",
  );
  expect(choices.map((li) => li.textContent)).toEqual(copy.choices);
  const details = screen.getByTestId("stop-details");
  expect(details).not.toHaveAttribute("open");
  const inDetails = within(details);
  expect(
    inDetails.getByText(/\(check\): tests\/test_widget.py::test_spin FAILED/),
  ).toBeInTheDocument();
  expect(inDetails.getByText("/tmp/example-wt")).toBeInTheDocument();
  expect(
    inDetails.getByText("Traceback (most recent call last)"),
  ).toBeInTheDocument();
  expect(inDetails.getByTestId("stop-last-refusal")).toBeInTheDocument();
  // The headline area never repeats the raw reason.
  expect(screen.getByTestId("stop-headline")).not.toHaveTextContent("FAILED");
});

test("a stop with no wording from the server gets a generic headline, not the raw reason", () => {
  render(
    <StopSummary stage="implement" cls="mystery" reason="raw text here" />,
  );
  expect(screen.getByTestId("stop-headline")).toHaveTextContent(
    "This ticket stopped",
  );
  expect(screen.getByTestId("stop-headline")).not.toHaveTextContent(
    "raw text here",
  );
  expect(screen.queryByTestId("stop-recommended")).toBeNull();
  expect(
    within(screen.getByTestId("stop-details")).getByText(/raw text here/),
  ).toBeInTheDocument();
});

test("a stop's own card leads with the decision; without one the class wording stays", () => {
  const card = {
    source: "code" as const,
    why_blocked: "It waits for another ticket.",
    why_matters: "Nothing here can be built yet.",
    decision: "Wait, or start without it?",
    recommended_why: "The other ticket is nearly done.",
  };
  const props = { stage: "plan", cls: "dependency", reason: "raw", copy };
  const { rerender } = render(<StopSummary {...props} card={card} />);
  expect(screen.getByText("Your decision")).toBeInTheDocument();
  expect(screen.getByTestId("stop-decision")).toHaveTextContent(card.decision);
  expect(screen.getByTestId("stop-why-blocked")).toHaveTextContent(
    card.why_blocked,
  );
  rerender(<StopSummary {...props} card={null} />);
  expect(screen.queryByText("Your decision")).not.toBeInTheDocument();
  expect(screen.getByTestId("stop-recommended")).toHaveTextContent(
    copy.recommended,
  );
});
