import { render, screen, within } from "@testing-library/react";
import { beforeEach, expect, test, vi } from "vitest";
import { App } from "./App";

beforeEach(() => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => new Response("{}", { status: 500 })),
  );
});

test("renders the three tabs and no Tower heading", async () => {
  render(<App />);
  const nav = await screen.findByRole("navigation");
  for (const name of ["Needs you", "Board", "Precedents"]) {
    expect(within(nav).getByRole("link", { name })).toBeInTheDocument();
  }
  expect(within(nav).queryByRole("link", { name: "Disk" })).toBeNull();
  expect(
    within(nav).queryByRole("link", { name: /orchestrators/i }),
  ).toBeNull();
  expect(screen.queryByRole("heading", { name: "Tower" })).toBeNull();
});

test("layout is full width", async () => {
  const { container } = render(<App />);
  await screen.findByRole("navigation");
  expect(container.innerHTML).not.toContain("max-w-4xl");
});

test("the gear is the first item of the top bar and links to /orchestrators", async () => {
  render(<App />);
  const gear = await screen.findByRole("link", {
    name: "Manage orchestrators",
  });
  expect(gear).toHaveAttribute("href", "/orchestrators");
  expect(gear).toHaveAttribute("title", "Manage orchestrators");
  expect(screen.getByTestId("top-bar").firstElementChild).toBe(gear);
});

test("navigating to /orchestrators renders the Orchestrators page", async () => {
  render(<App />);
  const gear = await screen.findByRole("link", {
    name: "Manage orchestrators",
  });
  gear.click();
  expect(
    await screen.findByRole("heading", { name: "Orchestrators" }),
  ).toBeInTheDocument();
});
