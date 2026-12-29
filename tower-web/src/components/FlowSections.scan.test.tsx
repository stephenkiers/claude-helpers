// What the Checks section says about finding the ticket's tests in the suite's output.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import type { FlowDetail as Detail } from "../types";
import { FlowOverviewSections } from "./FlowSections";

const assumed = {
  state: "assumed",
  missing: [],
  line: "Ticket tests: assumed passed",
  tooltip: "The tests passed, but their names were not seen in the output",
  hint: "Print test file names to let the flow confirm them",
};

const missing = {
  state: "missing",
  missing: ["tests/test_alpha.py"],
  line: "Ticket tests: not in the output: tests/test_alpha.py",
  tooltip: "The output lists other test files but not this one",
  hint: "",
};

function show(suiteScan?: typeof assumed | typeof missing) {
  const d = {
    name: "7-alpha-seven-aaaa",
    repo: "alpha",
    issue: 7,
    title: "Alpha seven",
    stage: "merge",
    status: "running",
    suite_scan: suiteScan,
  } as unknown as Detail;
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  render(
    <QueryClientProvider client={client}>
      <FlowOverviewSections d={d} repo="alpha" flow="7-alpha-seven-aaaa" />
    </QueryClientProvider>,
  );
  return within(screen.getByTestId("section-checks"));
}

beforeEach(() => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => new Response("{}", { status: 200 })),
  );
});

afterEach(() => vi.unstubAllGlobals());

test("an assumed pass is green, with the tooltip as title and the hint in view", () => {
  const checks = show(assumed);
  const scan = checks.getByTestId("suite-scan");
  expect(scan).toHaveAttribute("title", assumed.tooltip);
  expect(
    checks.getByText(/assumed passed/).closest('[class*="text-green-"]'),
  ).not.toBeNull();
  expect(checks.getByText(assumed.hint, { exact: false })).toBeVisible();
});

test("a missing file is amber and has no hint", () => {
  const checks = show(missing);
  const scan = checks.getByTestId("suite-scan");
  expect(scan).toHaveAttribute("title", missing.tooltip);
  expect(
    checks
      .getByText(/not in the output/)
      .closest('[class*="text-amber-"]'),
  ).not.toBeNull();
  expect(checks.queryByText(/print test file names/i)).toBeNull();
});

test("the scan line is described by its tooltip text, shown on focus", () => {
  const checks = show(assumed);
  const scan = checks.getByTestId("suite-scan");
  const describedBy = scan.getAttribute("aria-describedby");
  expect(describedBy).toBeTruthy();
  const tip = checks.getByTestId("suite-scan-tooltip");
  expect(tip).toHaveAttribute("id", describedBy);
  expect(tip).toHaveTextContent(assumed.tooltip);
  expect(tip.className).toContain("hidden");
  expect(tip.className).toContain("group-focus-within:block");
});

test("no tooltip means no description link", () => {
  const checks = show({ ...missing, tooltip: "" });
  const scan = checks.getByTestId("suite-scan");
  expect(scan).not.toHaveAttribute("aria-describedby");
  expect(checks.queryByTestId("suite-scan-tooltip")).toBeNull();
});

test("nothing shows when there is no scan", () => {
  const checks = show();
  expect(checks.queryByTestId("suite-scan")).toBeNull();
});
