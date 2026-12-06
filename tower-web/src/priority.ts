import type { Priority } from "./types";

export const PRIORITIES: Priority[] = ["urgent", "high", "normal", "low"];

export function toPriority(v: unknown): Priority {
  return PRIORITIES.find((p) => p === v) ?? "normal";
}
