// The Monitor page's Timings tab: which repos read slowly, and what each repo's status is.
import { screen } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { renderInRouter } from "../test-router";
import type { RepoTimings, Snapshot } from "../types";
import { Timings } from "./Timings";

const fast: RepoTimings = {
  tick_ms: 45,
  read_ms: 41,
  poll_secs: 5,
  threshold_ms: 500,
  slow: false,
};
const flagged: RepoTimings = {
  ...fast,
  tick_ms: 700,
  read_ms: 640,
  slow: true,
};
const unmeasured: RepoTimings = { ...fast, tick_ms: null, read_ms: null };

const NONE_SLOW = "No slow reads right now.";
const ALL_STOPPED = "No orchestrator is running, so nothing is being measured.";
const SOME_UNMEASURED = "Some repos have not been measured yet.";

type Repo = { row: RepoTimings; alive: boolean };

async function show(
  repos: Record<string, Repo>,
  { noTimings = false }: { noTimings?: boolean } = {},
) {
  const names = Object.keys(repos);
  const entries = Object.entries(repos);
  const snapshot: Snapshot = {
    repos: names,
    view: { repos: {} },
    flows: Object.fromEntries(names.map((n) => [n, []])),
    needs: { top: [], rest: {} },
    counts: {},
    orchestrators: Object.fromEntries(
      entries.map(([n, r]) => [
        n,
        { alive: r.alive, last_tick: null, last_error: null },
      ]),
    ),
    timings: noTimings
      ? undefined
      : {
          snapshot_ms: 38,
          repos: Object.fromEntries(entries.map(([n, r]) => [n, r.row])),
        },
  };
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => new Response(JSON.stringify(snapshot))),
  );
  return renderInRouter(<Timings />);
}

afterEach(() => {
  vi.unstubAllGlobals();
});

test("a slow repo is explained with its numbers and the command, and a healthy one is not called slow", async () => {
  const { container } = await show({
    alpha: { row: flagged, alive: true },
    beta: { row: fast, alive: true },
  });

  expect(
    await screen.findByRole("heading", { name: "Slow reads: alpha" }),
  ).toBeInTheDocument();
  expect(container).toHaveTextContent(
    "Reading flow status for alpha took 640 ms; the limit is 500 ms (10% of the 5 s between checks).",
  );
  expect(container).toHaveTextContent("python3 -m scripts.tower timings");
  expect(container).toHaveTextContent("alpha: slow");
  expect(container).toHaveTextContent(
    "beta: within the limit (41 ms of 500 ms)",
  );
  expect(screen.queryByRole("heading", { name: /beta/ })).toBeNull();
  expect(container).not.toHaveTextContent(
    /beta: slow|Reading flow status for beta/,
  );
  expect(container).not.toHaveTextContent(NONE_SLOW);
});

test("unmeasured and stopped repos each have their own status line", async () => {
  const { container } = await show({
    alpha: { row: unmeasured, alive: true },
    beta: { row: fast, alive: false },
  });

  await vi.waitFor(() =>
    expect(container).toHaveTextContent("alpha: not measured yet"),
  );
  expect(container).toHaveTextContent(
    "beta: orchestrator not running, so its numbers below are from its last run",
  );
  expect(screen.queryByRole("heading", { name: /^Slow reads:/ })).toBeNull();
});

test("with no repos reported, shows the snapshot line and no summary", async () => {
  const { container } = await show({});

  expect(await screen.findByText(/^Snapshot: /)).toBeInTheDocument();
  for (const sentence of [NONE_SLOW, ALL_STOPPED, SOME_UNMEASURED]) {
    expect(container).not.toHaveTextContent(sentence);
  }
  expect(screen.queryByRole("heading", { name: /^Slow reads:/ })).toBeNull();
});

test("with no timings at all, shows 'Snapshot: not yet measured' and no summary", async () => {
  const { container } = await show({}, { noTimings: true });

  expect(
    await screen.findByText("Snapshot: not yet measured"),
  ).toBeInTheDocument();
  for (const sentence of [NONE_SLOW, ALL_STOPPED, SOME_UNMEASURED]) {
    expect(container).not.toHaveTextContent(sentence);
  }
});

test.each<[string, Record<string, Repo>, string]>([
  [
    "all healthy",
    { alpha: { row: fast, alive: true }, beta: { row: fast, alive: true } },
    NONE_SLOW,
  ],
  [
    "all stopped",
    { alpha: { row: fast, alive: false }, beta: { row: fast, alive: false } },
    ALL_STOPPED,
  ],
  [
    "partly unmeasured",
    {
      alpha: { row: fast, alive: true },
      beta: { row: unmeasured, alive: true },
    },
    SOME_UNMEASURED,
  ],
])("with no slow repo and %s, says so", async (_name, repos, sentence) => {
  const { container } = await show(repos);

  expect(await screen.findByText(sentence)).toBeInTheDocument();
  for (const other of [NONE_SLOW, ALL_STOPPED, SOME_UNMEASURED]) {
    if (other !== sentence) expect(container).not.toHaveTextContent(other);
  }
  expect(screen.queryByRole("heading", { name: /^Slow reads:/ })).toBeNull();
});
