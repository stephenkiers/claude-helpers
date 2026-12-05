import { useMutation, useQuery } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { ApiError, getReceipt, postCommand } from "../api";
import { Card } from "../components/Card";
import { Receipt } from "../components/Receipt";
import type { CommandKind, NeedsEntry, Snapshot } from "../types";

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

function useSend(repo: string) {
  return useMutation({
    mutationFn: (v: { kind: CommandKind; payload: Record<string, unknown> }) =>
      postCommand(repo, v.kind, v.payload),
  });
}

function errorText(err: unknown): string {
  return err instanceof ApiError || err instanceof Error
    ? err.message
    : "request failed";
}

function useReplyFlow(entry: NeedsEntry) {
  const [pendingId, setPendingId] = useState<string | null>(null);
  const send = useSend(entry.repo);
  const receipt = useQuery({
    queryKey: ["receipt", entry.repo, pendingId],
    queryFn: () => getReceipt(entry.repo, pendingId ?? ""),
    enabled: pendingId !== null,
    retry: false,
    refetchInterval: (q) => (q.state.data ? false : 1000),
  });
  const done = pendingId !== null && receipt.data !== undefined;
  const busy = send.isPending || (pendingId !== null && !done);
  function submit(text: string) {
    setPendingId(null);
    send.mutate(
      { kind: "reply", payload: { issue: entry.issue, text } },
      { onSuccess: (r) => setPendingId(r.id) },
    );
  }
  return {
    busy,
    done,
    receipt: done ? receipt.data : undefined,
    error: send.isError ? errorText(send.error) : null,
    submit,
  };
}

function ReplyBox(props: {
  entry: NeedsEntry;
  busy: boolean;
  done: boolean;
  error: string | null;
  onSubmit: (text: string) => void;
}) {
  const { entry, busy, done, error, onSubmit } = props;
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
      {error && <p className="text-sm text-red-700">{error}</p>}
    </div>
  );
}

function MergeGate(props: { entry: NeedsEntry }) {
  const { entry } = props;
  const [notes, setNotes] = useState("");
  const send = useSend(entry.repo);
  const fieldId = `notes-${entry.repo}-${entry.issue}`;
  const act = (action: "merge" | "send_back" | "stop") =>
    send.mutate({
      kind: "merge",
      payload: { issue: entry.issue, action, notes },
    });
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
        onChange={(ev) => setNotes(ev.target.value)}
      />
      <div className="flex gap-2">
        <button
          type="button"
          className="rounded bg-green-600 px-3 py-1 text-white"
          onClick={() => act("merge")}
        >
          Merge
        </button>
        <button
          type="button"
          className="rounded border border-slate-400 px-3 py-1"
          onClick={() => act("send_back")}
        >
          Send back
        </button>
        <button
          type="button"
          className="rounded border border-red-500 px-3 py-1 text-red-700"
          onClick={() => act("stop")}
        >
          Stop
        </button>
      </div>
      {send.isError && (
        <p className="text-sm text-red-700">{errorText(send.error)}</p>
      )}
    </div>
  );
}

function StopBox(props: { entry: NeedsEntry }) {
  const { entry } = props;
  const send = useSend(entry.repo);
  return (
    <div className="space-y-2">
      <p className="text-sm text-red-700">{entry.reason ?? "stopped"}</p>
      <button
        type="button"
        className="rounded border border-slate-400 px-3 py-1"
        onClick={() =>
          send.mutate({ kind: "resume", payload: { issue: entry.issue } })
        }
      >
        Resume
      </button>
      {send.isError && (
        <p className="text-sm text-red-700">{errorText(send.error)}</p>
      )}
    </div>
  );
}

function CopyCommand(props: { worktree: string | null }) {
  const [copied, setCopied] = useState(false);
  if (!props.worktree) return null;
  const command = `cd ${shellQuote(props.worktree)} && claude`;
  return (
    <button
      type="button"
      className="rounded border border-slate-300 px-2 py-1 text-xs"
      onClick={() => {
        void navigator.clipboard?.writeText(command);
        setCopied(true);
      }}
    >
      {copied ? "Copied" : "Copy Claude command"}
    </button>
  );
}

function Ticket(props: { entry: NeedsEntry; worktree: string | null }) {
  const { entry, worktree } = props;
  const send = useSend(entry.repo);
  const reply = useReplyFlow(entry);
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
      {entry.kind === "question" && (
        <>
          {(reply.receipt ? [] : entry.cards).map((c) => (
            <Card
              key={c.id}
              card={c}
              disabled={send.isPending}
              onAnswer={(option) =>
                send.mutate({
                  kind: "answer_option",
                  payload: { issue: entry.issue, card: c.id, option },
                })
              }
            />
          ))}
          {send.isError && (
            <p className="text-sm text-red-700">{errorText(send.error)}</p>
          )}
          {reply.receipt && <Receipt receipt={reply.receipt} />}
          <ReplyBox
            entry={entry}
            busy={reply.busy}
            done={reply.done}
            error={reply.error}
            onSubmit={reply.submit}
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
