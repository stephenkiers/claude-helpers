import {
  createMemoryHistory,
  createRootRoute,
  createRoute,
  createRouter,
  RouterProvider,
} from "@tanstack/react-router";
import { createEvent, fireEvent, render, screen } from "@testing-library/react";
import type { ReactNode } from "react";
import { expect, test, vi } from "vitest";
import { AppLink } from "./AppLink";

async function show(ui: ReactNode) {
  const root = createRootRoute({ component: () => <>{ui}</> });
  const ticket = createRoute({
    getParentRoute: () => root,
    path: "/ticket/$n",
  });
  const history = createMemoryHistory({ initialEntries: ["/"] });
  const router = createRouter({
    routeTree: root.addChildren([ticket]),
    history,
  });
  await router.load();
  render(<RouterProvider router={router} />);
  return history;
}

/** Click the link; true when the app took the click, false when it was left to the browser. */
function click(init: MouseEventInit = {}): boolean {
  const link = screen.getByRole("link");
  const ev = createEvent.click(link, { button: 0, ...init });
  let taken = false;
  // Read the app's decision, then stop jsdom from trying to navigate.
  const stop = (e: Event) => {
    taken = e.defaultPrevented;
    e.preventDefault();
  };
  window.addEventListener("click", stop, { once: true });
  fireEvent(link, ev);
  window.removeEventListener("click", stop);
  return taken;
}

test("a plain click pushes the full href to the router", async () => {
  const history = await show(
    <AppLink href="/ticket/5?tab=journal">go</AppLink>,
  );
  expect(click()).toBe(true);
  expect(history.location.href).toBe("/ticket/5?tab=journal");
  expect(history.length).toBe(2);
});

test("modified and middle clicks are left to the browser", async () => {
  const history = await show(<AppLink href="/ticket/5">go</AppLink>);
  for (const init of [
    { metaKey: true },
    { ctrlKey: true },
    { shiftKey: true },
    { altKey: true },
    { button: 1 },
  ])
    expect(click(init)).toBe(false);
  expect(history.location.href).toBe("/");
});

test.each([
  ["an external link", { href: "https://github.com/o/r/issues/5" }],
  ["a link to another host", { href: "//example.com/x" }],
  ["a link with a target", { href: "/ticket/5", target: "_blank" }],
])("%s is left to the browser", async (_name, props) => {
  const history = await show(<AppLink {...props}>go</AppLink>);
  expect(click()).toBe(false);
  expect(history.location.href).toBe("/");
});

test("without a router it is a normal link, with no warning", () => {
  const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
  render(<AppLink href="/ticket/5">go</AppLink>);
  expect(screen.getByRole("link")).toHaveAttribute("href", "/ticket/5");
  expect(click()).toBe(false);
  expect(warn).not.toHaveBeenCalled();
  warn.mockRestore();
});
