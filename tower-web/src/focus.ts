// Where the reader is on the Needs you page: one place for "what is active" and "scroll to it".
//
// Rules, all of them in this file:
//  - The active ticket is the one selected (NeedsYou.tsx); with none, the first waiting ticket the reader has
//    not set aside (collapsed by hand) takes its place.
//  - A set-aside ticket stays in its ranked place as a collapsed line and is remembered for this browser
//    tab only (sessionStorage). It is un-set-aside by expanding it, and by new work arriving on it (a new
//    question, merge gate or stop), so a ticket that needs the reader again can never stay hidden.
//  - Whenever the active ticket changes (the reader collapsed it, sent it, or it left the list) the page
//    scrolls the new active ticket to the top. Inside a ticket, committing a pick scrolls the next open
//    question (or the reply box) to the top. Both use the same `useJump`.
import { useCallback, useEffect, useRef, useState } from "react";
import type { NeedsEntry } from "./types";

export function sanitizeId(text: string): string {
  return text.replace(/[^A-Za-z0-9_-]/g, "_");
}

/** The DOM id of a ticket's whole row, the target of a jump to that ticket. */
export function ticketDomId(repo: string, issue: number): string {
  return `ticket-row-${sanitizeId(repo)}-${issue}`;
}

export function scrollToId(id: string): void {
  const target = document.getElementById(id);
  target?.scrollIntoView?.({ block: "start" });
  target?.focus?.({ preventScroll: true });
}

/** Returns `jump(id)`: scroll that element to the top once the current render has settled. */
export function useJump(): (id: string) => void {
  // An object, so jumping to the same id twice in a row still runs the effect twice.
  const [target, setTarget] = useState<{ id: string } | null>(null);
  useEffect(() => {
    if (target === null) return;
    scrollToId(target.id);
    setTarget(null);
  }, [target]);
  return useCallback((id: string) => setTarget({ id }), []);
}

/** What a ticket was waiting on when the reader set it aside. */
interface AsideMark {
  kind: NeedsEntry["kind"];
  flow: string | null;
  /** A decision's open card ids; a gate or stop's start time. */
  cards: string[];
  since: string | null;
}

const ASIDE_KEY = "tower:set-aside";

function markOf(e: NeedsEntry): AsideMark {
  return {
    kind: e.kind,
    flow: e.flow,
    cards: e.cards.map((c) => c.id),
    since: e.since,
  };
}

/** True while the ticket still waits on what it waited on when it was set aside. */
export function stillSameWork(mark: AsideMark, e: NeedsEntry): boolean {
  if (mark.kind !== e.kind || mark.flow !== e.flow) return false;
  if (e.kind === "decision") {
    return e.cards.every((c) => mark.cards.includes(c.id));
  }
  return mark.since === e.since;
}

function readAside(): Record<string, AsideMark> {
  try {
    return JSON.parse(sessionStorage.getItem(ASIDE_KEY) ?? "{}");
  } catch {
    return {};
  }
}

function writeAside(all: Record<string, AsideMark>): void {
  try {
    sessionStorage.setItem(ASIDE_KEY, JSON.stringify(all));
  } catch {
    // Storage full or blocked: the set-aside then lasts until the next render only.
  }
}

export function keyOf(e: { repo: string; issue: number }): string {
  return `${e.repo}#${e.issue}`;
}

/** The tickets the reader has collapsed by hand in this tab. */
export function useSetAside() {
  const [marks, setMarks] = useState<Record<string, AsideMark>>(readAside);
  const isAside = useCallback(
    (e: NeedsEntry) => {
      const mark = marks[keyOf(e)];
      return mark !== undefined && stillSameWork(mark, e);
    },
    [marks],
  );
  const setAside = useCallback((e: NeedsEntry) => {
    setMarks((prev) => {
      const next = { ...prev, [keyOf(e)]: markOf(e) };
      writeAside(next);
      return next;
    });
  }, []);
  const release = useCallback((key: string) => {
    setMarks((prev) => {
      if (!(key in prev)) return prev;
      const { [key]: _gone, ...next } = prev;
      writeAside(next);
      return next;
    });
  }, []);
  // A ready-to-close epic has no start time or card ids to compare, so its mark would outlive the work it was
  // set aside for. Drop an `information` mark once its ticket is no longer in the server's list. Only that kind:
  // the other marks compare their own start time or cards, and a brief read failure must not reopen them.
  const releaseGone = useCallback((entries: readonly NeedsEntry[]) => {
    const present = new Set(entries.map(keyOf));
    setMarks((prev) => {
      const gone = Object.keys(prev).filter(
        (k) => prev[k].kind === "information" && !present.has(k),
      );
      if (gone.length === 0) return prev;
      const next = { ...prev };
      for (const k of gone) delete next[k];
      writeAside(next);
      return next;
    });
  }, []);
  return { isAside, setAside, release, releaseGone };
}

/** The first row that is live and not set aside; undefined when there is none. */
export function pickActive<T extends { entry: NeedsEntry; readOnly: boolean }>(
  rows: readonly T[],
  isAside: (e: NeedsEntry) => boolean,
): T | undefined {
  return rows.find((r) => !r.readOnly && !isAside(r.entry));
}

/**
 * Calls `jump(id)` when the active ticket changes from one ticket to another (never on first paint, and never
 * to `chosen`, the ticket the reader selected themselves: it is already under their cursor).
 */
export function useJumpOnActiveChange(
  active: { key: string; id: string } | undefined,
  jump: (id: string) => void,
  chosen?: string,
): void {
  const previous = useRef<string | undefined>(undefined);
  const key = active?.key;
  const id = active?.id;
  useEffect(() => {
    if (previous.current !== undefined && key !== undefined && id) {
      if (key !== previous.current && key !== chosen) jump(id);
    }
    previous.current = key;
  }, [key, id, jump, chosen]);
}
