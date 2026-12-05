import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import { beforeEach, expect, test, vi } from "vitest";
import { Precedents } from "./Precedents";

function d(n: number, kind: string, took: boolean | null) {
  return {
    key: `${n}:q${n}:t`,
    ts: "2026-12-01T10:00:00+00:00",
    issue: n,
    kind,
    themes: [],
    question: `Extra question ${n}?`,
    answer_text: "A",
    source: "human",
    retired: false,
    took_recommendation: took,
  };
}

const ROWS = [
  d(1, "design", true),
  d(2, "design", false),
  d(3, "design", true),
  d(4, "risk", null),
];

beforeEach(() => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: unknown) => {
      const body = String(url).startsWith("/api/snapshot")
        ? {
            repos: ["alpha"],
            view: { repos: {} },
            flows: {},
            needs: { top: [], rest: {} },
            counts: {},
          }
        : ROWS;
      return new Response(JSON.stringify(body), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    }),
  );
});

test("shows the recommendation per row and a hit rate per kind", async () => {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  render(
    <QueryClientProvider client={client}>
      <Precedents />
    </QueryClientProvider>,
  );
  const list = await screen.findByRole("list", {
    name: /recommendation hit rate/i,
  });
  const items = within(list).getAllByRole("listitem");
  expect(items).toHaveLength(1);
  expect(items[0]?.textContent).toContain("design");
  expect(items[0]?.textContent).toContain("2 of 3");
  expect(screen.getAllByText("Took the recommendation")).toHaveLength(2);
  expect(screen.getAllByText("Chose differently")).toHaveLength(1);
});
