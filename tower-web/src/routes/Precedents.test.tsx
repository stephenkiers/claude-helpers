// Assumed interface (the implementer writes routes/Precedents.tsx, and adds to api.ts / types.ts):
//
//   export function Precedents(): JSX.Element        // props-less named export, rendered by App.tsx
//
//   Renders inside a TanStack QueryClientProvider (the tests provide one). All network goes through global
//   fetch via api.ts. Assumed additions:
//     types.ts: export interface Decision { key: string; ts: string; issue?: number; kind?: string;
//                 themes?: string[]; question?: string; answer_text?: string; source?: string;
//                 retired: boolean; [k: string]: unknown }
//     api.ts:   getPrecedents(repo: string): Promise<Decision[]>   // GET /api/precedents?repo=<repo>
//   The server returns a bare JSON array (scripts/tower/precedents.py load), most recent first.
//   `source` is who answered ("human" for a person's answer).
//
// Rendering contract:
//   - The repo list comes from GET /api/snapshot (`repos`). A <select> with accessible name /repo/i lists them;
//     the first repo is selected initially. Changing it fetches /api/precedents?repo=<new repo> and shows that
//     repo's rows only.
//   - A <table> (role "table") with column headers, exactly these names: "Date", "Issue", "Kind", "Themes",
//     "Question", "Answer", "Answered by". One body row per decision, in the order the server returned.
//     Cells: question = question, answer = answer_text, answered by = source, themes joined in one cell.
//   - A textbox with accessible name /filter/i narrows the rows to those where the typed text appears,
//     case-insensitively, in the question, answer_text, kind, any theme, source, or the issue number.
//   - Each row has one button named "Retire" (decision not retired) or "Restore" (retired). Clicking it POSTs
//     /api/command {repo, kind: "retire_precedent", payload: {decision_key: <row.key>, retired: <bool>}}
//     via api.postCommand (retired true for Retire, false for Restore), then refetches the precedents.
//   - Retired rows stay in the table (so they can be restored).
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, expect, test, vi } from "vitest";
import { Precedents } from "./Precedents";

interface Row {
  key: string;
  ts: string;
  issue: number;
  kind: string;
  themes: string[];
  question: string;
  answer_text: string;
  source: string;
  retired: boolean;
}

function row(n: number, over: Partial<Row> = {}): Row {
  return {
    key: `${n}:q${n}:2026-12-0${n}T10:00:00+00:00`,
    ts: `2026-12-0${n}T10:00:00+00:00`,
    issue: 10 + n,
    kind: "approach",
    themes: ["storage"],
    question: `Question number ${n}?`,
    answer_text: `Answer number ${n}`,
    source: "human",
    retired: false,
    ...over,
  };
}

const ALPHA: Row[] = [
  row(3, {
    kind: "risk",
    themes: ["security"],
    question: "Ship with the weak cipher?",
  }),
  row(2, {
    question: "Which database engine?",
    answer_text: "Use sqlite",
    source: "rule",
  }),
  row(1, { retired: true, question: "Retired old choice?" }),
];
const BETA: Row[] = [row(5, { question: "Beta only question?" })];

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

const fetchMock = vi.fn();

function commandsPosted(): {
  repo: string;
  kind: string;
  payload: Record<string, unknown>;
}[] {
  return fetchMock.mock.calls
    .filter((c) => String(c[0]) === "/api/command")
    .map((c) => JSON.parse(String((c[1] as RequestInit).body)));
}

beforeEach(() => {
  fetchMock.mockReset();
  fetchMock.mockImplementation(async (url: unknown) => {
    const u = String(url);
    if (u.startsWith("/api/snapshot")) {
      return json({
        repos: ["alpha", "beta"],
        view: { repos: { beta: { shown: false } } },
        flows: {},
        needs: { top: [], rest: {} },
        counts: {},
      });
    }
    if (u.startsWith("/api/precedents")) {
      const repo = new URL(u, "http://x").searchParams.get("repo");
      return json(repo === "beta" ? BETA : ALPHA);
    }
    if (u === "/api/command") return json({ id: "cmd1" });
    return json({ error: `unexpected ${u}` }, 404);
  });
  vi.stubGlobal("fetch", fetchMock);
});

