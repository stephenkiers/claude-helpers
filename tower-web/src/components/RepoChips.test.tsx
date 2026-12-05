// Assumed interface (the implementer writes components/RepoChips.tsx to match):
//
//   export function RepoChips(props: {
//     repos: string[];
//     view: { repos: Record<string, { shown?: boolean }> };   // a repo is shown unless view.repos[r].shown === false
//     paused: Record<string, boolean>;                        // missing key means not paused
//     onToggleShown: (repo: string, shown: boolean) => void;  // called with the NEW value
//     onTogglePause: (repo: string, paused: boolean) => void; // called with the NEW value
//   }): JSX.Element
//
// Per repo, one chip showing the repo name with two buttons. Accessible button names:
//   show/hide: "Hide <repo>" when shown, "Show <repo>" when hidden
//   pause:     "Pause <repo>" when running, "Resume <repo>" when paused
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, test, vi } from "vitest";
import { RepoChips } from "./RepoChips";

function setup(over: Partial<Parameters<typeof RepoChips>[0]> = {}) {
  const onToggleShown = vi.fn();
  const onTogglePause = vi.fn();
  render(
    <RepoChips
      repos={["alpha", "beta"]}
      view={{ repos: { beta: { shown: false } } }}
      paused={{ alpha: true }}
      onToggleShown={onToggleShown}
      onTogglePause={onTogglePause}
      {...over}
    />,
  );
  return { onToggleShown, onTogglePause };
}

test("one chip per repo shows the repo name", () => {
  setup();
  expect(screen.getByText("alpha")).toBeInTheDocument();
  expect(screen.getByText("beta")).toBeInTheDocument();
});

test("a shown repo offers Hide and hiding it reports shown=false", async () => {
  const { onToggleShown } = setup();
  await userEvent.click(screen.getByRole("button", { name: "Hide alpha" }));
  expect(onToggleShown).toHaveBeenCalledWith("alpha", false);
});

test("a hidden repo offers Show and showing it reports shown=true", async () => {
  const { onToggleShown } = setup();
  expect(screen.queryByRole("button", { name: "Hide beta" })).toBeNull();
  await userEvent.click(screen.getByRole("button", { name: "Show beta" }));
  expect(onToggleShown).toHaveBeenCalledWith("beta", true);
});

test("a repo with no view entry counts as shown", () => {
  setup({ view: { repos: {} } });
  expect(screen.getByRole("button", { name: "Hide beta" })).toBeInTheDocument();
});

test("pause reports paused=true for a running repo", async () => {
  const { onTogglePause } = setup();
  await userEvent.click(screen.getByRole("button", { name: "Pause beta" }));
  expect(onTogglePause).toHaveBeenCalledWith("beta", true);
});

test("a paused repo offers Resume and reports paused=false", async () => {
  const { onTogglePause } = setup();
  await userEvent.click(screen.getByRole("button", { name: "Resume alpha" }));
  expect(onTogglePause).toHaveBeenCalledWith("alpha", false);
});
