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
  disabled?: boolean;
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
  setup({ repo: "alpha", issue: 13, value: 30 });
  expect(
    screen.getByRole("combobox", { name: /Priority for #13/ }),
  ).toBeInTheDocument();
});

test("sending set_priority with chosen value", async () => {
  const onChosen = vi.fn();
  setup({
    repo: "alpha",
    issue: 13,
    value: 30,
    onChosen,
  });
  const select = screen.getByRole("combobox");
  await userEvent.selectOptions(select, "65");
  expect(onChosen).toHaveBeenCalledWith(65);
  await waitFor(() => {
    const posts = fetchMock.mock.calls
      .filter((c) => String(c[0]) === "/api/command")
      .map((c) => JSON.parse(String((c[1] as RequestInit).body)));
    expect(posts).toContainEqual({
      repo: "alpha",
      kind: "set_priority",
      payload: { issue: 13, priority: 65 },
    });
  });
});

test("disabled turns the select off", () => {
  setup({ repo: "alpha", issue: 13, value: 30, disabled: true });
  expect(screen.getByRole("combobox")).toBeDisabled();
});

test("reused for another ticket, it shows that ticket's value and reports a failure for the ticket it sent", async () => {
  let fail = false;
  fetchMock.mockReset();
  fetchMock.mockImplementation(async (url: string, init?: RequestInit) => {
    const u = String(url);
    if (u === "/api/command" && init?.method === "POST") {
      return new Response(JSON.stringify({ id: "cmd1" }), { status: 200 });
    }
    if (u.startsWith("/api/command?")) {
      return new Response(
        JSON.stringify({ id: "cmd1", status: fail ? "error" : "pending" }),
        { status: 200 },
      );
    }
    return new Response(JSON.stringify({}), { status: 200 });
  });
  vi.stubGlobal("fetch", fetchMock);
  const onFailed = vi.fn();
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  const ui = (issue: number) => (
    <QueryClientProvider client={client}>
      <PrioritySelect
        repo="alpha"
        issue={issue}
        value={30}
        onFailed={onFailed}
      />
    </QueryClientProvider>
  );
  const { rerender } = render(ui(13));
  await userEvent.selectOptions(screen.getByRole("combobox"), "65");
  expect(screen.getByRole("combobox")).toHaveValue("65");

  // The panel now shows #14: #13's optimistic choice does not carry over.
  rerender(ui(14));
  expect(screen.getByRole("combobox", { name: /#14/ })).toHaveValue("30");

  fail = true;
  await waitFor(() => expect(onFailed).toHaveBeenCalledWith("alpha", 13), {
    timeout: 3000,
  });
  expect(onFailed).not.toHaveBeenCalledWith("alpha", 14);
  expect(screen.getByRole("combobox", { name: /#14/ })).toHaveValue("30");
});

// Spec 16 (#1129): a number that is not a preset is shown as itself next to the four presets,
// and choosing a preset sends a number.
test("value 70 is selected as its own option beside the four presets", () => {
  setup({ repo: "alpha", issue: 13, value: 70 });
  const select = screen.getByRole("combobox") as HTMLSelectElement;
  expect(select).toHaveValue("70");
  const labels = [...select.options].map((o) => o.textContent);
  expect(labels).toEqual(
    expect.arrayContaining([
      "urgent (100)",
      "high (65)",
      "normal (30)",
      "low (10)",
    ]),
  );
  expect(select.selectedOptions[0]?.value).toBe("70");
});

test("choosing high (65) sends set_priority with the number 65", async () => {
  setup({ repo: "alpha", issue: 13, value: 70 });
  await userEvent.selectOptions(
    screen.getByRole("combobox"),
    screen.getByRole("option", { name: "high (65)" }),
  );
  await waitFor(() => {
    const payloads = fetchMock.mock.calls
      .filter((c) => String(c[0]) === "/api/command")
      .map((c) => JSON.parse(String((c[1] as RequestInit).body)).payload);
    expect(payloads).toContainEqual({ issue: 13, priority: 65 });
    expect(typeof payloads[0]?.priority).toBe("number");
  });
});
