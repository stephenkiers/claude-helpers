import { useCallback, useRef } from "react";
import { keyOf } from "./focus";
import { useInFlight } from "./inflight";
import type { NeedsEntry, Receipt, Snapshot } from "./types";

/**
 * What a page showing needs-you entries must remember between snapshots: the last entry seen per ticket, the
 * tickets with a command on its way, and the receipts of what was sent.
 */
export function useEntryMemory(
  snapshot: Snapshot,
  options: {
    /** The ticket the reader is on: the only one remembered once it leaves the snapshot. */
    selectedKey?: string;
    /** That ticket's entry from before the page was left, for when the snapshot no longer has it. */
    kept?: NeedsEntry;
  } = {},
) {
  const { selectedKey, kept } = options;
  // The last entry seen per key, so the selected ticket (or one whose command is on its way) can still be drawn
  // after it leaves the snapshot. Written during render on purpose: each write stores the current props' entry
  // under its own key, so it is idempotent and a StrictMode double render writes the same values.
  const lastSeen = useRef<Map<string, NeedsEntry>>(new Map());
  if (kept && !lastSeen.current.has(keyOf(kept))) {
    lastSeen.current.set(keyOf(kept), kept);
  }
  const serverList = snapshot.needs.entries ?? snapshot.needs.top;
  const serverSet = new Set(serverList.map(keyOf));
  for (const entry of serverList) lastSeen.current.set(keyOf(entry), entry);
  // Only the selected ticket is remembered once it leaves the snapshot.
  for (const key of lastSeen.current.keys()) {
    if (!serverSet.has(key) && key !== selectedKey) {
      lastSeen.current.delete(key);
    }
  }

  const flights = useInFlight(snapshot, lastSeen.current);
  const receipts = useRef<Map<string, Receipt>>(new Map());
  const keepReceipt = useCallback((key: string, receipt?: Receipt) => {
    if (receipt) receipts.current.set(key, receipt);
    else receipts.current.delete(key);
  }, []);

  return {
    lastSeen: lastSeen.current,
    flights,
    receipts: receipts.current,
    keepReceipt,
  };
}
