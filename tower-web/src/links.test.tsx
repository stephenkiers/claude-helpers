import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen } from "@testing-library/react";
import { expect, test, vi } from "vitest";
import { TicketCard } from "./components/TicketCard";
import { matchesQuery } from "./search";

test("the blocked badge lists requirements on hover and focus", () => {
  render(
    <QueryClientProvider client={new QueryClient()}>
      <TicketCard
        item={{
          key: "k",
          repo: "o.r",
          issue: 1,
          title: "One",
          epic: null,
          priority: 30,
          created: "",
          status: "running",
          stage: "plan",
          flow: "1-one",
          stale: false,
          needsYou: null,
          baseSecs: null,
          requires: [
            { issue: 2, met: true, why: "closed", title: "Two" },
            { issue: 3, met: false, why: "open", queued: false },
          ],
        }}
        liveSecs={null}
        pending={false}
        onOpen={vi.fn()}
      />
    </QueryClientProvider>,
  );
  const badge = screen.getByTestId("blocked-o.r-1");
  fireEvent.focus(badge);
  expect(screen.getByTestId("blocked-item-o.r-1-2")).toHaveClass(
    "line-through",
  );
  expect(screen.getByTestId("blocked-item-o.r-1-3")).toHaveTextContent(
    "not queued",
  );
  fireEvent.blur(badge);
  expect(screen.queryByTestId("blocked-list-o.r-1")).toBeNull();
  // A flow card gets the badge only, not the queued card's requires line.
  expect(screen.queryByTestId("requires-o.r-1")).toBeNull();
});

test("requires: and required-by: match the exact number", () => {
  const f = {
    issue: 1,
    title: "t",
    stage: "plan",
    priority: 30,
    repo: "o.r",
    requires: [12],
    required_by: [30],
  };
  expect(matchesQuery(f, "requires:12 required-by:#30")).toBe(true);
  expect(matchesQuery(f, "requires:1")).toBe(false);
  expect(matchesQuery(f, "required-by:12")).toBe(false);
  expect(matchesQuery(f, "requires:")).toBe(true);
});
