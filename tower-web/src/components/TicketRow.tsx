import { useEffect, useState } from "react";
import { composeReply, draftKey, isPicked } from "../drafts";
import { sanitizeId, ticketDomId } from "../focus";
import type { Hold, NeedsEntry } from "../types";
import { Card } from "./Card";
import { CommandState } from "./CommandState";
import { HoldControl } from "./HoldControl";
import { MergeGate } from "./MergeGate";
import { MergeRecapPanel } from "./MergeRecapPanel";
import { Receipt } from "./Receipt";
import { RefRepo } from "./RefLink";
import { StopBox } from "./StopBox";
import { TicketHeader } from "./TicketHeader";
import { refusedText, useTicketRow } from "./useTicketRow";

function ReplyBox(props: {
  entry: NeedsEntry;
  busy: boolean;
  /** True once a successful receipt arrived: the typed text is then cleared. */
  done: boolean;
  disabled?: boolean;
  /** Questions with an unsent pick, out of those on screen. */
  picked: number;
  total: number;
  onSubmit: (text: string) => void;
}) {
  const { entry, busy, done, disabled, picked, total, onSubmit } = props;
  const [text, setText] = useState("");
  const fieldId = `reply-${sanitizeId(entry.repo)}-${entry.issue}`;

  useEffect(() => {
    // A refused send keeps what was dictated.
    if (done) setText("");
  }, [done]);

  const isDisabled = disabled || busy;

  return (
    <div className="space-y-2">
      <label htmlFor={fieldId} className="block text-sm font-medium">
        Reply
      </label>
      {picked > 0 && !busy && (
        <p className="text-sm">
          <span>
            {picked} of {total} picked, not sent
          </span>
          . Nothing is sent until you press Send reply.
        </p>
      )}
      <textarea
        id={fieldId}
        className="w-full rounded border border-slate-300 p-2"
        rows={3}
        value={text}
        disabled={isDisabled}
        onChange={(ev) => setText(ev.target.value)}
      />
      <button
        type="button"
        className="rounded bg-blue-600 px-3 py-1 text-white disabled:opacity-50"
        disabled={isDisabled || (picked === 0 && text.trim() === "")}
        onClick={() => onSubmit(text)}
      >
        Send reply
      </button>
    </div>
  );
}

export function TicketRow(props: {
  entry: NeedsEntry;
  worktree: string | null;
  expanded: boolean;
  onToggle: () => void;
  color?: string | null;
  issueUrlBase?: string | null;
  readOnly?: boolean;
  /** Collapsed by hand: tag the row "set aside". */
  setAside?: boolean;
  /** Holds covering this row's ticket (any scope); empty or absent when none. */
  held?: Hold[];
}) {
  const {
    entry,
    worktree,
    expanded,
    onToggle,
    color,
    issueUrlBase,
    readOnly,
    setAside,
    held,
  } = props;
  const row = useTicketRow({ entry, readOnly, held });
  const {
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
  } = row;

  return (
    <article
      id={ticketDomId(entry.repo, entry.issue)}
      tabIndex={-1}
      data-testid={`ticket-${entry.repo}-${entry.issue}`}
      className={`scroll-mt-4 space-y-3 rounded-lg border border-slate-300 p-4 ${readOnly ? "opacity-60" : ""}`}
    >
      <TicketHeader
        entry={entry}
        expanded={expanded}
        bodyId={bodyId}
        titleId={titleId}
        color={color}
        issueUrlBase={issueUrlBase}
        worktree={worktree}
        onToggle={onToggle}
        readOnly={readOnly}
        unsent={inFlight ? 0 : picked}
        setAside={setAside}
      />
      <HoldControl
        repo={entry.repo}
        scope={covering?.scope ?? "ticket"}
        target={covering ? covering.target : entry.issue}
        held={covering}
      />
      {stopping ? (
        <p className="text-sm text-slate-600">{stopping.reason}</p>
      ) : null}
      {entry.shutdown_skip ? (
        <p className="text-sm text-amber-800">
          Not restarted after shutdown: {entry.shutdown_skip}
        </p>
      ) : null}
      <section
        id={bodyId}
        aria-labelledby={titleId}
        hidden={!expanded}
        className="space-y-3"
      >
        {readOnly && (
          <p className="text-sm text-slate-600">
            No longer waiting here. Re-sort to remove.
          </p>
        )}
        {entry.kind === "question" && (
          <RefRepo.Provider value={entry.repo}>
            {cards.map((c) => {
              // The retained list stands in only while the entry is unenriched.
              const similar = enriched
                ? c.similar
                : (similarRef.current.get(c.id) ?? c.similar);
              // A card a send left open shows its words, not a pick.
              const stored = drafts[draftKey(c)];
              const sentWords =
                stored && !isPicked(stored) ? stored : undefined;
              return (
                <div
                  key={draftKey(c)}
                  id={cardDomId(c.id)}
                  tabIndex={-1}
                  className="scroll-mt-4"
                >
                  <Card
                    card={{
                      ...c,
                      similar,
                    }}
                    disabled={readOnly || inFlight}
                    draft={sentWords ? undefined : stored}
                    sentOpen={sentWords ? { text: sentWords.text } : undefined}
                    onDraft={(draft) => setDraft(c, draft)}
                    onDone={() => jump(nextAfter(c.id))}
                    rejected={rejected[draftKey(c)]}
                    onRejected={(ids) => setRejected(c, ids)}
                    enriched={entry.enriched}
                    issueUrlBase={issueUrlBase}
                  />
                </div>
              );
            })}
            {okReceipt && <Receipt receipt={okReceipt} />}
            <div id={replyDomId} tabIndex={-1} className="scroll-mt-4">
              <ReplyBox
                entry={entry}
                busy={inFlight}
                done={reply.ok}
                disabled={readOnly}
                picked={picked}
                total={cards.length}
                onSubmit={(text) =>
                  reply.submit(composeReply(cards, drafts, text))
                }
              />
            </div>
            <CommandState
              phase={reply.refused ? "failed" : reply.ok ? "idle" : reply.phase}
              error={
                reply.refused && reply.receipt
                  ? refusedText(reply.receipt)
                  : reply.error
              }
            />
            {reply.stoppable && (
              <button
                type="button"
                className="rounded border border-slate-400 px-3 py-1"
                onClick={reply.stopWaiting}
              >
                Stop waiting
              </button>
            )}
          </RefRepo.Provider>
        )}
        {entry.kind === "merge_gate" && (
          <>
            {expanded && <MergeRecapPanel entry={entry} />}
            <MergeGate entry={entry} expanded={expanded} disabled={readOnly} />
          </>
        )}
        {entry.kind === "stop" && <StopBox entry={entry} disabled={readOnly} />}
      </section>
    </article>
  );
}
