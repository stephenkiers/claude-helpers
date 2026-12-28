import { useCallback, useSyncExternalStore } from "react";

/** One shared tick per period: a stored time, and the listeners waiting on it. */
interface Clock {
  time: number;
  listeners: Set<() => void>;
  timer: ReturnType<typeof setInterval> | null;
}

const clocks = new Map<number, Clock>();

function clockFor(periodMs: number): Clock {
  let clock = clocks.get(periodMs);
  if (!clock) {
    clock = { time: Date.now(), listeners: new Set(), timer: null };
    clocks.set(periodMs, clock);
  }
  return clock;
}

/**
 * The current time in ms, re-read every `periodMs`. Every component on the same period shares one
 * interval: the first subscriber starts it and the last one to leave clears it.
 */
export function useNow(periodMs = 1000): number {
  const subscribe = useCallback(
    (listener: () => void) => {
      const clock = clockFor(periodMs);
      clock.listeners.add(listener);
      if (clock.timer === null) {
        clock.time = Date.now();
        clock.timer = setInterval(() => {
          clock.time = Date.now();
          for (const notify of clock.listeners) notify();
        }, periodMs);
      }
      return () => {
        clock.listeners.delete(listener);
        if (clock.listeners.size === 0 && clock.timer !== null) {
          clearInterval(clock.timer);
          clock.timer = null;
        }
      };
    },
    [periodMs],
  );
  const getSnapshot = useCallback(() => clockFor(periodMs).time, [periodMs]);
  return useSyncExternalStore(subscribe, getSnapshot, getSnapshot);
}

/** Whole seconds since `updatedAt`, never negative, re-rendered every `periodMs`. */
export function useAgeSecs(updatedAt: number, periodMs = 1000): number {
  const now = useNow(periodMs);
  return Math.max(0, Math.floor((now - updatedAt) / 1000));
}
