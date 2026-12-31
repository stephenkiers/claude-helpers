import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { HoldControl } from "./HoldControl";

const preview = {
  scope: "epic",
  target: 10,
  covers: [
    {
      issue: 11,
      title: "Runner",
      status: "open",
      stage: "build",
      running: true,
      held_by: [],
    },
    {
      issue: 12,
      title: "Waiter",
      status: "open",
      stage: null,
      running: false,
      held_by: [],
    },
  ],
  existing: null,
};

const hold = {
  id: "epic-10",
  repo: "alpha",
  scope: "epic" as const,
  target: 10,
  reason: "freeze for release",
  placed_at: "2026-12-15T10:00:00Z",
  placed_by: "human",
};

function setup(held?: typeof hold) {
  const posts: Array<{ repo: string; kind: string; payload: unknown }> = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      const ok = (body: unknown) => ({
        ok: true,
        status: 200,
        statusText: "OK",
        json: async () => body,
      });
      if (init?.method === "POST") {
        posts.push(JSON.parse(String(init.body)));
        return ok({ id: "c1" });
      }
      if (String(url).startsWith("/api/hold-preview")) return ok(preview);
      return ok({ id: "c1", kind: "hold", status: "ok" });
    }),
  );
  render(
    <QueryClientProvider client={new QueryClient()}>
      <HoldControl repo="alpha" scope="epic" target={10} held={held} />
    </QueryClientProvider>,
  );
  return posts;
}

afterEach(() => vi.unstubAllGlobals());

test("Hold shows the preview with Cancel focused; Cancel posts nothing", async () => {
  const posts = setup();
  fireEvent.click(screen.getByRole("button", { name: /^Hold/ }));
  const dialog = await screen.findByRole("dialog");
  expect(dialog.textContent).toContain("Running now");
  expect(dialog.textContent).toContain("Not running");
  expect(dialog.textContent).toContain("#11");
  expect(dialog.textContent).toContain("#12");
  const cancel = screen.getByRole("button", { name: "Cancel" });
  expect(document.activeElement).toBe(cancel);
  fireEvent.click(cancel);
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  expect(posts).toEqual([]);
});

test("Confirm posts a hold command with scope and target", async () => {
  const posts = setup();
  fireEvent.click(screen.getByRole("button", { name: /^Hold/ }));
  await screen.findByRole("dialog");
  fireEvent.click(screen.getByRole("button", { name: "Confirm" }));
  await waitFor(() => expect(posts).toHaveLength(1));
  expect(posts[0]?.repo).toBe("alpha");
  expect(posts[0]?.kind).toBe("hold");
  expect(posts[0]?.payload).toMatchObject({ scope: "epic", target: 10 });
});

test("a held control shows the badge with reason and Release posts release", async () => {
  const posts = setup(hold);
  expect(screen.getByText(/Held/).textContent).toContain("Held");
  expect(document.body.textContent).toContain("freeze for release");
  fireEvent.click(screen.getByRole("button", { name: /Release/ }));
  await waitFor(() => expect(posts).toHaveLength(1));
  expect(posts[0]?.kind).toBe("release");
  expect(posts[0]?.payload).toMatchObject({ scope: "epic", target: 10 });
});

test("a dismissed preview error leaves the dialog with a plain line and Cancel", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => new Response('{"error":"no preview"}', { status: 500 })),
  );
  render(
    <QueryClientProvider
      client={
        new QueryClient({ defaultOptions: { queries: { retry: false } } })
      }
    >
      <HoldControl repo="alpha" scope="epic" target={10} />
    </QueryClientProvider>,
  );
  fireEvent.click(screen.getByRole("button", { name: /^Hold/ }));
  fireEvent.click(await screen.findByRole("button", { name: "Dismiss" }));
  const dialog = screen.getByRole("dialog");
  expect(screen.queryByRole("alert")).toBeNull();
  expect(dialog).toHaveTextContent("No preview.");
  expect(screen.getByRole("button", { name: "Cancel" })).toBeVisible();
});
