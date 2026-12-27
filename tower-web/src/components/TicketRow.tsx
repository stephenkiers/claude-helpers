import { useEffect, useRef, useState } from "react";
import {
  composeReply,
  draftKey,
  isPicked,
  loadSendId,
  saveSendId,
  useDrafts,
  useRejected,
} from "../drafts";
import { sanitizeId, ticketDomId, useJump } from "../focus";
import { flowUrl } from "../links";
import { useInvalidateSnapshot, useReceipt } from "../queries";
import {
  type Hold,
  isNotFit,
  isPlacedHold,
  type MergeAction,
  type NeedsEntry,
  type QuestionCard,
  type Receipt as ReceiptData,
  type Similar,
  type Suitability,
} from "../types";
import { isTerminal, useCommand } from "../useCommand";
import { Card } from "./Card";
import { CardFeedback, StaleNote } from "./CardFeedback";
import { CardNote } from "./CardNote";
import { CommandState } from "./CommandState";
import { CopyFlowCommand } from "./CopyFlowCommand";
import { HoldControl } from "./HoldControl";
import { HumanSteps } from "./HumanSteps";
import { MergeRecapPanel, useMergeRecap } from "./MergeRecapPanel";
import { Receipt } from "./Receipt";
import { RefRepo } from "./RefLink";
import { StopSummary } from "./StopDetail";
import { StopWays } from "./StopWays";
import { TicketHeader } from "./TicketHeader";
import { refusedText } from "./useTicketRow";

/**
 * The receipt is written before the step reads typed words. When a card that follows up on them has arrived
 * since, say so instead of "passed on as written".
 */
function withFollowUps(r: ReceiptData, cards: QuestionCard[]): ReceiptData {
  return {
    ...r,
    entries: r.entries?.map((e) => {
      const next = cards.find((c) => c.followup_of === e.question_id);
      if (e.how !== "own_words" || !next) return e;
      return { ...e, how: next.open_reason ? "sent_back" : "followup" };
    }),
  };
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
  // Open human steps block Merge (every open step, from the view); a step that appears cancels a confirm.
  const steps = entry.steps ?? null;
  const openSteps = steps?.open ?? 0;

  useEffect(() => {
    if (confirming && openSteps > 0) {
      setConfirming(false);
      setPinned(null);
    }
  }, [confirming, openSteps]);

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
      {steps && steps.total > 0 && props.expanded && !disabled && (
        <HumanSteps repo={entry.repo} issue={entry.issue} view={steps} />
      )}
      {openSteps > 0 && (
        <p className="text-sm font-medium text-amber-800">
          {`Merge is off: ${openSteps} ${openSteps === 1 ? "step" : "steps"} left for you`}
        </p>
      )}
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
            disabled={locked || openSteps > 0}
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
          className="rounded border border-slate-400 px-3 py-1 disabled:opacity-50"
          disabled={locked}
          title="One more fix round on Sonnet over every open fix item, then ship. Not reviewed again."
          onClick={() => act("finish_sonnet")}
        >
          Finish with Sonnet
        </button>
        <button
          type="button"
          className="rounded border border-slate-400 px-3 py-1 disabled:opacity-50"
          disabled={locked}
          title="Finish the open fix items yourself in the ticket's worktree."
          onClick={() => act("finish_hand")}
        >
          Finish by hand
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
      <StaleNote stale={entry.stale} commitsSince={entry.commits_since} />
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
        copy={entry.copy ?? null}
        card={entry.card ?? null}
        actions={entry.actions ?? null}
      />
      {entry.flow ? (
        <a
          className="text-sm text-blue-700 underline"
          href={flowUrl(entry.repo, entry.flow)}
        >
          Open flow
        </a>
      ) : null}
      <StopWays entry={entry} disabled={disabled} />
    </div>
  );
}

/** Plain text for a model's words: control characters and runs of spaces to one space, capped. */
function plainLine(s: string, max: number): string {
  const one = s
    .replace(/\p{Cc}+/gu, " ")
    .replace(/\s+/g, " ")
    .trim();
  return one.length > max ? `${one.slice(0, max - 1)}…` : one;
}

const REASON_MAX = 200;

/** The collapsed tag of a not_fit ticket: what it looks like, or that the human declined it. */
export function NotFitTag({ suitability }: { suitability: Suitability }) {
  return (
    <p className="flex flex-wrap items-center gap-2 text-sm">
      <span className="rounded bg-slate-200 px-1 text-xs text-slate-800">
        not for flow3
      </span>
      <span>
        {suitability.state === "judged"
          ? `Looks like ${plainLine(suitability.looks_like, 80)}`
          : "You chose not to build this"}
      </span>
    </p>
  );
}

/**
 * The expanded block of a not_fit ticket: why flow3 will not run it, a copyable prompt built in
 * code, and the two ways on. No Resume: a not_fit stop is answered by Run anyway or Remove.
 */
