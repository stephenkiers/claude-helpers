import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import {
  ApiError,
  getCheckLimits,
  getCheckQueue,
  getCommand,
  moveCheck,
  setCheckLimit,
} from "../api";
import { formatDuration } from "../time";
import type { CheckLimit, CommandRecord, LineupTicket, MoveTo } from "../types";
import { COMMAND_POLL_MS, isTerminal } from "../useCommand";

const SOURCE_TEXT: Record<string, string> = {
  env: "environment variable",
  "flow.yaml": "flow.yaml",
  "repo-file": "repo file",
  default: "default",
  override: "override",
};

function isLimit(x: unknown): x is CheckLimit {
  if (!x || typeof x !== "object") return false;
  const o = x as Record<string, unknown>;
  return (
    typeof o.repo === "string" &&
    typeof o.value === "number" &&
    typeof o.source === "string" &&
    typeof o.editable === "boolean" &&
    typeof o.min === "number" &&
    typeof o.max === "number"
  );
}

export function useCheckLimits() {
  return useQuery({
    queryKey: ["check-limits"],
    queryFn: async () => (await getCheckLimits()).filter(isLimit),
    refetchInterval: 5000,
  });
}

/** Poll one command until it settles (or about two minutes pass); null when it never settled. */
async function follow(repo: string, id: string): Promise<CommandRecord | null> {
  for (let i = 0; i < 120; i++) {
    const rec = await getCommand(repo, id);
    if (rec && isTerminal(rec)) return rec;
    await new Promise((r) => setTimeout(r, COMMAND_POLL_MS));
  }
  return null;
}

function errMsg(err: unknown): string {
  return err instanceof ApiError || err instanceof Error
    ? err.message
    : "request failed";
}

/** What a settled command shows inline: null when it simply worked. */
function outcomeText(rec: CommandRecord | null): string | null {
  if (!rec) return "Still waiting for the orchestrator.";
  if (rec.status === "ok") return null;
  if (rec.status === "dry_run") return "Dry run: recorded, not applied";
  return rec.detail || `Command ${rec.status}`;
}

/** One shared query: the panel and every open flow drawer read the same cached answer. */
export function useCheckQueue() {
  return useQuery({
    queryKey: ["check-queue"],
    queryFn: getCheckQueue,
    refetchInterval: 5000,
  });
}

function basename(path: string | null): string {
  if (!path) return "";
  const parts = path.split("/").filter(Boolean);
  return parts[parts.length - 1] ?? path;
}

export function ordinal(n: number): string {
  const rem = n % 100;
  if (rem >= 11 && rem <= 13) return `${n}th`;
  return `${n}${["th", "st", "nd", "rd"][n % 10 > 3 ? 0 : n % 10] ?? "th"}`;
}

/** Seconds the ticket has spent in its state, counting on by `extra` since the data arrived. */
function secsIn(t: LineupTicket, extra: number): number | null {
  const base = t.state === "running" ? t.running_secs : t.waiting_secs;
  return base === null ? null : base + extra;
}

/** A hidden repo hides its flow's checks; a check with no flow matches on the queue's <owner>.<name> key. */
export function isHiddenTicket(
  t: LineupTicket,
  hidden: (repo: string) => boolean,
  repos: string[],
): boolean {
  if (t.flow) return hidden(t.flow.repo);
  return repos.some(
    (r) => hidden(r) && (t.repo === r || t.repo.endsWith(`.${r}`)),
  );
}

/** "behind #670" for a waiter: the flow issue of the ticket ahead, else its label. */
export function behindText(t: LineupTicket): string {
  if (!t.behind) return "";
  if (t.behind.issue !== null) return `behind #${t.behind.issue}`;
  return `behind ${t.behind.label || basename(t.behind.worktree) || "another check"}`;
}

function nameOf(t: LineupTicket): string {
  if (t.flow) return t.flow.issue !== null ? `#${t.flow.issue}` : t.flow.name;
  return t.label || basename(t.worktree) || "a check";
}

/** The confirmation text a move needs, or null when it can be sent at once. */
export function moveWarning(
  t: LineupTicket,
  all: LineupTicket[],
  to: MoveTo,
): string | null {
  if (to === "down") return null;
  const same = all.filter((x) => x.key === t.key);
  const pos = t.position ?? 0;
  const passed = same.filter(
    (x) =>
      x.state === "waiting" &&
      (to === "front"
        ? (x.position ?? 0) < pos
        : (x.position ?? 0) === pos - 1),
  );
  const lines: string[] = [];
  if ((t.band ?? 0) === 0 && passed.some((x) => (x.band ?? 0) === 1)) {
    lines.push("This delays a merge gate check. Move anyway?");
  }
  const running = same.filter((x) => x.state === "running").length;
  const typical = t.typical_secs ?? null;
  const ceiling = t.ceiling_secs ?? null;
  if (typical !== null && ceiling !== null) {
    for (const w of passed) {
      // W's waiters ahead now, plus the mover that will sit in front of it.
      const ahead = (w.position ?? 1) - 1 + 1;
      const est = (w.waiting_secs ?? 0) + typical * (running + ahead);
      if (est > ceiling) {
        lines.push(
          `This may push ${nameOf(w)} past the wait limit (${formatDuration(ceiling)}), after which it runs unqueued.`,
        );
      }
    }
  }
  return lines.length ? lines.join("\n") : null;
}

