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
//   show/hide: "Hide <repo> from Needs you" when shown, "Show <repo> in Needs you" when hidden
//   pause:     "Pause new launches for <repo>" when running, "Resume launches for <repo>" when paused
// Optional `orchestrators` (snapshot.orchestrators): a repo whose orchestrator is not alive, or reported an
// error, shows that on its chip.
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
  await userEvent.click(
    screen.getByRole("button", { name: "Hide alpha on all tabs" }),
  );
  expect(onToggleShown).toHaveBeenCalledWith("alpha", false);
});

test("a hidden repo offers Show and showing it reports shown=true", async () => {
  const { onToggleShown } = setup();
  expect(
    screen.queryByRole("button", { name: "Hide beta on all tabs" }),
  ).toBeNull();
  await userEvent.click(
    screen.getByRole("button", { name: "Show beta on all tabs" }),
  );
  expect(onToggleShown).toHaveBeenCalledWith("beta", true);
});

test("a repo with no view entry counts as shown", () => {
  setup({ view: { repos: {} } });
  expect(
    screen.getByRole("button", { name: "Hide beta on all tabs" }),
  ).toBeInTheDocument();
});

test("pause reports paused=true for a running repo", async () => {
  const { onTogglePause } = setup();
  await userEvent.click(
    screen.getByRole("button", { name: "Pause new launches for beta" }),
  );
  expect(onTogglePause).toHaveBeenCalledWith("beta", true);
});

test("a paused repo offers Resume and reports paused=false", async () => {
  const { onTogglePause } = setup();
  await userEvent.click(
    screen.getByRole("button", { name: "Resume launches for alpha" }),
  );
  expect(onTogglePause).toHaveBeenCalledWith("alpha", false);
});

test("a repo whose orchestrator is down or failing says so on its chip", () => {
  setup({
    orchestrators: {
      alpha: { alive: false, last_tick: null, last_error: null },
      beta: { alive: true, last_tick: null, last_error: "tick blew up" },
    },
  });
  expect(
    screen.getByText(/orchestrator not running\. See the notice/),
  ).toBeInTheDocument();
  expect(
    screen.getByText(/orchestrator error: tick blew up/),
  ).toBeInTheDocument();
});

test("a healthy orchestrator adds no note", () => {
  setup({
    orchestrators: {
      alpha: { alive: true, last_tick: null, last_error: null },
    },
  });
  expect(screen.queryByText(/orchestrator/)).toBeNull();
});

test("the eye button toggles a repo without opening the menu", async () => {
  const { onToggleShown } = setup();
  await userEvent.click(screen.getByRole("button", { name: "Hide alpha" }));
  expect(onToggleShown).toHaveBeenCalledWith("alpha", false);
  await userEvent.click(screen.getByRole("button", { name: "Show beta" }));
  expect(onToggleShown).toHaveBeenCalledWith("beta", true);
});

test("a stopped orchestrator with a remembered checkout starts in one click", async () => {
  const onControl = vi.fn();
  setup({
    onControl,
    orchestrators: {
      alpha: {
        alive: false,
        last_tick: null,
        last_error: null,
        repo_root: "/r/alpha",
        controllable: true,
      },
    },
  });
  await userEvent.click(
    screen.getByRole("button", { name: "Start orchestrator for alpha" }),
  );
  expect(onControl).toHaveBeenCalledWith("alpha", "start", undefined);
});

test("a repo Tower has not run asks for its checkout path before starting", async () => {
  const onControl = vi.fn();
  setup({
    onControl,
    orchestrators: {
      alpha: {
        alive: false,
        last_tick: null,
        last_error: null,
        repo_root: null,
        suggested_root: "/guess/alpha",
        controllable: true,
      },
    },
  });
  expect(screen.getByLabelText("Checkout path for alpha")).toHaveValue(
    "/guess/alpha",
  );
  await userEvent.click(
    screen.getByRole("button", { name: "Start orchestrator for alpha" }),
  );
  expect(onControl).toHaveBeenCalledWith("alpha", "start", "/guess/alpha");
});

test("a running orchestrator offers Stop", async () => {
  const onControl = vi.fn();
  setup({
    onControl,
    orchestrators: {
      alpha: {
        alive: true,
        last_tick: null,
        last_error: null,
        controllable: true,
      },
    },
  });
  await userEvent.click(
    screen.getByRole("button", { name: "Stop orchestrator for alpha" }),
  );
  expect(onControl).toHaveBeenCalledWith("alpha", "stop", undefined);
});

test("a Tower that cannot start repos says how to restart it", () => {
  setup({
    onControl: vi.fn(),
    orchestrators: {
      alpha: {
        alive: false,
        last_tick: null,
        last_error: null,
        suggested_root: "/guess/alpha",
      },
    },
  });
  expect(
    screen.getByText(/started without start\/stop support/),
  ).toBeInTheDocument();
  expect(
    screen.getByText(/--repo alpha --repo-root \/guess\/alpha/),
  ).toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: "Start orchestrator for alpha" }),
  ).toBeNull();
});
