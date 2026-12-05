import { useQuery } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { getReceipt } from "../api";
import { Card } from "../components/Card";
import { CommandState } from "../components/CommandState";
import { Receipt } from "../components/Receipt";
import type {
  MergeAction,
  NeedsEntry,
  OrchestratorState,
  Snapshot,
} from "../types";
import { COMMAND_POLL_MS, isTerminal, useCommand } from "../useCommand";

function shellQuote(text: string): string {
  return `'${text.replace(/'/g, "'\\''")}'`;
}

function waited(secs: number): string {
  if (secs < 90) return `${Math.round(secs)}s`;
  if (secs < 5400) return `${Math.round(secs / 60)}m`;
  return `${(secs / 3600).toFixed(1)}h`;
}

function visible(snapshot: Snapshot, e: NeedsEntry): boolean {
  const hidden = snapshot.view.repos[e.repo]?.shown === false;
  return !hidden || e.priority === "urgent";
}

function worktreeOf(snapshot: Snapshot, e: NeedsEntry): string | null {
  const rows = snapshot.flows[e.repo] ?? [];
  return rows.find((r) => r.name === e.flow)?.worktree ?? null;
}

/**
 * A reply: send it, then follow both the command (GET /api/command) and its receipt (GET /api/receipt).
 * Done once the receipt exists or the command has settled; a failed command is shown as an error.
 */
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
  onSubmit: (text: string) => void;
}) {
  const { entry, busy, done, onSubmit } = props;
  const [text, setText] = useState("");
  const fieldId = `reply-${entry.repo}-${entry.issue}`;

  useEffect(() => {
    if (done) setText("");
  }, [done]);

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
        disabled={busy}
        onChange={(ev) => setText(ev.target.value)}
      />
      <button
        type="button"
        className="rounded bg-blue-600 px-3 py-1 text-white disabled:opacity-50"
        disabled={busy || text.trim() === ""}
        onClick={() => onSubmit(text)}
      >
        Send reply
      </button>
    </div>
  );
}