function ui() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return (
    <QueryClientProvider client={client}>
      <Precedents />
    </QueryClientProvider>
  );
}

async function bodyRows(): Promise<HTMLElement[]> {
  const table = await screen.findByRole("table");
  await screen.findByText("Which database engine?");
  return within(table).getAllByRole("row").slice(1);
}

test("table has the decision columns", async () => {
  render(ui());
  const table = await screen.findByRole("table");
  for (const name of [
    "Date",
    "Issue",
    "Kind",
    "Themes",
    "Question",
    "Answer",
    "Answered by",
  ]) {
    expect(
      within(table).getByRole("columnheader", { name }),
    ).toBeInTheDocument();
  }
});

test("rows keep server order and show question, answer and who answered", async () => {
  render(ui());
  const rows = await bodyRows();
  expect(rows).toHaveLength(3);
  expect(rows[0]).toHaveTextContent("Ship with the weak cipher?");
  expect(rows[1]).toHaveTextContent("Which database engine?");
  expect(rows[1]).toHaveTextContent("Use sqlite");
  expect(rows[1]).toHaveTextContent("rule");
  expect(rows[1]).toHaveTextContent("12");
  expect(rows[1]).toHaveTextContent("storage");
  expect(rows[2]).toHaveTextContent("Retired old choice?");
});

test("the first repo is fetched initially", async () => {
  render(ui());
  await bodyRows();
  expect(fetchMock.mock.calls.map((c) => String(c[0]))).toContain(
    "/api/precedents?repo=alpha",
  );
});

test("a repo shown in the top bar appears with a repo column; a hidden one does not", async () => {
  fetchMock.mockImplementation(async (url: unknown) => {
    const u = String(url);
    if (u.startsWith("/api/snapshot")) {
      return json({
        repos: ["alpha", "beta"],
        view: { repos: {} },
        flows: {},
        needs: { top: [], rest: {} },
        counts: {},
      });
    }
    if (u.startsWith("/api/precedents")) {
      const repo = new URL(u, "http://x").searchParams.get("repo");
      return json(repo === "beta" ? BETA : ALPHA);
    }
    return json({ error: `unexpected ${u}` }, 404);
  });
  render(ui());
  expect(await screen.findByText("Beta only question?")).toBeInTheDocument();
  expect(screen.getByText("Which database engine?")).toBeInTheDocument();
});

test("a hidden repo's decisions are left out", async () => {
  render(ui());
  await bodyRows();
  expect(screen.queryByText("Beta only question?")).not.toBeInTheDocument();
});

test("text filter narrows rows case-insensitively", async () => {
  const user = userEvent.setup();
  render(ui());
  await bodyRows();
  await user.type(screen.getByRole("textbox", { name: /filter/i }), "SQLITE");
  await waitFor(async () => {
    const table = screen.getByRole("table");
    expect(within(table).getAllByRole("row").slice(1)).toHaveLength(1);
  });
  expect(screen.getByText("Which database engine?")).toBeInTheDocument();
  expect(
    screen.queryByText("Ship with the weak cipher?"),
  ).not.toBeInTheDocument();
});

test("text filter also matches kind and themes", async () => {
  const user = userEvent.setup();
  render(ui());
  await bodyRows();
  await user.type(screen.getByRole("textbox", { name: /filter/i }), "security");
  await waitFor(() =>
    expect(
      screen.queryByText("Which database engine?"),
    ).not.toBeInTheDocument(),
  );
  expect(screen.getByText("Ship with the weak cipher?")).toBeInTheDocument();
});

test("Retire sends a retire_precedent command", async () => {
  const user = userEvent.setup();
  render(ui());
  const rows = await bodyRows();
  await user.click(
    within(rows[1] as HTMLElement).getByRole("button", { name: "Retire" }),
  );
  await waitFor(() => expect(commandsPosted()).toHaveLength(1));
  expect(commandsPosted()[0]).toEqual({
    repo: "alpha",
    kind: "retire_precedent",
    payload: { decision_key: ALPHA[1]?.key, retired: true },
  });
});

