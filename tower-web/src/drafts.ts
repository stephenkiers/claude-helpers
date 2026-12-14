import { useState } from "react";
import type { QuestionCard } from "./types";

/** An answer picked on screen and not sent yet: an option (maybe with text), or the human's own words. */
export type Draft = { option?: string; text?: string };

export type Drafts = Record<string, Draft>;

/** Keyed by id and question text, so a later batch reusing an id does not inherit an old pick. */
export function draftKey(c: QuestionCard): string {
  return `${c.id}\n${c.decision}`;
}

function oneLine(text: string): string {
  return text.replace(/\s+/g, " ").trim();
}

/**
 * The reply to send: one `id: option` line per picked card, then the free text. Picks alone are
 * flow3's fast path (no model call); with any words it reads the whole reply and leaves a card open
 * when the two disagree.
 */
export function composeReply(
  cards: QuestionCard[],
  drafts: Drafts,
  text: string,
): string {
  const lines = cards.flatMap((c) => {
    const d = drafts[draftKey(c)];
    if (!d) return [];
    const words = d.text ? oneLine(d.text) : "";
    const value = d.option
      ? words
        ? `${d.option} — ${words}`
        : d.option
      : words;
    return [`${c.id}: ${value}`];
  });
  if (lines.length === 0) return text;
  const free = text.trim();
  return free ? `${lines.join("\n")}\n\n${free}` : lines.join("\n");
}

function load<T>(key: string): Record<string, T> {
  try {
    const saved: unknown = JSON.parse(localStorage.getItem(key) ?? "{}");
    return saved && typeof saved === "object"
      ? (saved as Record<string, T>)
      : {};
  } catch {
    return {};
  }
}

/** A per-card record for one ticket, kept in localStorage so a reload does not lose it. */
function useStored<T>(key: string) {
  const [value, setValue] = useState<Record<string, T>>(() => load<T>(key));

  function update(change: (next: Record<string, T>) => void) {
    setValue((old) => {
      const next = { ...old };
      change(next);
      try {
        localStorage.setItem(key, JSON.stringify(next));
      } catch {
        // Storage full or blocked: the record still lives in this tab.
      }
      return next;
    });
  }

  return [value, update] as const;
}

/** One ticket's unsent picks. */
export function useDrafts(repo: string, issue: number) {
  const [drafts, update] = useStored<Draft>(`tower:drafts:${repo}#${issue}`);
  return { drafts, update };
}

/** The option ids the reader has hidden on each card. A view filter only: it is never sent. */
export function useRejected(repo: string, issue: number) {
  const [rejected, update] = useStored<string[]>(
    `tower:rejected:${repo}#${issue}`,
  );
  return { rejected, update };
}
