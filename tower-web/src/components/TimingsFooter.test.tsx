import { render } from "@testing-library/react";
import { expect, test } from "vitest";
import type { Timings } from "../types";
import { TimingsFooter } from "./TimingsFooter";

const repo = {
  tick_ms: 45,
  read_ms: 41,
  poll_secs: 30,
  threshold_ms: 3000,
  slow: false,
};

function text(timings?: Timings): string {
  const { container } = render(<TimingsFooter timings={timings} />);
  return (container.textContent ?? "").replace(/\s+/g, " ");
}

test("filled values are shown in milliseconds", () => {
  const out = text({ snapshot_ms: 38, repos: { alpha: repo } });
  expect(out).toContain("Snapshot: 38 ms");
  expect(out).toContain("alpha: tick 45 ms, reads 41 ms");
});

test("null values read 'not yet measured', never 0 ms or NaN", () => {
  const out = text({
    snapshot_ms: null,
    repos: { alpha: { ...repo, tick_ms: null, read_ms: null } },
  });
  expect(out).toContain("Snapshot: not yet measured");
  expect(out).toContain("alpha: tick not yet measured, reads not yet measured");
  expect(out).not.toContain("0 ms");
  expect(out).not.toContain("NaN");
});

test("undefined timings read 'not yet measured'", () => {
  const out = text(undefined);
  expect(out).toContain("not yet measured");
  expect(out).not.toContain("0 ms");
  expect(out).not.toContain("NaN");
});