export function NotFitBlock(props: {
  repo: string;
  issue: number;
  suitability: Suitability;
  disabled?: boolean;
}) {
  const { repo, issue, suitability, disabled } = props;
  const runCmd = useCommand(repo);
  const removeCmd = useCommand(repo);
  const busy = runCmd.busy || removeCmd.busy;
  return (
    <div className="space-y-2 text-sm">
      <h4 className="font-semibold">Not something to run in flow3</h4>
      {suitability.state === "judged" ? (
        <>
          <p>Looks like: {plainLine(suitability.looks_like, 80)}</p>
          <p>
            <span className="font-medium">Why:</span>{" "}
            {plainLine(suitability.reason, REASON_MAX)}
          </p>
          <p>
            <span className="font-medium">Try instead:</span>{" "}
            {plainLine(suitability.suggestion, 80)}
          </p>
        </>
      ) : (
        <>
          <p>You chose not to build this</p>
          <p>
            <span className="font-medium">Why:</span>{" "}
            {plainLine(suitability.reason, REASON_MAX)}
          </p>
        </>
      )}
      <div className="flex flex-wrap gap-2">
        <CopyFlowCommand
          command={suitability.copy_prompt}
          label="Copy prompt"
          text="Copy prompt"
          className="rounded border border-slate-400 px-3 py-1 disabled:opacity-50"
        />
        <button
          type="button"
          className="rounded bg-blue-600 px-3 py-1 text-white disabled:opacity-50"
          disabled={disabled || busy}
          onClick={() =>
            runCmd.send({
              kind: "run_anyway",
              payload: { issue, text_sha: suitability.text_sha },
            })
          }
        >
          Run anyway
        </button>
        <button
          type="button"
          className="rounded border border-red-500 px-3 py-1 text-red-700 disabled:opacity-50"
          disabled={disabled || busy}
          onClick={() =>
            removeCmd.send({ kind: "remove_not_fit", payload: { issue } })
          }
        >
          Remove from queue
        </button>
      </div>
      <p className="text-xs text-slate-500">
        Edit the ticket, then run it again to re-check.
      </p>
      <CommandState
        phase={runCmd.phase !== "idle" ? runCmd.phase : removeCmd.phase}
        error={runCmd.error ?? removeCmd.error}
      />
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
  /** The last successful receipt of an earlier mount of this ticket's row. */
  keptReceipt?: ReceiptData;
  /** Keep this ticket's receipt for a later mount; undefined forgets it. */
  onReceipt?: (receipt: ReceiptData | undefined) => void;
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
    keptReceipt,
    onReceipt,
  } = props;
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

  // A card id never seen before means a new batch: forget the old receipt, unless every new card follows up
  // on a card that receipt covers. It then still says what became of the person's words.
  const ids = entry.cards.map((c) => c.id);
  const idsKey = ids.join("\n");
  const inFlight = reply.inFlight;
  const resetReply = reply.reset;
  const answeredIds = new Set((reply.receipt?.cards ?? []).map((c) => c.card));
  const followUps = entry.cards
    .filter((c) => c.followup_of && answeredIds.has(c.followup_of))
    .map((c) => c.id)
    .join("\n");
  useEffect(() => {
    const fresh = idsKey
      .split("\n")
      .filter((id) => id && !seen.current.has(id));
    if (fresh.length === 0) return;
    const firstBatch = seen.current.size === 0;
    for (const id of fresh) seen.current.add(id);
    if (firstBatch) return;
    // A reply still waiting for its receipt is not forgotten because new cards arrived.
    const follows = new Set(followUps.split("\n"));
    if (!inFlight && !fresh.every((id) => follows.has(id))) {
      resetReply();
      onReceipt?.(undefined);
    }
  }, [idsKey, followUps, resetReply, inFlight, onReceipt]);

  // Hide only the cards a successful receipt reports as settled; cards still open stay answerable.
  const okReceipt = reply.ok ? reply.receipt : undefined;
  const settled = new Set(
    (okReceipt?.cards ?? [])
      .filter((c) => c.after !== "open")
      .map((c) => c.card),
  );
  const cards = entry.cards.filter((c) => !settled.has(c.id));
  // A kept receipt is only shown, never used to hide cards: a later batch may reuse a card id. It is shown
  // while every card is one it left open or follows up on one it covers.
  const kept = new Map(
    (keptReceipt?.cards ?? []).map((c) => [c.card, c.after]),
  );
  const keptFits = entry.cards.every((c) =>
    kept.has(c.id)
      ? kept.get(c.id) === "open"
      : c.followup_of !== undefined && kept.has(c.followup_of ?? ""),
  );
  const shownReceipt =
    okReceipt ??
    (!reply.receipt && !inFlight && keptFits ? keptReceipt : undefined);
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
    onReceipt?.(receipt);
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
      {isNotFit(entry) && !expanded ? (
        <NotFitTag suitability={entry.suitability} />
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
            {shownReceipt && (
              <Receipt receipt={withFollowUps(shownReceipt, entry.cards)} />
            )}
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
        {entry.kind === "human_steps" &&
          expanded &&
          !readOnly &&
          entry.steps && (
            <HumanSteps
              repo={entry.repo}
              issue={entry.issue}
              view={entry.steps}
            />
          )}
        {entry.kind === "merge_gate" && (
          <>
            {expanded && <MergeRecapPanel entry={entry} />}
            <MergeGate entry={entry} expanded={expanded} disabled={readOnly} />
            <CardNote entry={entry} disabled={readOnly} />
          </>
        )}
        {entry.kind === "stop" &&
          (isNotFit(entry) ? (
            <NotFitBlock
              repo={entry.repo}
              issue={entry.issue}
              suitability={entry.suitability}
              disabled={readOnly}
            />
          ) : (
            <StopBox entry={entry} disabled={readOnly} />
          ))}
        {expanded && !readOnly ? <CardFeedback entry={entry} /> : null}
      </section>
    </article>
  );
}
