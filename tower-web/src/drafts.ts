import { useCallback, useState } from "react";
import type { QuestionCard } from "./types";

/**
 * An answer picked on screen and not sent yet: an option (maybe with text), or the human's own words.
 * `sent` marks the words of a card a send left open: they stay on screen but are not a pick.
 */
export type Draft = {
  option?: string;
  text?: string;
  sent?: boolean;
};

export type Drafts = Record<string, Draft>;

/** Keyed by id and question text, so a later batch reusing an id does not inherit an old pick. */
export function draftKey(c: QuestionCard): string {
  return `${c.id}\n${c.decision}`;
}

/** The card id a draft key was made from. Kept inside this module. */
function cardIdOf(key: string): string {
  return key.split("\n")[0] ?? "";
}

/** True for a pick the reader has not sent. A sent record is not a pick. */
export function isPicked(d: Draft | undefined): boolean {
  return d !== undefined && d.sent !== true;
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
    if (!d || !isPicked(d)) return [];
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
      // A change that alters nothing keeps the old record, so no render follows.
      if (JSON.stringify(next) === JSON.stringify(old)) return old;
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

/** One ticket's unsent picks, and the operations on them that keep the key format private. */
export function useDrafts(repo: string, issue: number) {
  const [drafts, update] = useStored<Draft>(`tower:drafts:${repo}#${issue}`);
  return {
    drafts,
    /** Store a card's pick or words; null removes them. */
    setDraft(card: QuestionCard, draft: Draft | null) {
      update((next) => {
        if (draft) next[draftKey(card)] = draft;
        else delete next[draftKey(card)];
      });
    },
    /** Drop every draft of the given cards, picked or sent. */
    discardFor(cardIds: ReadonlySet<string>) {
      update((next) => {
        for (const key of Object.keys(next)) {
          if (cardIds.has(cardIdOf(key))) delete next[key];
        }
      });
    },
    /** Keep a card's words but drop its pick: the card stayed open after a send. */
    markSent(cardIds: ReadonlySet<string>) {
      update((next) => {
        for (const key of Object.keys(next)) {
          if (!cardIds.has(cardIdOf(key))) continue;
          const d = next[key];
          next[key] = d?.text ? { sent: true, text: d.text } : { sent: true };
        }
      });
    },
    /** Drop drafts whose card is no longer in `cards`. Call only for a current, live entry. */
    keepOnly(cards: QuestionCard[]) {
      const live = new Set(cards.map(draftKey));
      update((next) => {
        for (const key of Object.keys(next)) {
          if (!live.has(key)) delete next[key];
        }
      });
    },
  };
}

/** The option ids the reader has hidden on each card. A view filter only: it is never sent. */
export function useRejected(repo: string, issue: number) {
  const [rejected, update] = useStored<string[]>(
    `tower:rejected:${repo}#${issue}`,
  );
  return {
    rejected,
    setRejected(card: QuestionCard, ids: string[]) {
      update((next) => {
        if (ids.length > 0) next[draftKey(card)] = ids;
        else delete next[draftKey(card)];
      });
    },
  };
}

/** The draft key for one human step's typed result: repo, ticket and step id. */
export function stepDraftKey(
  repo: string,
  issue: number,
  stepId: string,
): string {
  return `tower:step:${repo}#${issue}:${stepId}`;
}

// The shapes flow3 refuses as secrets (scripts/flow3/human_steps.py _SECRET_PATTERNS), so a draft that matches
// is never written to browser storage. A hint only: the server's check is the one that decides.
const SECRET_SHAPES: RegExp[] = [
  /-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----/,
  /\bgh[pousr]_[A-Za-z0-9]{36,}\b/,
  /\bgithub_pat_[A-Za-z0-9_]{22,}\b/,
  /\bsk-[A-Za-z0-9_-]{20,}\b/,
  /\bAKIA[0-9A-Z]{16}\b/,
  /-----BEGIN PGP PRIVATE KEY BLOCK-----/,
  /\b[sr]k_(?:live|test)_[A-Za-z0-9]{16,}\b/,
  /\bxox[abeoprs]-[A-Za-z0-9-]{10,}/,
  /\bAIza[0-9A-Za-z_-]{35}\b/,
  /\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}/,
  /\b[A-Za-z][A-Za-z0-9+.-]*:\/\/[^\s/:@]+:[^\s/@]+@/,
];

/** Whether text has the shape of a secret (a key, a token, a URL with a password). */
export function looksSecret(text: string): boolean {
  return SECRET_SHAPES.some((re) => re.test(text));
}

/** The typed text of a step, or "" when none is kept. */
export function readStepDraft(key: string): string {
  try {
    return localStorage.getItem(key) ?? "";
  } catch {
    return "";
  }
}

/** Keep (or, with "", forget) a step's typed text. */
export function writeStepDraft(key: string, text: string): void {
  try {
    if (text) localStorage.setItem(key, text);
    else localStorage.removeItem(key);
  } catch {
    // Storage full or blocked: the text still lives in this tab.
  }
}

/**
 * One ticket's typed reply, kept until it is sent or emptied. Text shaped like a secret stays in this tab
 * only, as for a step's typed text.
 */
export function useReplyText(
  repo: string,
  issue: number,
): readonly [string, (text: string) => void] {
  const key = `tower:reply:${repo}#${issue}`;
  const [kept, setKept] = useState(() => ({ key, text: readStepDraft(key) }));
  // The same component now shows another ticket: read that ticket's text, never carry this one over.
  const current = kept.key === key ? kept : { key, text: readStepDraft(key) };
  if (current !== kept) setKept(current);
  const setText = useCallback(
    (text: string) => {
      setKept({ key, text });
      writeStepDraft(key, looksSecret(text) ? "" : text);
    },
    [key],
  );
  return [current.text, setText];
}

function sendKey(repo: string, issue: number): string {
  return `tower:send:${repo}#${issue}`;
}

/** The id of a reply still in flight for one ticket, or null. */
export function loadSendId(repo: string, issue: number): string | null {
  try {
    return localStorage.getItem(sendKey(repo, issue));
  } catch {
    return null;
  }
}

/** Remember (or, with null, forget) the reply in flight for one ticket. */
export function saveSendId(repo: string, issue: number, id: string | null) {
  try {
    if (id) localStorage.setItem(sendKey(repo, issue), id);
    else localStorage.removeItem(sendKey(repo, issue));
  } catch {
    // Storage full or blocked: the id still lives in this tab.
  }
}
