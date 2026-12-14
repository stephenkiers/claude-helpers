import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import type { AddPlan } from "../types";
import { AddTicket } from "./AddTicket";

const root = { issue: 123, title: "Root", priority: 30 };
const dep = { issue: 234, title: "Dep", priority: 30 };

const withOffer: AddPlan = {
  issue: 123,
  title: "Root",
  links: [
    { from: 123, issue: 234, source: "body", state: "open", queued: false },
  ],
  offers: [{ issue: 234, title: "Dep" }],
  accept: [dep, { ...root, requires: [234] }],
  decline: [root],
};

function setup(plan: AddPlan | { error: string }) {
  const sent: number[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      const ok = (body: unknown) => ({
        ok: true,
        status: 200,
        statusText: "OK",
        json: async () => body,
      });
      if (url === "/api/add-plan") {
        return "error" in plan
          ? { ...ok(plan), ok: false, status: 400 }
          : ok(plan);
      }
      if (init?.method === "POST") {
        sent.push(JSON.parse(String(init.body)).payload.issue);
        return ok({ id: `c${sent.length}` });
      }
      return ok({ id: "c1", kind: "add", status: "ok" });
    }),
  );
  render(
    <QueryClientProvider client={new QueryClient()}>
      <AddTicket repos={["alpha"]} />
    </QueryClientProvider>,
  );
  fireEvent.change(screen.getByLabelText("Issue number"), {
    target: { value: "123" },
  });
  fireEvent.click(screen.getByRole("button", { name: "Add" }));
  return sent;
}

afterEach(() => vi.unstubAllGlobals());

test("lists the requirements and queues them first on Confirm", async () => {
  const sent = setup(withOffer);
  await screen.findByText("#234 Dep (required by #123, body)");
  expect(sent).toEqual([]);
  fireEvent.click(screen.getByRole("button", { name: "Confirm" }));
  await waitFor(() => expect(sent).toEqual([234, 123]));
});

test("Add without them queues only the ticket", async () => {
  const sent = setup(withOffer);
  fireEvent.click(
    await screen.findByRole("button", { name: "Add without them" }),
  );
  await waitFor(() => expect(sent).toEqual([123]));
});

test("adds directly when nothing was found", async () => {
  const sent = setup({
    ...withOffer,
    links: [],
    offers: [],
    accept: [root],
  });
  await waitFor(() => expect(sent).toEqual([123]));
  expect(screen.queryByTestId("add-plan")).toBeNull();
});

test("shows a refused plan and queues nothing", async () => {
  const sent = setup({ error: "dependency cycle: #1 -> #2 -> #1" });
  expect(await screen.findByRole("alert")).toHaveProperty(
    "textContent",
    "dependency cycle: #1 -> #2 -> #1",
  );
  expect(sent).toEqual([]);
});

// Spec 17 (#1129): the web add sends no priority until the dropdown is picked.
function addPlanBodies(): Record<string, unknown>[] {
  const bodies: Record<string, unknown>[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      const ok = (body: unknown) => ({
        ok: true,
        status: 200,
        statusText: "OK",
        json: async () => body,
      });
      if (url === "/api/add-plan") {
        bodies.push(JSON.parse(String(init?.body)));
        return ok({ ...withOffer, links: [], offers: [], accept: [root] });
      }
      if (init?.method === "POST") return ok({ id: "c1" });
      return ok({ id: "c1", kind: "add", status: "ok" });
    }),
  );
  render(
    <QueryClientProvider client={new QueryClient()}>
      <AddTicket repos={["alpha"]} />
    </QueryClientProvider>,
  );
  fireEvent.change(screen.getByLabelText("Issue number"), {
    target: { value: "123" },
  });
  return bodies;
}

test("an add with the priority untouched posts no priority key", async () => {
  const bodies = addPlanBodies();
  fireEvent.click(screen.getByRole("button", { name: "Add" }));
  await waitFor(() => expect(bodies).toHaveLength(1));
  expect(bodies[0]).not.toHaveProperty("priority");
});

test("picking urgent (100) posts priority 100", async () => {
  const bodies = addPlanBodies();
  const select = screen.getByLabelText("Priority for new ticket");
  const urgent = screen.getByRole("option", { name: "urgent (100)" });
  fireEvent.change(select, {
    target: { value: (urgent as HTMLOptionElement).value },
  });
  fireEvent.click(screen.getByRole("button", { name: "Add" }));
  await waitFor(() => expect(bodies).toHaveLength(1));
  expect(bodies[0]?.priority).toBe(100);
});
