import { useQuery } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { getReceipt } from "../api";
import type { MergeAction, NeedsEntry, Similar } from "../types";
import { COMMAND_POLL_MS, isTerminal, useCommand } from "../useCommand";
import { Card } from "./Card";
import { CommandState } from "./CommandState";
import { Receipt } from "./Receipt";
import { flowHref, StopActions, StopSummary } from "./StopDetail";
import { TicketHeader } from "./TicketHeader";

function useReplyFlow(entry: NeedsEntry) {
  const cmd = useCommand(entry.repo);
  const receiptId = cmd.id === null ? null : (cmd.record?.receipt_id ?? cmd.id);
  const receipt = useQuery({
    queryKey: ["receipt", entry.repo, receiptId],
    queryFn: () => getReceipt(entry.repo, receiptId ?? ""),
    enabled: receiptId !== null && cmd.phase !== "failed",
    retry: false,
    refetchInterval: (q) => (q.state.data ? false : COMMAND_POLL_MS),
  });
  const hasReceipt = receiptId !== null && receipt.data !== undefined;
  const done = hasReceipt || isTerminal(cmd.record) || cmd.phase === "failed";
  return {
    busy: !done && (cmd.phase === "sending" || cmd.id !== null),
    done,
    receipt: hasReceipt ? receipt.data : undefined,
    phase: cmd.phase,
    error: cmd.error,
    submit(text: string) {
      cmd.send({ kind: "reply", payload: { issue: entry.issue, text } });
    },
    reset: cmd.reset,
  };
}

function ReplyBox(props: {
  entry: NeedsEntry;
  busy: boolean;
  done: boolean;
  disabled?: boolean;
  onSubmit: (text: string) => void;
}) {
  const { entry, busy, done, disabled, onSubmit } = props;
  const [text, setText] = useState("");
  const fieldId = `reply-${sanitizeId(entry.repo)}-${entry.issue}`;

  useEffect(() => {
    if (done) setText("");
  }, [done]);

  const isDisabled = disabled || busy;

  return (
    <div className="space-y-2">
      <label htmlFor={fieldId} className="block text-sm font-medium">
        Reply
      </label>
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
        disabled={isDisabled || text.trim() === ""}
        onClick={() => onSubmit(text)}
      >
        Send reply
      </button>
    </div>
  );
}

const MOVED_TEXT = "The branch changed since you looked. Review it again.";