const BTN =
  "rounded border border-slate-300 px-1 text-xs hover:bg-slate-100 disabled:opacity-40";

function MoveControls({ t, all }: { t: LineupTicket; all: LineupTicket[] }) {
  const qc = useQueryClient();
  const [pending, setPending] = useState<{ to: MoveTo; text: string } | null>(
    null,
  );
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const waiters = all.filter((x) => x.key === t.key && x.state === "waiting");
  const last = Math.max(0, ...waiters.map((x) => x.position ?? 0));
  const pos = t.position ?? 0;

  async function send(to: MoveTo) {
    setPending(null);
    setMessage(null);
    setBusy(true);
    try {
      const r = await moveCheck({
        key: t.key ?? "",
        ticket: t.ticket ?? "",
        enqueued: t.enqueued ?? null,
        to,
      });
      const rec = await follow(r.repo, r.id);
      setMessage(outcomeText(rec));
    } catch (err) {
      setMessage(errMsg(err));
    } finally {
      setBusy(false);
      void qc.invalidateQueries({ queryKey: ["check-queue"] });
    }
  }

  function ask(to: MoveTo) {
    const text = moveWarning(t, all, to);
    if (text) setPending({ to, text });
    else void send(to);
  }

  return (
    <span className="flex flex-wrap items-center gap-1">
      <button
        type="button"
        className={BTN}
        disabled={busy || pos <= 1}
        onClick={() => ask("front")}
      >
        Move to front
      </button>
      <button
        type="button"
        className={BTN}
        disabled={busy || pos <= 1}
        onClick={() => ask("up")}
      >
        Up
      </button>
      <button
        type="button"
        className={BTN}
        disabled={busy || pos >= last}
        onClick={() => ask("down")}
      >
        Down
      </button>
      {pending ? (
        <span
          data-testid="move-confirm"
          className="basis-full whitespace-pre-line text-xs text-amber-800"
        >
          {pending.text}{" "}
          <button
            type="button"
            className={BTN}
            onClick={() => void send(pending.to)}
          >
            Move anyway
          </button>{" "}
          <button
            type="button"
            className={BTN}
            onClick={() => setPending(null)}
          >
            Cancel
          </button>
        </span>
      ) : null}
      {message ? (
        <span role="status" className="basis-full text-xs text-slate-600">
          {message}
        </span>
      ) : null}
    </span>
  );
}

function LimitControl({ limit }: { limit: CheckLimit }) {
  const qc = useQueryClient();
  const [draft, setDraft] = useState<string | null>(null);
  const [zeroAsk, setZeroAsk] = useState(false);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const text = draft ?? String(limit.value);

  async function save(value: number) {
    setZeroAsk(false);
    setMessage(null);
    setBusy(true);
    try {
      const r = await setCheckLimit({ repo: limit.repo, value });
      const rec = await follow(limit.repo, r.id);
      setMessage(outcomeText(rec));
      setDraft(null);
    } catch (err) {
      setMessage(errMsg(err));
    } finally {
      setBusy(false);
      void qc.invalidateQueries({ queryKey: ["check-limits"] });
    }
  }

  function submit() {
    const n = Number(text);
    if (
      text.trim() === "" ||
      !Number.isInteger(n) ||
      n < limit.min ||
      n > limit.max
    ) {
      setMessage(`Enter a whole number from ${limit.min} to ${limit.max}.`);
      return;
    }
    setMessage(null);
    if (n === 0) setZeroAsk(true);
    else void save(n);
  }

  return (
    <li data-testid="limit-row" className="flex flex-wrap items-center gap-x-2">
      <span>
        {limit.repo}: {limit.value} at a time &middot;{" "}
        {SOURCE_TEXT[limit.source] ?? limit.source}
      </span>
      {limit.editable ? (
        <>
          <input
            type="number"
            aria-label={`Checks at a time for ${limit.repo}`}
            className="w-14 rounded border border-slate-300 px-1 text-xs"
            min={limit.min}
            max={limit.max}
            value={text}
            onChange={(e) => {
              setDraft(e.target.value);
              setZeroAsk(false);
            }}
          />
          <button
            type="button"
            className={BTN}
            disabled={busy}
            onClick={submit}
          >
            Save
          </button>
        </>
      ) : (
        <span className="text-xs text-slate-500">{limit.reason}</span>
      )}
      {zeroAsk ? (
        <span className="basis-full text-xs text-amber-800">
          0 means checks bypass the queue and run at once. Save 0 anyway?{" "}
          <button type="button" className={BTN} onClick={() => void save(0)}>
            Save 0
          </button>{" "}
          <button
            type="button"
            className={BTN}
            onClick={() => setZeroAsk(false)}
          >
            Cancel
          </button>
        </span>
      ) : null}
      {message ? (
        <span role="status" className="basis-full text-xs text-slate-600">
          {message}
        </span>
      ) : null}
    </li>
  );
}

