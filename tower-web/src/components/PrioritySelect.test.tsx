// Tests for PrioritySelect.tsx (test 40 from plan)
//
// Props: {repo, issue, value: Priority, onChosen?(p)}
// Sends set_priority command and handles optimistic updates.
// Accessible label is "Priority for #N".
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, test, vi } from "vitest";
import type { Priority } from "../types";
import { PrioritySelect } from "./PrioritySelect";

const fetchMock = vi.fn();

function setup(props: {
  repo: string;
  issue: number;
  value: Priority;
  onChosen?: (p: Priority) => void;
}) {
  fetchMock.mockReset();
  fetchMock.mockImplementation(async (url: string, init?: RequestInit) => {
    if (String(url) === "/api/command" && init?.method === "POST") {
      return new Response(JSON.stringify({ id: "cmd1" }), { status: 200 });
    }
    return new Response(JSON.stringify({}), { status: 200 });
  });
  vi.stubGlobal("fetch", fetchMock);

  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  render(
    <QueryClientProvider client={client}>
      <PrioritySelect {...props} />
    </QueryClientProvider>,
  );
}

test("PrioritySelect is labeled Priority for #N", () => {
  setup({ repo: "alpha", issue: 13, value: "normal" });
  expect(
    screen.getByRole("combobox", { name: /Priority for #13/ }),
  ).toBeInTheDocument();
});

test("sending set_priority with chosen value", async () => {
  const onChosen = vi.fn();
  setup({
    repo: "alpha",
    issue: 13,
    value: "normal",
    onChosen,
  });
  const select = screen.getByRole("combobox");
  await userEvent.selectOptions(select, "high");
  expect(onChosen).toHaveBeenCalledWith("high");
  await waitFor(() => {
    const posts = fetchMock.mock.calls
      .filter((c) => String(c[0]) === "/api/command")
      .map((c) => JSON.parse(String((c[1] as RequestInit).body)));
    expect(posts).toContainEqual({
      repo: "alpha",
      kind: "set_priority",
      payload: { issue: 13, priority: "high" },
    });
  });
});
