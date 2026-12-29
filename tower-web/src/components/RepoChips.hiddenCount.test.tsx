// A hidden repo's chip is the only place that says its tickets need you.
import { screen } from "@testing-library/react";
import { expect, test } from "vitest";
import { renderInRouter } from "../test-router";
import { RepoChips } from "./RepoChips";

const show = (hiddenCounts?: Record<string, number>) =>
  renderInRouter(
    <RepoChips
      repos={["alpha", "beta"]}
      view={{ repos: { beta: { shown: false } } }}
      paused={{}}
      onToggleShown={() => {}}
      onTogglePause={() => {}}
      hiddenCounts={hiddenCounts}
    />,
  );

test.each([
  [1, "1 ticket needs you in this hidden repo"],
  [3, "3 tickets need you in this hidden repo"],
])("a hidden repo with %i waiting says so on its chip", async (n, text) => {
  await show({ beta: n });
  const count = screen.getByTestId("hidden-count-beta");
  expect(count).toHaveTextContent(String(n));
  expect(count).toHaveAttribute("title", text);
  // The count changes neither button's name.
  expect(
    screen.getByRole("button", { name: "Show beta on all tabs" }),
  ).toBeInTheDocument();
  expect(
    screen.getByRole("button", { name: "Hide alpha on all tabs" }),
  ).toBeInTheDocument();
});

test.each([
  ["a count of 0", { beta: 0 }],
  ["a shown repo", { alpha: 4 }],
  ["no counts", undefined],
])("%s shows no number", async (_name, counts) => {
  await show(counts);
  expect(screen.queryByTestId(/^hidden-count-/)).toBeNull();
});
