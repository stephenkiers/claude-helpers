// The Monitor page's Running tab: the running flows and the orchestrators of the shown repos.
import { act, screen, within } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { renderInRouter } from "../test-router";
import type { OrchestratorState, ReadableFlowRow, Snapshot } from "../types";
import { Running } from "./Running";

const fetchMock = vi.fn();

function flow(over: Partial<ReadableFlowRow> = {}): ReadableFlowRow {
  return {
    name: "7-add-thing",
    repo: "alpha",
    issue: 7,
    title: "Add the thing",
    stage: "implement",
    status: "running",
    in_state_secs: 100,
    stale: false,
    alive: true,
    ...over,
  };
}

function snap(over: Partial<Snapshot> = {}): Snapshot {
  return {
    repos: ["alpha"],
    view: { repos: {} },
    flows: { alpha: [] },
    needs: { top: [], rest: {} },
    counts: {},
    ...over,
  };
}

async function show(snapshot: Snapshot) {
  fetchMock.mockReset();
  fetchMock.mockImplementation(
    async () => new Response(JSON.stringify(snapshot)),
  );
  vi.stubGlobal("fetch", fetchMock);
  return renderInRouter(<Running />);
}

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

test("a running flow shows its link and stage, and its time ticks without a new request", async () => {
  vi.useFakeTimers();
  const { container } = await show(snap({ flows: { alpha: [flow()] } }));
  await act(() => vi.advanceTimersByTimeAsync(10));
  expect(
    container.querySelector('a[href="/flow/alpha/7-add-thing"]'),
  ).not.toBeNull();
  expect(container).toHaveTextContent("implement");
  expect(container).toHaveTextContent("1m 40s");
  const requests = fetchMock.mock.calls.length;

  await act(() => vi.advanceTimersByTimeAsync(3500));

  expect(container).toHaveTextContent(/1m 4[2-4]s/);
  expect(fetchMock.mock.calls).toHaveLength(requests);
});

test.each([
  ["a stale flow with no live process", { stale: true, alive: false }, 1],
  ["a flow with a live process", { stale: false, alive: true }, 0],
])("%s is marked accordingly", async (_name, over, marks) => {
  const { container } = await show(snap({ flows: { alpha: [flow(over)] } }));
  await screen.findByRole("heading", { name: "Running flows" });
  await vi.waitFor(() => expect(container).toHaveTextContent("implement"));
  expect(screen.queryAllByText(/no live process/)).toHaveLength(marks);
  expect(screen.queryByText("No flows are running.")).toBeNull();
  expect(
    screen.queryByRole("heading", { name: "Flows that could not be read" }),
  ).toBeNull();
});

test("an unreadable flow is listed with its error", async () => {
  const { container } = await show(
    snap({
      flows: {
        alpha: [
          {
            name: "9-broken",
            repo: "alpha",
            status: "unreadable",
            error: "state.json is not valid JSON",
          },
        ],
      },
    }),
  );
  expect(
    await screen.findByRole("heading", {
      name: "Flows that could not be read",
    }),
  ).toBeInTheDocument();
  expect(container).toHaveTextContent("9-broken");
  expect(container).toHaveTextContent("state.json is not valid JSON");
});

test("says when no flows are running", async () => {
  await show(snap());
  expect(await screen.findByText("No flows are running.")).toBeInTheDocument();
});

/** The largest block around one orchestrator link that holds no other repo's link. */
function entryOf(link: HTMLElement): HTMLElement {
  let el = link;
  while (
    el.parentElement &&
    within(el.parentElement).queryAllByRole("link", {
      name: "Open orchestrator",
    }).length === 1
  ) {
    el = el.parentElement;
  }
  return el;
}

test("lists the orchestrators of shown repos, each with a link and no control button", async () => {
  const tick = new Date(Date.now() - 3 * 86_400_000).toISOString();
  const orch = (over: Partial<OrchestratorState>): OrchestratorState => ({
    alive: false,
    last_tick: tick,
    last_error: null,
    controllable: true,
    ...over,
  });
  const { container } = await show(
    snap({
      repos: ["alpha", "beta", "gamma", "delta"],
      view: { repos: { delta: { shown: false } } },
      orchestrators: {
        alpha: orch({ alive: true }),
        beta: orch({ last_error: "tick blew up" }),
        gamma: orch({}),
        delta: orch({ alive: true, last_error: "hidden failure" }),
      },
    }),
  );
  expect(
    await screen.findByRole("heading", { name: "Orchestrators" }),
  ).toBeInTheDocument();
  const links = await screen.findAllByRole("link", {
    name: "Open orchestrator",
  });
  expect(links.map((l) => l.getAttribute("href"))).toEqual([
    "/orchestrators#alpha",
    "/orchestrators#beta",
    "/orchestrators#gamma",
  ]);
  const [alpha, beta, gamma] = links.map(entryOf);
  expect(alpha).toHaveTextContent("alpha");
  expect(alpha).toHaveTextContent("running");
  expect(beta).toHaveTextContent("beta");
  expect(beta).toHaveTextContent("errored");
  expect(beta).toHaveTextContent("tick blew up");
  expect(gamma).toHaveTextContent("gamma");
  expect(gamma).toHaveTextContent("stopped");
  for (const entry of [alpha, beta, gamma]) {
    expect(entry).toHaveTextContent(/3 ?d( 0h)? ago/);
  }
  expect(container).not.toHaveTextContent(/delta|hidden failure/);
  // The only buttons are those of beta's error notice.
  const buttons = within(beta as HTMLElement).getAllByRole("button");
  expect(buttons.map((b) => b.textContent)).toEqual([
    "Copy Claude prompt",
    "Dismiss",
  ]);
  expect(screen.getAllByRole("button")).toEqual(buttons);
});

test("says when no repo is shown", async () => {
  await show(snap({ view: { repos: { alpha: { shown: false } } } }));
  expect(await screen.findByText("No repos shown.")).toBeInTheDocument();
});