function MergeGate(props: { entry: NeedsEntry; disabled?: boolean }) {
  const { entry, disabled } = props;
  const [notes, setNotes] = useState("");
  const [confirming, setConfirming] = useState(false);
  // The head and flow the human saw when they opened the confirm step.
  const [pinned, setPinned] = useState<{
    head: string | null;
    flow: string;
  } | null>(null);
  const [moved, setMoved] = useState(false);
  // The head and flow the last submitted decision was sent for.
  const sentFor = useRef<{ head: string | null; flow: string } | null>(null);
  const cmd = useCommand(entry.repo);
  const fieldId = `notes-${sanitizeId(entry.repo)}-${entry.issue}`;
  const hintId = `notes-hint-${sanitizeId(entry.repo)}-${entry.issue}`;
  const head =
    typeof entry.head === "string" && entry.head !== "" ? entry.head : null;
  // Once a decision is accepted it is not offered again; a failure offers it again.
  const locked = disabled || cmd.busy || cmd.sent;
  const resetCmd = cmd.reset;

  // If the branch or flow changes while the confirm step is open, leave it without posting.
  useEffect(() => {
    if (!confirming || pinned === null) return;
    if (head !== pinned.head || entry.flow !== pinned.flow) {
      setConfirming(false);
      setPinned(null);
      setMoved(true);
    }
  }, [confirming, pinned, head, entry.flow]);

  // Once the last decision has settled, a new merge gate (new head or flow) unlocks the card again.
  useEffect(() => {
    const sent = sentFor.current;
    if (sent === null) return;
    const settled =
      cmd.phase === "ok" || cmd.phase === "dry_run" || cmd.phase === "failed";
    if (!settled) return;
    if (head === sent.head && entry.flow === sent.flow) return;
    sentFor.current = null;
    setMoved(false);
    resetCmd();
  }, [head, entry.flow, cmd.phase, resetCmd]);

  const act = (action: MergeAction) => {
    setConfirming(false);
    const pinnedHead = action === "merge" ? (pinned?.head ?? null) : null;
    setPinned(null);
    const trimmed = notes.trim();
    sentFor.current = { head, flow: entry.flow };
    cmd.send({
      kind: "merge",
      payload: {
        issue: entry.issue,
        action,
        flow: entry.flow,
        ...(trimmed ? { notes: trimmed } : {}),
        ...(pinnedHead ? { head: pinnedHead } : {}),
      },
    });
  };
  return (
    <div className="space-y-2">
      <label htmlFor={fieldId} className="block text-sm font-medium">
        Notes
      </label>
      <textarea
        id={fieldId}
        className="w-full rounded border border-slate-300 p-2"
        rows={2}
        value={notes}
        disabled={locked}
        aria-describedby={hintId}
        onChange={(ev) => setNotes(ev.target.value)}
      />
      <p id={hintId} className="text-xs text-slate-500">
        Send back needs notes saying what to change.
      </p>
      {head !== null ? (
        <p className="text-sm">Merges {head.slice(0, 7)}</p>
      ) : (
        <p className="text-sm text-amber-700">Not checked: no recorded head</p>
      )}
      {moved && (
        <p role="status" className="text-sm text-amber-700">
          {MOVED_TEXT}
        </p>
      )}
      <div className="flex flex-wrap gap-2">
        {confirming ? (
          <>
            <button
              type="button"
              className="rounded bg-green-700 px-3 py-1 text-white disabled:opacity-50"
              disabled={locked}
              onClick={() => act("merge")}
            >
              Confirm merge
            </button>
            <button
              type="button"
              className="rounded border border-slate-400 px-3 py-1"
              onClick={() => setConfirming(false)}
            >
              Cancel
            </button>
          </>
        ) : (
          <button
            type="button"
            className="rounded bg-green-600 px-3 py-1 text-white disabled:opacity-50"
            disabled={locked}
            onClick={() => {
              setMoved(false);
              setPinned({ head, flow: entry.flow });
              setConfirming(true);
            }}
          >
            Merge
          </button>
        )}
        <button
          type="button"
          className="rounded border border-slate-400 px-3 py-1 disabled:opacity-50"
          disabled={locked || notes.trim() === ""}
          onClick={() => act("send_back")}
        >
          Send back
        </button>
        <button
          type="button"
          className="rounded border border-red-500 px-3 py-1 text-red-700 disabled:opacity-50"
          disabled={locked}
          onClick={() => act("stop")}
        >
          Stop
        </button>
      </div>
      <CommandState phase={cmd.phase} error={cmd.error} />
      {cmd.phase === "failed" && repeatsMoved(cmd.error) && (
        <p className="text-sm text-amber-700">
          If this repeats, deciding again will not help: use Send back with
          notes to re-ship.
        </p>
      )}
    </div>
  );
}

function repeatsMoved(error: string | null | undefined): boolean {
  return !!error && error.includes("branch moved");
}

function StopBox(props: { entry: NeedsEntry; disabled?: boolean }) {
  const { entry, disabled } = props;
  return (
    <div className="space-y-2">
      <StopSummary
        stage={entry.stage}
        cls={entry.cls}
        reason={entry.reason}
        evidence={entry.evidence}
        repo={entry.repo}
        flow={entry.flow}
        worktree={entry.worktree ?? null}
        blocked={entry.blocked ?? null}
        lastRefusal={entry.last_refusal ?? null}
      />
      {entry.flow ? (
        <a
          className="text-sm text-blue-700 underline"
          href={flowHref(entry.repo, entry.flow)}
        >
          Open flow
        </a>
      ) : null}
      <StopActions
        repo={entry.repo}
        issue={entry.issue}
        stage={entry.stage}
        blocked={entry.blocked ?? null}
        dirty={entry.dirty}
        dirtyProtected={entry.dirty_protected}
        gitInProgress={entry.git_in_progress}
        disabled={disabled}
      />
    </div>
  );
}

function sanitizeId(text: string): string {
  return text.replace(/[^A-Za-z0-9_-]/g, "_");
}

