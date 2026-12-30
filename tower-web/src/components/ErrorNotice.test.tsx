// The one error notice (#1564), and a failed command's dismiss.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, test, vi } from "vitest";
import { errorCommand } from "../claudePrompts";
import { ErrorNotice } from "./ErrorNotice";
import { PrioritySelect } from "./PrioritySelect";

afterEach(() => vi.unstubAllGlobals());

const PLACE = { kind: "repo", repo: "alpha" } as const;

test("shows the message, what is blocked and both buttons with no provider around it", () => {
  const run = vi.fn();
  render(
    <ErrorNotice
      message="It broke"
      doing="Saving a filter"
      blocked="Saving is off."
      place={PLACE}
      dismiss={{ kind: "reset", run }}
    />,
  );
  expect(screen.getByRole("alert")).toHaveTextContent("It broke");
  expect(screen.getByText("Saving is off.")).toBeVisible();
  expect(
    screen.getByRole("button", { name: "Copy Claude prompt" }),
  ).toBeVisible();
  expect(screen.getByText(/this command has no cd/)).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "Dismiss" }));
  expect(run).toHaveBeenCalledTimes(1);
});

test("a refused clipboard shows the command that would have been copied", async () => {
  const user = userEvent.setup();
  vi.spyOn(navigator.clipboard, "writeText").mockRejectedValue(new Error("no"));
  render(
    <ErrorNotice
      message="It broke"
      doing="Saving a filter"
      place={PLACE}
      dismiss={{ kind: "hide", id: "x" }}
    />,
  );
  await user.click(screen.getByRole("button", { name: "Copy Claude prompt" }));
  const { command } = errorCommand({
    message: "It broke",
    doing: "Saving a filter",
    place: PLACE,
    secrets: [],
  });
  expect(await screen.findByLabelText("Command to copy")).toHaveValue(command);
});

test("a dismissed error stays away after a remount, and another message shows", () => {
  const notice = (message: string) => (
    <ErrorNotice
      message={message}
      doing="Loading"
      place={PLACE}
      dismiss={{ kind: "hide", id: "x" }}
    />
  );
  const first = render(notice("one"));
  fireEvent.click(screen.getByRole("button", { name: "Dismiss" }));
  expect(screen.queryByRole("alert")).toBeNull();
  first.unmount();
  render(notice("one"));
  expect(screen.queryByRole("alert")).toBeNull();
  render(notice("two"));
  expect(screen.getByRole("alert")).toHaveTextContent("two");
});

test("a failed command stays dismissed after a remount, and a new failure shows", async () => {
  const fetchMock = vi.fn(
    async () =>
      new Response(JSON.stringify({ error: "refused" }), { status: 409 }),
  );
  vi.stubGlobal("fetch", fetchMock);
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  const ui = (
    <QueryClientProvider client={client}>
      <PrioritySelect repo="alpha" issue={12} value={30} />
    </QueryClientProvider>
  );
  const first = render(ui);
  await userEvent.selectOptions(screen.getByRole("combobox"), "65");
  expect(await screen.findByRole("alert")).toHaveTextContent("refused");
  const calls = fetchMock.mock.calls.length;
  await userEvent.click(screen.getByRole("button", { name: "Dismiss" }));
  expect(screen.queryByRole("alert")).toBeNull();
  expect(fetchMock.mock.calls.length).toBe(calls);
  first.unmount();
  render(ui);
  expect(screen.queryByRole("alert")).toBeNull();
  await userEvent.selectOptions(screen.getByRole("combobox"), "65");
  expect(await screen.findByRole("alert")).toHaveTextContent("refused");
});

test("a dismissed error leaves its fallback, which is not shown before", () => {
  render(
    <ErrorNotice
      message="It broke"
      doing="Loading"
      place={PLACE}
      dismiss={{ kind: "hide", id: "with fallback" }}
      fallback={<p>Nothing here.</p>}
    />,
  );
  expect(screen.queryByText("Nothing here.")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Dismiss" }));
  expect(screen.queryByRole("alert")).toBeNull();
  expect(screen.getByText("Nothing here.")).toBeVisible();
});
