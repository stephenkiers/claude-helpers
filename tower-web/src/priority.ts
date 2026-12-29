import type { Priority, TicketRow } from "./types";

/** A ticket's priority when none was given (scripts/flow3/tickets.py PRIORITY_DEFAULT). */
export const PRIORITY_DEFAULT: Priority = 30;
/** The priority that gets the old "urgent" special cases (hidden repos, notifications, tags). */
export const PRIORITY_URGENT: Priority = 100;

export type PresetLabel = "urgent" | "high" | "normal" | "low";

/** The dropdown's presets, which are also the numbers the old priority words stand for. */
export const PRESETS: { label: PresetLabel; value: Priority }[] = [
  { label: "urgent", value: 100 },
  { label: "high", value: 65 },
  { label: "normal", value: 30 },
  { label: "low", value: 10 },
];

/** The four bands, highest first: 100 urgent, 65-99 high, 30-64 normal, 0-29 low. */
export const BANDS = ["urgent", "high", "normal", "low"] as const;
export type Band = (typeof BANDS)[number];

export function band(p: number): Band {
  if (p >= 100) return "urgent";
  if (p >= 65) return "high";
  if (p >= 30) return "normal";
  return "low";
}

function inRange(n: number): boolean {
  return Number.isInteger(n) && n >= 0 && n <= 100;
}

/** A whole number 0-100, a numeric string in range, or a preset word; anything else is PRIORITY_DEFAULT. */
export function toPriority(v: unknown): Priority {
  if (typeof v === "number") return inRange(v) ? v : PRIORITY_DEFAULT;
  if (typeof v === "string") {
    const s = v.trim();
    if (/^\d+$/.test(s)) {
      const n = Number(s);
      return inRange(n) ? n : PRIORITY_DEFAULT;
    }
    const preset = PRESETS.find((p) => p.label === s.toLowerCase());
    if (preset) return preset.value;
  }
  return PRIORITY_DEFAULT;
}

/** The priority a ticket launches at: the server's value after inheritance, else its own. */
export function effectivePriority(
  row: TicketRow | undefined,
  own: Priority,
): Priority {
  return row?.priority_reason?.effective ?? own;
}
