import { useEffect, useRef, useState } from "react";
import { BOARD_DEFAULTS, type BoardSearch } from "./boardSearch";

/** How long typing must pause before the search text is reported (and so written to the URL). */
export const TEXT_DEBOUNCE_MS = 300;

/**
 * The Board's filters: the caller's when given, else held here. `text` is the search box, which is ahead of
 * `search.q` while the reader types.
 */
export function useBoardSearch(
  given?: BoardSearch,
  onChange?: (next: BoardSearch) => void,
) {
  const [local, setLocal] = useState<BoardSearch>(BOARD_DEFAULTS);
  const search = given ?? local;
  const report = onChange ?? setLocal;

  const [text, setText] = useState(search.q);
  const [seen, setSeen] = useState(search.q);
  // The text last reported and not yet seen back, so our own change coming back is not taken for one from
  // outside (it would undo what was typed since).
  const [sent, setSent] = useState<string | null>(null);
  if (search.q !== seen) {
    setSeen(search.q);
    setSent(null);
    if (search.q !== sent) setText(search.q);
  }

  const change = (part: Partial<BoardSearch>) => {
    const next = { ...search, q: text, ...part };
    if (next.q !== search.q) setSent(next.q);
    report(next);
  };

  // The timer reads the newest `change`, so a filter set while it waits is not lost.
  const latest = useRef(change);
  useEffect(() => {
    latest.current = change;
  });
  // Cleared on unmount too: a late write would pull the reader back to the Board.
  useEffect(() => {
    if (text === search.q) return;
    const timer = setTimeout(
      () => latest.current({ q: text }),
      TEXT_DEBOUNCE_MS,
    );
    return () => clearTimeout(timer);
  }, [text, search.q]);

  return { search, text, setText, change };
}
