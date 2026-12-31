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
//   show/hide: "Hide <repo> in this window" when shown, "Show <repo> in this window" when hidden
//   pause:     "Pause new launches for <repo>" when running, "Resume launches for <repo>" when paused
// Optional `orchestrators` (snapshot.orchestrators): a repo whose orchestrator is not alive, or reported an
// error, shows that on its chip.
import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, test, vi } from "vitest";
import { renderInRouter } from "../test-router";
import { RepoChips } from "./RepoChips";

async function setup(over: Partial<Parameters<typeof RepoChips>[0]> = {}) {
  const onToggleShown = vi.fn();
  const onTogglePause = vi.fn();
  await renderInRouter(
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

test("one chip per repo shows the repo name", async () => {
  await setup();
  expect(screen.getByText("alpha")).toBeInTheDocument();
  expect(screen.getByText("beta")).toBeInTheDocument();
});

test("a shown repo offers Hide and hiding it reports shown=false", async () => {
  const { onToggleShown } = await setup();
  await userEvent.click(
    screen.getByRole("button", { name: "Hide alpha in this window" }),
  );
  expect(onToggleShown).toHaveBeenCalledWith("alpha", false);
});

test("a hidden repo offers Show and showing it reports shown=true", async () => {
  const { onToggleShown } = await setup();
  expect(
    screen.queryByRole("button", { name: "Hide beta in this window" }),
  ).toBeNull();
  await userEvent.click(
    screen.getByRole("button", { name: "Show beta in this window" }),
  );
  expect(onToggleShown).toHaveBeenCalledWith("beta", true);
});

test("Only show reports its repo, closes the menu and gives the focus back to the chip", async () => {
  const onOnlyShow = vi.fn();
  await setup({ onOnlyShow });
  const chip = screen.getByTestId("repo-chip-name-alpha").closest("summary");
  const menu = chip?.closest("details");
  if (!chip || !menu) throw new Error("no menu for alpha");
  await userEvent.click(chip);
  expect(menu).toHaveAttribute("open");
  await userEvent.click(
    within(menu).getByRole("button", { name: "Only show alpha" }),
  );
  expect(onOnlyShow).toHaveBeenCalledExactlyOnceWith("alpha");
  expect(menu).not.toHaveAttribute("open");
  expect(chip).toHaveFocus();
});

test("Show all is offered only while some repo is hidden", async () => {
  const onShowAll = vi.fn();
  await setup({ onShowAll });
  await userEvent.click(screen.getByRole("button", { name: "Show all" }));
  expect(onShowAll).toHaveBeenCalledOnce();
});

test("Show all is absent when every repo is shown", async () => {
  await setup({ onShowAll: vi.fn(), view: { repos: {} } });
  expect(screen.queryByRole("button", { name: "Show all" })).toBeNull();
});

test("a repo with no view entry counts as shown", async () => {
  await setup({ view: { repos: {} } });
  expect(
    screen.getByRole("button", { name: "Hide beta in this window" }),
  ).toBeInTheDocument();
});

test("pause reports paused=true for a running repo", async () => {
  const { onTogglePause } = await setup();
  await userEvent.click(
    screen.getByRole("button", { name: "Pause new launches for beta" }),
  );
  expect(onTogglePause).toHaveBeenCalledWith("beta", true);
});

test("a paused repo offers Resume and reports paused=false", async () => {
  const { onTogglePause } = await setup();
  await userEvent.click(
    screen.getByRole("button", { name: "Resume launches for alpha" }),
  );
  expect(onTogglePause).toHaveBeenCalledWith("alpha", false);
});

test("a repo whose orchestrator is down or failing says so on its chip", async () => {
  await setup({
    orchestrators: {
      alpha: { alive: false, last_tick: null, last_error: null },
      beta: { alive: true, last_tick: null, last_error: "tick blew up" },
    },
  });
  expect(screen.getByTitle("orchestrator not running")).toBeInTheDocument();
  expect(
    screen.getByTitle("orchestrator error: tick blew up"),
  ).toBeInTheDocument();
});

test("a repo with a bad control.json disables Pause and gives the reason", async () => {
  const reason =
    "Cannot start new tickets: Tower cannot tell whether this repo is paused. control.json cannot be read or is not valid.";
  const { onTogglePause } = await setup({
    orchestrators: {
      beta: { alive: true, last_tick: null, last_error: reason },
    },
  });
  const pause = screen.getByRole("button", {
    name: "Pause new launches for beta",
  });
  expect(pause).toBeDisabled();
  expect(pause).toHaveAttribute("title", reason);
  expect(screen.getByRole("alert")).toHaveTextContent(reason);
  expect(
    screen.getByRole("button", { name: "Copy Claude prompt" }),
  ).toBeInTheDocument();
  await userEvent.click(pause);
  expect(onTogglePause).not.toHaveBeenCalled();
});

test("a healthy orchestrator adds no note", async () => {
  await setup({
    orchestrators: {
      alpha: { alive: true, last_tick: null, last_error: null },
    },
  });
  expect(screen.queryByTitle(/orchestrator/)).toBeNull();
});

test("the eye button toggles a repo without opening the menu", async () => {
  const { onToggleShown } = await setup();
  await userEvent.click(screen.getByRole("button", { name: "Hide alpha" }));
  expect(onToggleShown).toHaveBeenCalledWith("alpha", false);
  await userEvent.click(screen.getByRole("button", { name: "Show beta" }));
  expect(onToggleShown).toHaveBeenCalledWith("beta", true);
});

const ctl = { last_tick: null, last_error: null, controllable: true };

test("a stopped orchestrator with a remembered checkout starts in one click, no path sent", async () => {
  const onControl = vi.fn();
  await setup({
    onControl,
    orchestrators: {
      alpha: { alive: false, repo_root: "/r/alpha", ...ctl },
    },
  });
  await userEvent.click(
    screen.getByRole("button", { name: "Start orchestrator for alpha" }),
  );
  expect(onControl).toHaveBeenCalledWith("alpha", "start");
});

test("a running orchestrator with a known path offers Stop", async () => {
  const onControl = vi.fn();
  await setup({
    onControl,
    orchestrators: { alpha: { alive: true, repo_root: "/r/alpha", ...ctl } },
  });
  await userEvent.click(
    screen.getByRole("button", { name: "Stop orchestrator for alpha" }),
  );
  expect(onControl).toHaveBeenCalledWith("alpha", "stop");
});

test("an unknown path has no Start button and no path input in the chip menu", async () => {
  await setup({
    onControl: vi.fn(),
    orchestrators: {
      alpha: { alive: false, repo_root: null, suggested_root: "/g", ...ctl },
    },
  });
  expect(
    screen.queryByRole("button", { name: /Start orchestrator/ }),
  ).toBeNull();
  expect(screen.queryByLabelText(/Checkout path/)).toBeNull();
  expect(screen.queryByRole("textbox")).toBeNull();
});

test("a Tower that cannot control repos shows no Start or restart text", async () => {
  await setup({
    onControl: vi.fn(),
    orchestrators: {
      alpha: {
        alive: false,
        last_tick: null,
        last_error: null,
        repo_root: "/r/alpha",
      },
    },
  });
  expect(
    screen.queryByRole("button", { name: /Start orchestrator/ }),
  ).toBeNull();
  expect(screen.queryByText(/started without start\/stop support/)).toBeNull();
});

test("every chip menu links to its repo's card on the Orchestrators page", async () => {
  await setup();
  expect(
    screen.getByRole("link", { name: "Open alpha orchestrator" }),
  ).toHaveAttribute("href", "/orchestrators#alpha");
  expect(
    screen.getByRole("link", { name: "Open beta orchestrator" }),
  ).toHaveAttribute("href", "/orchestrators#beta");
});
