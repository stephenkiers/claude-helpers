import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen } from "@testing-library/react";
import { expect, test } from "vitest";
import { TicketCard } from "./components/TicketCard";
import { matchesQuery } from "./search";
import type { RequirementLink } from "./types";

test("the blocked badge lists the unmet requirements on click", () => {
  const unmet: RequirementLink[] = [
    { issue: 3, met: false, why: "open", title: "Three", queued: false },
    { issue: 4, met: false, why: "open", title: "Four" },
  ];
  render(
    <QueryClientProvider client={new QueryClient()}>
      <TicketCard
        item={{
          key: "k",
          repo: "o.r",
          issue: 1,
          title: "One",
          epic: null,
          ownPriority: 30,
          priority: 30,
          created: "",
          column: "plan",
          status: "running",
          flow: "1-one",
          stale: false,
          baseSecs: null,
          isEpic: false,
          requires: [
            { issue: 2, met: true, why: "closed", title: "Two" },
            ...unmet,
          ],
          held: [],
          suitability: null,
          steps: null,
          marker: { tag: "blocked", blockers: unmet },
          launchFailed: false,
          needsYou: false,
          blocked: true,
          blocking: false,
          blocks: [],
        }}
        liveSecs={null}
        pending={false}
      />
    </QueryClientProvider>,
  );
  const badge = screen.getByTestId("blocked-o.r-1");
  fireEvent.click(badge);
  expect(screen.queryByTestId("blocked-item-o.r-1-2")).toBeNull();
  expect(screen.getByTestId("blocked-item-o.r-1-3")).toHaveTextContent(
    "not queued",
  );
  expect(screen.getByTestId("blocked-item-o.r-1-4")).not.toHaveTextContent(
    "not queued",
  );
  fireEvent.click(badge);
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