export function TicketRow(props: {
  entry: NeedsEntry;
  worktree: string | null;
  expanded: boolean;
  onToggle: () => void;
  color?: string | null;
  issueUrlBase?: string | null;
  readOnly?: boolean;
}) {
  const { entry, worktree, expanded, onToggle, color, issueUrlBase, readOnly } =
    props;
  const answer = useCommand(entry.repo);
  const reply = useReplyFlow(entry);

  // Cards whose answer was accepted: kept disabled until a new batch of cards arrives.
  const [answered, setAnswered] = useState<ReadonlySet<string>>(new Set());
  const lastCard = useRef<string | null>(null);
  const seen = useRef<Set<string>>(new Set());
  // R3: the last non-empty similar list per card id from an enriched entry, so precedents in an open row
  // do not vanish when the ticket leaves the server's top 3 (an unenriched entry sends `similar: []`).
  const similarRef = useRef<Map<string, Similar[]>>(new Map());

  useEffect(() => {
    if (answer.phase === "failed" && lastCard.current) {
      const failed = lastCard.current;
      lastCard.current = null;
      setAnswered((s) => {
        const next = new Set(s);
        next.delete(failed);
        return next;
      });
    }
  }, [answer.phase]);

  // A card id never seen before means a new batch: forget the old receipt and answered marks.
  const ids = entry.cards.map((c) => c.id);
  const idsKey = ids.join("\n");
  const resetReply = reply.reset;
  useEffect(() => {
    const fresh = idsKey
      .split("\n")
      .filter((id) => id && !seen.current.has(id));
    if (fresh.length === 0) return;
    const firstBatch = seen.current.size === 0;
    for (const id of fresh) seen.current.add(id);
    if (firstBatch) return;
    setAnswered(new Set());
    resetReply();
  }, [idsKey, resetReply]);

  // Hide only the cards the receipt reports as settled; cards still open stay answerable.
  const settled = new Set(
    (reply.receipt?.cards ?? [])
      .filter((c) => c.after !== "open")
      .map((c) => c.card),
  );
  const cards = entry.cards.filter((c) => !settled.has(c.id));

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

  const bodyId = `ticket-body-${sanitizeId(entry.repo)}-${entry.issue}`;
  const titleId = `ticket-title-${sanitizeId(entry.repo)}-${entry.issue}`;

  return (
    <article
      data-testid={`ticket-${entry.repo}-${entry.issue}`}
      className={`space-y-3 rounded-lg border border-slate-300 p-4 ${readOnly ? "opacity-60" : ""}`}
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
      />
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
          <>
            {cards.map((c) => {
              // The retained list stands in only while the entry is unenriched.
              const similar = enriched
                ? c.similar
                : (similarRef.current.get(c.id) ?? c.similar);
              return (
                <Card
                  key={c.id}
                  card={{
                    ...c,
                    similar,
                  }}
                  disabled={
                    readOnly || answer.busy || reply.busy || answered.has(c.id)
                  }
                  onAnswer={(option) => {
                    lastCard.current = c.id;
                    setAnswered((s) => new Set(s).add(c.id));
                    answer.send({
                      kind: "answer_option",
                      payload: { issue: entry.issue, card: c.id, option },
                    });
                  }}
                  onAnswerText={(option, text) =>
                    // flow3's fast path takes only an exact "card: option" line, so an option that needs text
                    // goes as a reply the voice model places on the card.
                    reply.submit(`${c.id}: ${option} — ${text}`)
                  }
                  enriched={entry.enriched}
                  issueUrlBase={issueUrlBase}
                />
              );
            })}
            <CommandState phase={answer.phase} error={answer.error} />
            {reply.receipt && <Receipt receipt={reply.receipt} />}
            <ReplyBox
              entry={entry}
              busy={reply.busy}
              done={reply.done}
              disabled={readOnly}
              onSubmit={reply.submit}
            />
            <CommandState
              phase={reply.receipt ? "idle" : reply.phase}
              error={reply.error}
            />
          </>
        )}
        {entry.kind === "merge_gate" && (
          <MergeGate entry={entry} disabled={readOnly} />
        )}
        {entry.kind === "stop" && <StopBox entry={entry} disabled={readOnly} />}
      </section>
    </article>
  );
}
