// The options a page sets when it shows the stop's controls and questions somewhere else.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import type { FlowDetail as Detail } from "../types";
import { FlowOverviewSections } from "./FlowSections";

const d = {
  name: "7-alpha-seven-aaaa",
  repo: "alpha",
  issue: 7,
  title: "Alpha seven",
  stage: "implement",
  status: "stopped",
  branch: "flow3/7-alpha-seven",
  worktree: "/work/alpha-7",
  stop: { cls: "refused", reason: "It stopped", stage: "implement" },
  open_questions: [{ id: "q1", stage: "plan", decision: "Which way?" }],
} as unknown as Detail;

function show(props: { stopActions?: boolean; answerHref?: string }) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return render(
    <QueryClientProvider client={client}>
      <FlowOverviewSections
        d={d}
        repo="alpha"
        flow="7-alpha-seven-aaaa"
        {...props}
      />
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => new Response("{}", { status: 200 })),
  );
});

afterEach(() => vi.unstubAllGlobals());

test("stopActions false hides the stop's controls and keeps its reason", () => {
  const plain = show({});
  expect(screen.getByRole("button", { name: /resume/i })).toBeVisible();
  plain.unmount();
  show({ stopActions: false });
  expect(screen.queryByRole("button", { name: /resume/i })).toBeNull();
  expect(screen.getByText(/It stopped/)).toBeInTheDocument();
});

test("Answer in Needs you goes to the Needs you page unless the page says where", () => {
  const plain = show({});
  const link = () => screen.getByRole("link", { name: "Answer in Needs you" });
  expect(link()).toHaveAttribute("href", "/");
  plain.unmount();
  show({ answerHref: "/ticket/alpha/7?tab=needs" });
  expect(link()).toHaveAttribute("href", "/ticket/alpha/7?tab=needs");
});
