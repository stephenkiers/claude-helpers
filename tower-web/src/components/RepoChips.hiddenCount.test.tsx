// Every chip says how many of its repo's tickets need you, shown or hidden.
import { screen } from "@testing-library/react";
import { expect, test } from "vitest";
import { renderInRouter } from "../test-router";
import { RepoChips } from "./RepoChips";

const show = (needsCounts?: Record<string, number>) =>
  renderInRouter(
    <RepoChips
      repos={["alpha", "beta"]}
      view={{ repos: { beta: { shown: false } } }}
      paused={{}}
      onToggleShown={() => {}}
      onTogglePause={() => {}}
      needsCounts={needsCounts}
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
    screen.getByRole("button", { name: "Show beta in this window" }),
  ).toBeInTheDocument();
  expect(
    screen.getByRole("button", { name: "Hide alpha in this window" }),
  ).toBeInTheDocument();
});

test.each([
  [1, "1 ticket needs you in this repo"],
  [4, "4 tickets need you in this repo"],
])("a shown repo with %i waiting says so on its chip", async (n, text) => {
  await show({ alpha: n });
  const count = screen.getByTestId("hidden-count-alpha");
  expect(count).toHaveTextContent(String(n));
  expect(count).toHaveAttribute("title", text);
});

test.each([
  ["a count of 0", { beta: 0 }],
  ["no counts", undefined],
])("%s shows no number", async (_name, counts) => {
  await show(counts);
  expect(screen.queryByTestId(/^hidden-count-/)).toBeNull();
});
