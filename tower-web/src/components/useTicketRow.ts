import { useEffect, useRef } from "react";
import {
  draftKey,
  isPicked,
  loadSendId,
  saveSendId,
  useDrafts,
  useRejected,
} from "../drafts";
import { sanitizeId, useJump } from "../focus";
import { useInvalidateSnapshot, useReceipt } from "../queries";
import {
  type Hold,
  isPlacedHold,
  type NeedsEntry,
  type Receipt as ReceiptData,
  type Similar,
} from "../types";
import { isTerminal, useCommand } from "../useCommand";

/** A receipt the server sent for a reply that did not go through (not ok, or a dry run). */
export function refusedText(r: ReceiptData): string {
  if (r.error) return r.error;
  return r.dry_run
    ? "Recorded only (dry run), nothing was sent."
    : "The reply was not sent.";
}

function useReplyFlow(entry: NeedsEntry) {
  const invalidateSnapshot = useInvalidateSnapshot();
  const cmd = useCommand(entry.repo, {
    initialId: loadSendId(entry.repo, entry.issue),
    onAccepted: (id) => saveSendId(entry.repo, entry.issue, id),
  });
  const receiptId = cmd.id === null ? null : (cmd.record?.receipt_id ?? cmd.id);
  const receipt = useReceipt(entry.repo, receiptId, {
    enabled: cmd.phase !== "failed",
    pollUntilData: true,
  });
  const arrived: ReceiptData | undefined = receipt.data;
  // Success is a receipt that is not refused (ok not false) and not a dry run. The server always sends
  // `ok`; a receipt without it is read as not refused, which keeps the receipts the older tests send.
  // Anything refused unlocks Send and keeps the picks.
  const ok =
    arrived !== undefined && arrived.ok !== false && arrived.dry_run !== true;
  const refused = arrived !== undefined && !ok;
  // Locked until the receipt or a failure arrives, not merely until the status is terminal.
  const settled = arrived !== undefined || cmd.phase === "failed";
  // "sending" has no id yet, and must lock Send too.
  const inFlight = cmd.phase === "sending" || (cmd.id !== null && !settled);
  const stoppable =
    cmd.id !== null &&
    !settled &&
    (isTerminal(cmd.record) || cmd.statusError || cmd.statusMissing);
  useEffect(() => {
    // The reply is no longer in flight once it settled: forget its id.
    if (settled) saveSendId(entry.repo, entry.issue, null);
  }, [settled, entry.repo, entry.issue]);
  return {
    inFlight,
    ok,
    refused,
    failed: cmd.phase === "failed" || refused,
    stoppable,
    receipt: arrived,
    phase: cmd.phase,
    error: cmd.error,
    submit(text: string) {
      cmd.send({ kind: "reply", payload: { issue: entry.issue, text } });
    },
    reset: cmd.reset,
    /** The way out when no receipt comes: unlock Send and forget the id. The picks stay. */
    stopWaiting() {
      cmd.reset();
      saveSendId(entry.repo, entry.issue, null);
      // A command may have succeeded after the wait: refresh the snapshot so its picks are pruned.
      void invalidateSnapshot();
    },
  };
}