function MergeGate(props: { entry: NeedsEntry }) {
  const { entry } = props;
  const [notes, setNotes] = useState("");
  const [confirming, setConfirming] = useState(false);
  const cmd = useCommand(entry.repo);
  const fieldId = `notes-${entry.repo}-${entry.issue}`;
  const hintId = `notes-hint-${entry.repo}-${entry.issue}`;
  // Once a decision is accepted it is not offered again; a failure offers it again.
  const locked = cmd.busy || cmd.sent;
  const act = (action: MergeAction) => {
    setConfirming(false);
    const trimmed = notes.trim();
    cmd.send({
      kind: "merge",
      payload: trimmed
        ? { issue: entry.issue, action, notes: trimmed }
        : { issue: entry.issue, action },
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
            onClick={() => setConfirming(true)}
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
    </div>
  );
}

function StopBox(props: { entry: NeedsEntry }) {
  const { entry } = props;
  const cmd = useCommand(entry.repo);
  return (
    <div className="space-y-2">
      <p className="text-sm text-red-700">{entry.reason ?? "stopped"}</p>
      <button
        type="button"
        className="rounded border border-slate-400 px-3 py-1 disabled:opacity-50"
        disabled={cmd.busy || cmd.sent}
        onClick={() =>
          cmd.send({ kind: "resume", payload: { issue: entry.issue } })
        }
      >
        Resume
      </button>
      <CommandState phase={cmd.phase} error={cmd.error} />
    </div>
  );
}

function CopyCommand(props: { worktree: string | null }) {
  const [state, setState] = useState<"idle" | "copied" | "failed">("idle");
  if (!props.worktree) return null;
  const command = `cd ${shellQuote(props.worktree)} && claude`;
  return (
    <button
      type="button"
      className="rounded border border-slate-300 px-2 py-1 text-xs"
      onClick={async () => {
        try {
          if (!navigator.clipboard) throw new Error("no clipboard");
          await navigator.clipboard.writeText(command);
          setState("copied");
        } catch {
          setState("failed");
        }
      }}
    >
      {state === "copied"
        ? "Copied"
        : state === "failed"
          ? "Copy failed"
          : "Copy Claude command"}
    </button>
  );
}

function OrchestratorWarning(props: {
  repo: string;
  state: OrchestratorState | undefined;
}) {
  const { repo, state } = props;
  if (!state) return null;
  if (!state.alive) {
    return (
      <p role="alert" className="text-sm text-amber-800">
        No orchestrator is running for {repo}: commands are refused until one
        starts.
        {state.last_error ? ` Last error: ${state.last_error}` : ""}
      </p>
    );
  }
  if (state.last_error) {
    return (
      <p role="alert" className="text-sm text-amber-800">
        Orchestrator for {repo} reported an error: {state.last_error}
      </p>
    );
  }
  return null;
}

function Ticket(props: {
  entry: NeedsEntry;
  worktree: string | null;
  orchestrator: OrchestratorState | undefined;
}) {
  const { entry, worktree, orchestrator } = props;
  const answer = useCommand(entry.repo);
  const reply = useReplyFlow(entry);
  // Cards whose answer was accepted: kept disabled until a new batch of cards arrives.
  const [answered, setAnswered] = useState<ReadonlySet<string>>(new Set());
  const lastCard = useRef<string | null>(null);
  const seen = useRef<Set<string>>(new Set());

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

  return (
    <article
      data-testid={`ticket-${entry.repo}-${entry.issue}`}
      className="space-y-3 rounded-lg border border-slate-300 p-4"
    >
      <header className="flex flex-wrap items-center gap-2">
        <span className="text-xs uppercase text-slate-500">{entry.repo}</span>
        <h2 className="font-semibold">{entry.title}</h2>
        <span className="rounded bg-slate-100 px-2 text-xs">
          {entry.priority}
        </span>
        <span className="text-xs text-slate-500">
          #{entry.issue} {entry.stage}, waiting {waited(entry.waiting_secs)}
        </span>
        <CopyCommand worktree={worktree} />
      </header>
      <OrchestratorWarning repo={entry.repo} state={orchestrator} />
      {entry.kind === "question" && (
        <>
          {cards.map((c) => (
            <Card
              key={c.id}
              card={c}
              disabled={answer.busy || reply.busy || answered.has(c.id)}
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
            />
          ))}
          <CommandState phase={answer.phase} error={answer.error} />
          {reply.receipt && <Receipt receipt={reply.receipt} />}
          <ReplyBox
            entry={entry}
            busy={reply.busy}
            done={reply.done}
            onSubmit={reply.submit}
          />
          <CommandState
            phase={reply.receipt ? "idle" : reply.phase}
            error={reply.error}
          />
        </>
      )}
      {entry.kind === "merge_gate" && <MergeGate entry={entry} />}
      {entry.kind === "stop" && <StopBox entry={entry} />}
    </article>
  );
}

export function NeedsYou(props: { snapshot: Snapshot }) {
  const { snapshot } = props;
  const shown = snapshot.needs.top.filter((e) => visible(snapshot, e));
  const rest = Object.entries(snapshot.needs.rest);
  return (
    <div className="space-y-4">
      {shown.length === 0 && (
        <p className="text-slate-500">Nothing is waiting on you.</p>
      )}
      {shown.map((e) => (
        <Ticket
          key={`${e.repo}-${e.issue}`}
          entry={e}
          worktree={worktreeOf(snapshot, e)}
          orchestrator={snapshot.orchestrators?.[e.repo]}
        />
      ))}
      {rest.length > 0 && (
        <div data-testid="needs-rest" className="text-sm text-slate-600">
          <h3 className="font-medium">Also waiting</h3>
          <ul>
            {rest.map(([repo, kinds]) => (
              <li key={repo}>
                {repo}:{" "}
                {Object.entries(kinds)
                  .map(([k, n]) => `${n} ${k}`)
                  .join(", ")}
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}
