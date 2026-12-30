import { useEffect, useRef, useState } from "react";
import { BOARD_DEFAULTS, type BoardSearch } from "./boardSearch";

/** How long typing or sliding must pause before the filter is reported (and so written to the URL). */
export const TEXT_DEBOUNCE_MS = 300;

/**
 * A control's value, ahead of `current` while the reader is still changing it. A new `resetKey` (another saved
 * filter was picked) drops what was typed and not yet reported, even when `current` stays the same.
 */
export function useDraft<T>(current: T, resetKey?: string) {
  const [draft, setDraft] = useState(current);
  const [seen, setSeen] = useState(current);
  // The value last reported and not yet seen back, so our own change coming back is not taken for one from
  // outside (it would undo what was typed since).
  const [sent, setSent] = useState<{ value: T } | null>(null);
  const [key, setKey] = useState(resetKey);
  if (resetKey !== key) {
    setKey(resetKey);
    setSeen(current);
    setSent(null);
    setDraft(current);
  } else if (current !== seen) {
    setSeen(current);
    setSent(null);
    if (sent === null || current !== sent.value) setDraft(current);
  }
  const send = (value: T) => {
    setDraft(value);
    if (value !== current) setSent({ value });
  };
  return { draft, setDraft, send };
}

/**
 * The Board's filters: the caller's when given, else held here. The returned `search` is what the controls
 * show now; the search text and the minimum priority in it are ahead of the reported ones while they change.
 */
export function useBoardSearch(
  given?: BoardSearch,
  onChange?: (next: BoardSearch) => void,
  resetKey?: string,
) {
  const [local, setLocal] = useState<BoardSearch>(BOARD_DEFAULTS);
  const reported = given ?? local;
  const report = onChange ?? setLocal;

  const text = useDraft(reported.q, resetKey);
  const minPriority = useDraft(reported.minPriority, resetKey);
  const search: BoardSearch = {
    ...reported,
    q: text.draft,
    minPriority: minPriority.draft,
  };

  const change = (part: Partial<BoardSearch>) => {
    const next = { ...search, ...part };
    text.send(next.q);
    minPriority.send(next.minPriority);
    report(next);
  };

  // The timer reads the newest `change`, so a filter set while it waits is not lost.
  const latest = useRef(change);
  useEffect(() => {
    latest.current = change;
  });
  const { q, minPriority: min } = search;
  // Cleared on unmount too: a late write would pull the reader back to the Board.
  useEffect(() => {
    if (q === reported.q && min === reported.minPriority) return;
    const timer = setTimeout(
      () => latest.current({ q, minPriority: min }),
      TEXT_DEBOUNCE_MS,
    );
    return () => clearTimeout(timer);
  }, [q, min, reported.q, reported.minPriority]);

  return {
    search,
    setText: text.setDraft,
    setMinPriority: minPriority.setDraft,
    change,
  };
}