function LimitHeader({ hidden }: { hidden: (repo: string) => boolean }) {
  const limits = useCheckLimits();
  const shown = (limits.data ?? []).filter((l) => !hidden(l.repo));
  if (shown.length === 0) return null;
  return (
    <div data-testid="limit-header" className="space-y-0.5">
      <ul className="space-y-0.5">
        {shown.map((l) => (
          <LimitControl key={l.repo} limit={l} />
        ))}
      </ul>
      <p className="text-xs text-slate-500">
        A new limit applies to checks queued after the change. Waiting checks
        keep the limit they queued with.
      </p>
    </div>
  );
}

export function CheckLineup({
  hidden = () => false,
  repos = [],
}: {
  hidden?: (repo: string) => boolean;
  repos?: string[];
}) {
  const q = useCheckQueue();
  const extra = Math.max(
    0,
    Math.floor((Date.now() - (q.dataUpdatedAt || Date.now())) / 1000),
  );
  const tickets = (q.data ?? []).filter(
    (t) => !isHiddenTicket(t, hidden, repos),
  );
  return (
    <section data-testid="check-lineup" className="space-y-1 text-sm">
      <h3 className="text-xs font-semibold uppercase text-slate-500">
        Test lineup
      </h3>
      <LimitHeader hidden={hidden} />
      {q.isError ? (
        <p className="text-slate-500">Check queue unavailable.</p>
      ) : tickets.length === 0 ? (
        <p className="text-slate-500">
          {q.data ? "No checks queued" : "Loading checks..."}
        </p>
      ) : (
        <ol className="space-y-1">
          {tickets.map((t, i) => {
            const secs = secsIn(t, extra);
            return (
              <li
                key={
                  t.key && t.ticket
                    ? `${t.key}-${t.ticket}`
                    : `${t.repo}-${t.worktree}-${t.label}-${i}`
                }
                data-testid={`lineup-${t.state}`}
                className="flex flex-wrap items-center gap-x-2"
              >
                <span className="w-16 text-xs uppercase text-slate-500">
                  {t.state === "running" ? "running" : `#${t.position}`}
                </span>
                {t.flow ? (
                  <a
                    className="text-blue-700 underline"
                    href={`/flow/${encodeURIComponent(t.flow.repo)}/${encodeURIComponent(t.flow.name)}`}
                  >
                    {t.flow.issue !== null ? `#${t.flow.issue}` : t.flow.name}
                    {t.flow.title ? ` ${t.flow.title}` : ""}
                  </a>
                ) : (
                  <span>
                    {t.label || "check"}{" "}
                    <span className="text-slate-500">
                      {basename(t.worktree)}
                    </span>
                  </span>
                )}
                {t.lane === "short" ? (
                  <span
                    data-testid="lineup-short"
                    className="rounded bg-slate-100 px-1 text-xs text-slate-700"
                  >
                    short
                  </span>
                ) : null}
                {t.moved ? (
                  <span
                    data-testid="lineup-moved"
                    className="rounded bg-sky-100 px-1 text-xs text-sky-800"
                  >
                    moved
                  </span>
                ) : null}
                {t.priority === "gate" ? (
                  <span
                    data-testid="lineup-gate"
                    className="rounded bg-amber-100 px-1 text-xs text-amber-800"
                  >
                    gate
                  </span>
                ) : null}
                {t.state === "waiting" && t.score !== undefined ? (
                  <span
                    data-testid="lineup-score"
                    className="text-xs text-slate-500"
                  >
                    {" "}
                    score {t.score}
                  </span>
                ) : null}
                {secs !== null ? (
                  <span className="text-slate-500">
                    {t.state === "running" ? "running" : "waited"}{" "}
                    {formatDuration(secs)}
                  </span>
                ) : null}
                {t.state === "waiting" &&
                t.movable &&
                t.tower_repo &&
                t.key &&
                t.ticket ? (
                  <MoveControls t={t} all={q.data ?? []} />
                ) : null}
              </li>
            );
          })}
        </ol>
      )}
    </section>
  );
}

/** One line for a flow drawer: "Tests: running for 3m 0s" or "Tests: waiting, 2nd in line (behind #670)". Null when none. */
export function flowTestsLine(
  tickets: LineupTicket[] | undefined,
  repo: string,
  flow: string,
  extra = 0,
): string | null {
  const t = (tickets ?? []).find(
    (x) => x.flow?.repo === repo && x.flow.name === flow,
  );
  if (!t) return null;
  const secs = secsIn(t, extra);
  if (t.state === "running")
    return `Tests: running${secs === null ? "" : ` for ${formatDuration(secs)}`}`;
  const behind = behindText(t);
  return `Tests: waiting, ${ordinal(t.position ?? 1)} in line${behind ? ` (${behind})` : ""}`;
}