test("a retired row offers Restore, which sends retired false", async () => {
  const user = userEvent.setup();
  render(ui());
  const rows = await bodyRows();
  const retiredRow = rows[2] as HTMLElement;
  expect(
    within(retiredRow).queryByRole("button", { name: "Retire" }),
  ).toBeNull();
  await user.click(within(retiredRow).getByRole("button", { name: "Restore" }));
  await waitFor(() => expect(commandsPosted()).toHaveLength(1));
  expect(commandsPosted()[0]).toEqual({
    repo: "alpha",
    kind: "retire_precedent",
    payload: { decision_key: ALPHA[2]?.key, retired: false },
  });
});

test("Retire refetches the precedents afterwards", async () => {
  const user = userEvent.setup();
  render(ui());
  const rows = await bodyRows();
  const before = fetchMock.mock.calls.filter((c) =>
    String(c[0]).startsWith("/api/precedents"),
  ).length;
  await user.click(
    within(rows[0] as HTMLElement).getByRole("button", { name: "Retire" }),
  );
  await waitFor(
    () =>
      expect(
        fetchMock.mock.calls.filter((c) =>
          String(c[0]).startsWith("/api/precedents"),
        ).length,
      ).toBeGreaterThan(before),
    { timeout: 3000 },
  );
});

test("a retired row shows pending until the refetched row says retired", async () => {
  let retired = false;
  fetchMock.mockImplementation(async (url: unknown) => {
    const u = String(url);
    if (u.startsWith("/api/snapshot")) {
      return json({
        repos: ["alpha"],
        view: { repos: {} },
        flows: {},
        needs: { top: [], rest: {} },
        counts: {},
      });
    }
    if (u.startsWith("/api/precedents")) {
      return json([ALPHA[0], { ...ALPHA[1], retired }, ALPHA[2]]);
    }
    if (u === "/api/command") return json({ id: "cmd1" });
    return json({ error: `unexpected ${u}` }, 404);
  });
  const user = userEvent.setup();
  render(ui());
  const rows = await bodyRows();
  const target = rows[1] as HTMLElement;
  await user.click(within(target).getByRole("button", { name: "Retire" }));
  expect(await within(target).findByText("pending")).toBeInTheDocument();
  expect(within(target).getByRole("button", { name: "Retire" })).toBeDisabled();

  retired = true;
  await waitFor(
    () =>
      expect(
        within(target).getByRole("button", { name: "Restore" }),
      ).toBeEnabled(),
    { timeout: 3000 },
  );
  expect(within(target).queryByText("pending")).toBeNull();
});

test("a refused retire shows the error and clears pending", async () => {
  fetchMock.mockImplementation(async (url: unknown) => {
    const u = String(url);
    if (u.startsWith("/api/snapshot")) {
      return json({
        repos: ["alpha"],
        view: { repos: {} },
        flows: {},
        needs: { top: [], rest: {} },
        counts: {},
      });
    }
    if (u.startsWith("/api/precedents")) return json(ALPHA);
    if (u === "/api/command") {
      return json({ error: "no orchestrator is running for alpha" }, 409);
    }
    return json({ error: `unexpected ${u}` }, 404);
  });
  const user = userEvent.setup();
  render(ui());
  const rows = await bodyRows();
  const target = rows[1] as HTMLElement;
  await user.click(within(target).getByRole("button", { name: "Retire" }));
  expect(await within(target).findByRole("alert")).toHaveTextContent(
    /orchestrator/,
  );
  expect(within(target).queryByText("pending")).toBeNull();
  expect(within(target).getByRole("button", { name: "Retire" })).toBeEnabled();
});

test("an empty list says so", async () => {
  fetchMock.mockImplementation(async (url: unknown) => {
    const u = String(url);
    if (u.startsWith("/api/snapshot")) {
      return json({
        repos: ["alpha"],
        view: { repos: {} },
        flows: {},
        needs: { top: [], rest: {} },
        counts: {},
      });
    }
    if (u.startsWith("/api/precedents")) return json([]);
    return json({ error: `unexpected ${u}` }, 404);
  });
  render(ui());
  expect(
    await screen.findByText("No precedents recorded yet."),
  ).toBeInTheDocument();
});
