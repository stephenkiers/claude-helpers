import { act, render, renderHook, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { useAgeSecs, useNow } from "./useNow";

const START = Date.parse("2026-01-01T12:00:00Z");

beforeEach(() => {
  vi.useFakeTimers();
  vi.setSystemTime(START);
});

afterEach(() => {
  vi.useRealTimers();
});

function tick(ms: number) {
  act(() => {
    vi.advanceTimersByTime(ms);
  });
}

function Clock({ id, periodMs }: { id: string; periodMs?: number }) {
  return <span data-testid={id}>{useNow(periodMs)}</span>;
}

test("useNow shares one interval per period and clears it after the last unmount", () => {
  const first = render(<Clock id="first" />);
  const second = render(<Clock id="second" periodMs={1000} />);
  expect(vi.getTimerCount()).toBe(1);

  tick(1000);
  expect(screen.getByTestId("first")).toHaveTextContent(String(START + 1000));
  expect(screen.getByTestId("second")).toHaveTextContent(String(START + 1000));

  first.unmount();
  expect(vi.getTimerCount()).toBe(1);
  tick(1000);
  expect(screen.getByTestId("second")).toHaveTextContent(String(START + 2000));

  second.unmount();
  expect(vi.getTimerCount()).toBe(0);
});

test("useAgeSecs counts whole seconds since the update", () => {
  const { result } = renderHook(() => useAgeSecs(START - 2500));
  expect(result.current).toBe(2);

  tick(1000);
  expect(result.current).toBe(3);
});

test("useAgeSecs never goes below zero", () => {
  const { result } = renderHook(() => useAgeSecs(START + 5000));
  expect(result.current).toBe(0);

  tick(1000);
  expect(result.current).toBe(0);
});
