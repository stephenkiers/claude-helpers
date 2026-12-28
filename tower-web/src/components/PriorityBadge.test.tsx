import { render, screen } from "@testing-library/react";
import { expect, test } from "vitest";
import { PriorityBadge } from "./PriorityBadge";

test("an inherited priority shows the effective number, its band and where it came from", () => {
  render(
    <PriorityBadge
      priority={30}
      reason={{ own: 30, effective: 80, inherited_from: [7, 9] }}
      testId="badge"
    />,
  );
  expect(screen.getByTestId("badge").textContent?.trim()).toBe("80");
  expect(screen.getByTestId("priority-band")).toHaveTextContent("high");
  const reason = screen.getByTestId("priority-reason");
  expect(reason).toBeVisible();
  expect(reason).toHaveTextContent(/\b30\b/);
  expect(reason).toHaveTextContent(/#7\b/);
  expect(reason).toHaveTextContent(/#9\b/);
});

test("own equal to effective shows no reason text", () => {
  render(
    <PriorityBadge
      priority={65}
      reason={{ own: 65, effective: 65, inherited_from: [] }}
      testId="badge"
    />,
  );
  expect(screen.getByTestId("badge").textContent?.trim()).toBe("65");
  expect(screen.queryByTestId("priority-reason")).not.toBeInTheDocument();
});

test.each([
  [0, "low"],
  [29, "low"],
  [30, "normal"],
  [64, "normal"],
  [65, "high"],
  [99, "high"],
  [100, "urgent"],
])(
  "with no reason, stored priority %i is shown in band %s",
  (priority, band) => {
    render(<PriorityBadge priority={priority} testId="badge" />);
    expect(screen.getByTestId("badge").textContent?.trim()).toBe(
      String(priority),
    );
    expect(screen.getByTestId("priority-band")).toHaveTextContent(band);
    expect(screen.queryByTestId("priority-reason")).not.toBeInTheDocument();
  },
);
