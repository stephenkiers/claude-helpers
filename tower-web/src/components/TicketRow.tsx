import { useQuery } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { getReceipt } from "../api";
import { composeReply, draftKey, useDrafts, useRejected } from "../drafts";
import type { MergeAction, NeedsEntry, Similar } from "../types";
import { COMMAND_POLL_MS, isTerminal, useCommand } from "../useCommand";
import { Card } from "./Card";
import { CommandState } from "./CommandState";
import { MergeRecapPanel, useMergeRecap } from "./MergeRecapPanel";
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
  failed: boolean;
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
    if (done && !props.failed) setText("");
  }, [done, props.failed]);

  const isDisabled = disabled || busy;

  return (
    <div className="space-y-2">
      <label htmlFor={fieldId} className="block text-sm font-medium">
        Reply
      </label>
      {picked > 0 && (
        <p className="text-sm">
          {picked} of {total} answered. Nothing is sent until you press Send
          reply.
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

const MOVED_TEXT = "The branch changed since you looked. Review it again.";

function MergeGate(props: {
  entry: NeedsEntry;
  expanded: boolean;
  disabled?: boolean;
}) {
  const { entry, disabled } = props;
  const recap = useMergeRecap(entry, props.expanded).data;
  // A known conflict takes Merge away; an unknown one does not.
  const conflicted = (recap?.facts?.conflicts?.length ?? 0) > 0;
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
      {conflicted ? (
        <p className="text-sm text-red-700">
          Merge is off: this branch conflicts with {recap?.base}. Update from{" "}
          {recap?.base} settles the conflicts, asks you a question card if the
          two sides disagree, and comes back here. It does not merge the pull
          request.
        </p>
      ) : head !== null ? (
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
        {conflicted ? (
          <button
            type="button"
            className="rounded bg-blue-600 px-3 py-1 text-white disabled:opacity-50"
            disabled={locked}
            onClick={() => act("update")}
          >
            Update from {recap?.base}
          </button>
        ) : confirming ? (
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
  const reply = useReplyFlow(entry);
  const { drafts, update } = useDrafts(entry.repo, entry.issue);
  const { rejected, update: updateRejected } = useRejected(
    entry.repo,
    entry.issue,
  );

  const seen = useRef<Set<string>>(new Set());
  // R3: the last non-empty similar list per card id from an enriched entry, so precedents in an open row
  // do not vanish when the ticket leaves the server's top 3 (an unenriched entry sends `similar: []`).
  const similarRef = useRef<Map<string, Similar[]>>(new Map());

  // A card id never seen before means a new batch: forget the old receipt.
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
    resetReply();
  }, [idsKey, resetReply]);

  // Hide only the cards the receipt reports as settled; cards still open stay answerable.
  const settled = new Set(
    (reply.receipt?.cards ?? [])
      .filter((c) => c.after !== "open")
      .map((c) => c.card),
  );
  const cards = entry.cards.filter((c) => !settled.has(c.id));
  const picked = cards.filter((c) => drafts[draftKey(c)]).length;

  const rowId = `${sanitizeId(entry.repo)}-${entry.issue}`;
  const cardDomId = (id: string) => `card-${rowId}-${sanitizeId(id)}`;
  const replyDomId = `replybox-${rowId}`;

  // Folding a picked card moves the page under the reader, so bring the next open question to the top
  // (the reply box once none is left). It runs after the fold has rendered.
  const [jumpTo, setJumpTo] = useState<string | null>(null);
  useEffect(() => {
    if (jumpTo === null) return;
    document.getElementById(jumpTo)?.scrollIntoView?.({ block: "start" });
    setJumpTo(null);
  }, [jumpTo]);

  function nextAfter(id: string): string {
    const at = cards.findIndex((c) => c.id === id);
    const next = cards.slice(at + 1).find((c) => !drafts[draftKey(c)]);
    return next ? cardDomId(next.id) : replyDomId;
  }

  // A receipt says what flow3 recorded, so its cards' picks are spent: one still open shows as open.
  const receipt = reply.receipt;
  const applied = useRef<typeof receipt>(undefined);
  useEffect(() => {
    if (!receipt || applied.current === receipt) return;
    applied.current = receipt;
    const ids = new Set((receipt.cards ?? []).map((c) => c.card));
    update((next) => {
      for (const key of Object.keys(next)) {
        if (ids.has(key.split("\n")[0] ?? "")) delete next[key];
      }
    });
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
                <div key={c.id} id={cardDomId(c.id)} className="scroll-mt-4">
                  <Card
                    card={{
                      ...c,
                      similar,
                    }}
                    disabled={readOnly || reply.busy}
                    draft={drafts[draftKey(c)]}
                    onDraft={(draft) => {
                      update((next) => {
                        if (draft) next[draftKey(c)] = draft;
                        else delete next[draftKey(c)];
                      });
                      if (draft) setJumpTo(nextAfter(c.id));
                    }}
                    rejected={rejected[draftKey(c)]}
                    onRejected={(ids) =>
                      updateRejected((next) => {
                        if (ids.length > 0) next[draftKey(c)] = ids;
                        else delete next[draftKey(c)];
                      })
                    }
                    enriched={entry.enriched}
                    issueUrlBase={issueUrlBase}
                  />
                </div>
              );
            })}
            {reply.receipt && <Receipt receipt={reply.receipt} />}
            <div id={replyDomId} className="scroll-mt-4">
              <ReplyBox
                entry={entry}
                busy={reply.busy}
                done={reply.done}
                failed={reply.phase === "failed"}
                disabled={readOnly}
                picked={picked}
                total={cards.length}
                onSubmit={(text) =>
                  reply.submit(composeReply(cards, drafts, text))
                }
              />
            </div>
            <CommandState
              phase={reply.receipt ? "idle" : reply.phase}
              error={reply.error}
            />
          </>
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
