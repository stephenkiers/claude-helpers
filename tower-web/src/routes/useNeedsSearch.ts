import { useEffect, useRef, useState } from "react";
import type { NeedsSearch } from "../types";
import { TEXT_DEBOUNCE_MS, useDraft } from "./board/useBoardSearch";

const NEEDS_DEFAULTS: Readonly<NeedsSearch> = { q: "", byEpic: false };

/**
 * The Needs you page's filters: the caller's when given, else held here. `q` is what is typed now, ahead of the
 * reported one, which follows once typing pauses; `byEpic` is reported at once.
 */
export function useNeedsSearch(
  given?: NeedsSearch,
  onChange?: (next: NeedsSearch) => void,
  resetKey?: string,
) {
  const [local, setLocal] = useState<NeedsSearch>(NEEDS_DEFAULTS);
  const reported = given ?? local;
  const report = onChange ?? setLocal;
  const text = useDraft(reported.q, resetKey);
  const q = text.draft;

  const change = (part: Partial<NeedsSearch>) => {
    const next = { ...reported, q, ...part };
    text.send(next.q);
    report(next);
  };

  // The timer reads the newest `change`, so a tick of "Group by epic" while it waits is not lost.
  const latest = useRef(change);
  useEffect(() => {
    latest.current = change;
  });
  // Cleared on unmount too: a late write would change the address of another page.
  useEffect(() => {
    if (q === reported.q) return;
    const timer = setTimeout(() => latest.current({ q }), TEXT_DEBOUNCE_MS);
    return () => clearTimeout(timer);
  }, [q, reported.q]);

  return {
    query: q,
    byEpic: reported.byEpic,
    setQuery: text.setDraft,
    setByEpic: (byEpic: boolean) => change({ byEpic }),
  };
}
