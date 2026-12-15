import { render, screen } from "@testing-library/react";
import { expect, test } from "vitest";
import type { UnfixedItem } from "../types";
import { UnfixedList } from "./UnfixedList";

const item = (id: string, title: string): UnfixedItem => ({
  id,
  title,
  copies: [],
  asked: false,
  tried: false,
  why: "",
});
const items = [item("r0-1", "Lease is dropped"), item("r0-2", "Test is wrong")];

test("shows grouped problems in place of the finding list", () => {
  render(
    <UnfixedList
      unfixed={{
        items,
        problems: [
          {
            headline: "A failed lookup is mishandled",
            points: ["The lease is lost."],
            finding_ids: ["r0-1", "r0-2"],
            severity: "high",
            count: 2,
            tried: true,
            asked: false,
          },
        ],
      }}
    />,
  );
  expect(screen.getByText("1 problem left unfixed")).toBeTruthy();
  expect(screen.getByText("The lease is lost.")).toBeTruthy();
  expect(screen.getByText("2 reports", { exact: false })).toBeTruthy();
});

test("without a grouping lists one bullet per finding", () => {
  render(<UnfixedList unfixed={{ items, problems: [] }} />);
  expect(screen.getByText("2 review findings left unfixed")).toBeTruthy();
  expect(screen.getAllByRole("listitem").length).toBe(4);
});