export function useTicketRow(input: {
  entry: NeedsEntry;
  readOnly?: boolean;
  held?: Hold[];
}) {
  const { entry, readOnly, held } = input;
  const reply = useReplyFlow(entry);
  const { drafts, setDraft, discardFor, markSent, keepOnly } = useDrafts(
    entry.repo,
    entry.issue,
  );
  const { rejected, setRejected } = useRejected(entry.repo, entry.issue);

  const seen = useRef<Set<string>>(new Set());
  // R3: the last non-empty similar list per card id from an enriched entry, so precedents in an open row
  // do not vanish when the ticket leaves the server's top 3 (an unenriched entry sends `similar: []`).
  const similarRef = useRef<Map<string, Similar[]>>(new Map());

  // The ticket's own hold first; otherwise the epic or repo hold covering it, so it can be released.
  // A shutdown hold is never releasable, so it is only shown as text.
  const placed = held?.filter(isPlacedHold) ?? [];
  const covering = placed.find((h) => h.scope === "ticket") ?? placed[0];
  const stopping = held?.find((h) => h.scope === "shutdown");

  // A card id never seen before means a new batch: forget the old receipt.
  const ids = entry.cards.map((c) => c.id);
  const idsKey = ids.join("\n");
  const inFlight = reply.inFlight;
  const resetReply = reply.reset;
  useEffect(() => {
    const fresh = idsKey
      .split("\n")
      .filter((id) => id && !seen.current.has(id));
    if (fresh.length === 0) return;
    const firstBatch = seen.current.size === 0;
    for (const id of fresh) seen.current.add(id);
    if (firstBatch) return;
    // A reply still waiting for its receipt is not forgotten because new cards arrived.
    if (!inFlight) resetReply();
  }, [idsKey, resetReply, inFlight]);

  // Hide only the cards a successful receipt reports as settled; cards still open stay answerable.
  const okReceipt = reply.ok ? reply.receipt : undefined;
  const settled = new Set(
    (okReceipt?.cards ?? [])
      .filter((c) => c.after !== "open")
      .map((c) => c.card),
  );
  const cards = entry.cards.filter((c) => !settled.has(c.id));
  const picked = cards.filter((c) => isPicked(drafts[draftKey(c)])).length;

  const rowId = `${sanitizeId(entry.repo)}-${entry.issue}`;
  const cardDomId = (id: string) => `card-${rowId}-${sanitizeId(id)}`;
  const replyDomId = `replybox-${rowId}`;

  // An explicit commit moves the page under the reader, so bring the next open question to the top
  // (the reply box once none is left). The shared jump runs after the fold has rendered.
  const jump = useJump();

  // The next card after `id` with no pick; if none follows, the first such card; then the reply box.
  function nextAfter(id: string): string {
    const at = cards.findIndex((c) => c.id === id);
    const open = (c: (typeof cards)[number]) => !isPicked(drafts[draftKey(c)]);
    const next =
      cards.slice(at + 1).find(open) ??
      cards.find((c) => c.id !== id && open(c));
    return next ? cardDomId(next.id) : replyDomId;
  }

  // A successful receipt says what flow3 recorded: settled picks are spent, and a card still open
  // keeps its words. A refused receipt changes nothing, so the picks and text stay.
  const receipt = reply.receipt;
  const applied = useRef<typeof receipt>(undefined);
  useEffect(() => {
    if (!receipt || applied.current === receipt) return;
    applied.current = receipt;
    if (!reply.ok) return;
    const cardsReceipt = receipt.cards ?? [];
    discardFor(
      new Set(
        cardsReceipt.filter((c) => c.after !== "open").map((c) => c.card),
      ),
    );
    markSent(
      new Set(
        cardsReceipt.filter((c) => c.after === "open").map((c) => c.card),
      ),
    );
  });

  // Only an enriched entry's list is current, and an empty one there means "nothing found": clear it.
  const enriched = entry.enriched !== false;
  const cardsSeen = entry.cards;
  useEffect(() => {
    if (!enriched) return;
    for (const c of cardsSeen) {
      if (c.similar.length > 0) similarRef.current.set(c.id, c.similar);
      else similarRef.current.delete(c.id);
    }
  }, [enriched, cardsSeen]);

  // Drop stored drafts for cards this current, live entry no longer has.
  useEffect(() => {
    if (enriched && !readOnly) keepOnly(cardsSeen);
  }, [enriched, readOnly, cardsSeen, keepOnly]);

  const bodyId = `ticket-body-${sanitizeId(entry.repo)}-${entry.issue}`;
  const titleId = `ticket-title-${sanitizeId(entry.repo)}-${entry.issue}`;

  return {
    reply,
    inFlight,
    okReceipt,
    picked,
    cards,
    drafts,
    setDraft,
    rejected,
    setRejected,
    similarRef,
    enriched,
    jump,
    nextAfter,
    cardDomId,
    replyDomId,
    bodyId,
    titleId,
    covering,
    stopping,
  };
}
