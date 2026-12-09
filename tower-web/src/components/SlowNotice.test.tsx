import { render, screen } from "@testing-library/react";
import { expect, test } from "vitest";
import type { Timings } from "../types";
import { SlowNotice } from "./SlowNotice";

const fast = {
  tick_ms: 45,
  read_ms: 41,
  poll_secs: 5,
  threshold_ms: 500,
  slow: false,
};

test("a slow repo renders a status with the reading message", () => {
  const timings: Timings = {
    snapshot_ms: 38,
    repos: {
      alpha: { ...fast, tick_ms: 700, read_ms: 640, slow: true },
      beta: fast,
    },
  };
  render(<SlowNotice timings={timings} />);
  const status = screen.getByRole("status");
  const text = (status.textContent ?? "").replace(/\s+/g, " ");
  expect(text).toContain(
    "Reading flows for alpha took 640 ms (limit 500 ms, 10% of the 5 s poll)",
  );
  expect(text).not.toContain("beta");
});

test("renders nothing when no repo is slow", () => {
  const { container } = render(
    <SlowNotice timings={{ snapshot_ms: 1, repos: { alpha: fast } }} />,
  );
  expect(screen.queryByRole("status")).toBeNull();
  expect(container.textContent).toBe("");
});

test("renders nothing when timings is undefined", () => {
  const { container } = render(<SlowNotice timings={undefined} />);
  expect(screen.queryByRole("status")).toBeNull();
  expect(container.textContent).toBe("");
});
