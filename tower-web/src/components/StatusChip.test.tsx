// StatusChip: solid for what needs you, a grey outline for Blocked, nothing for none.
import { render, screen } from "@testing-library/react";
import { expect, test } from "vitest";
import { StatusChip } from "./StatusChip";

test("a needs marker is a solid chip in its own colours", () => {
  render(<StatusChip marker={{ tag: "needs", kind: "merge" }} testId="chip" />);
  const chip = screen.getByTestId("chip");
  expect(chip).toHaveTextContent("⇄Merge");
  expect(chip.style.backgroundColor).toBe("var(--st-merge-bg)");
  expect(chip.style.borderColor).toBe("");
});

test("Blocked is outlined", () => {
  render(
    <StatusChip marker={{ tag: "blocked", blockers: [] }} testId="chip" />,
  );
  const chip = screen.getByTestId("chip");
  expect(chip).toHaveTextContent("⊘Blocked");
  expect(chip.style.borderColor.toLowerCase()).toBe("currentcolor");
});

test("none renders nothing", () => {
  const { container } = render(<StatusChip marker={{ tag: "none" }} />);
  expect(container).toBeEmptyDOMElement();
});
