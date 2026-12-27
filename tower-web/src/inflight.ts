// Which tickets have a command on its way, so Needs you can move them out of the list at once.
// Sources: this tab's sends (immediate), the snapshot's command records (survive a reload), and the status
// each row polls for its own command, which can be ahead of the snapshot.
import { useMutationState, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { COMMAND_KEY, qk } from "./queries";
import type {
  CommandInput,
  CommandRecord,
  NeedsEntry,
  Snapshot,
} from "./types";
import { isTerminal, SEND_KEY } from "./useCommand";

/** How long after an "ok" the old entry may still be in the snapshot before the row is shown again. */
export const SETTLE_MS = 30_000;
/** A sent command with no record after this long is given up on (the server's command TTL, plus slack). */
const LOST_MS = 660_000;

const MOVING: ReadonlySet<string> = new Set([
  "reply",
  "answer_option",
  "merge",
  "resume",
  "resume_note",
  "release_resume",
  "commit_resume",
  "commit_release_resume",
]);

const MERGE_WHAT: Record<string, string> = {
  merge: "merge",
  send_back: "sent back",
  finish_sonnet: "finish with Sonnet",
  finish_hand: "finish by hand",
  update: "update from main",
  stop: "stop",
};

export interface Flight {
  what: string;
  state: string;
}

interface Sent {
  /** Stable per command: the signature of the entry it was sent for is kept under it. */
  token: string;
  id: string | null;
  repo: string;
  kind: string;
  action: string | null;
  at: number;
  sending: boolean;
  failed: boolean;
}

interface Signature {
  ask: string;
  cards: string[];
}

function signature(e: NeedsEntry): Signature {
  return {
    ask: [e.kind, e.flow, e.head ?? ""].join("|"),
    cards: e.cards.map((c) => c.id),
  };
}

/** A different question or gate, not just some of the same cards answered. */
function isNewAsk(was: Signature, now: Signature): boolean {
  return was.ask !== now.ask || now.cards.some((c) => !was.cards.includes(c));
}

function isDifferent(was: Signature, now: Signature): boolean {
  return isNewAsk(was, now) || was.cards.length !== now.cards.length;
}

function stateOf(
  sent: Sent,
  record: CommandRecord | undefined,
  was: Signature,
  now: Signature,
  time: number,
): string | null {
  if (sent.failed || isNewAsk(was, now)) return null;
  if (sent.sending) return "sending";
  if (!record) {
    return time - sent.at < LOST_MS ? "waiting for the orchestrator" : null;
  }
  if (record.status === "pending") return "waiting for the orchestrator";
  if (record.status === "running") return "running";
  if (record.status !== "ok" || isDifferent(was, now)) return null;
  const done = Date.parse(record.finished_at ?? record.submitted_at ?? "");
  return time - done < SETTLE_MS ? "done, updating" : null;
}

export function insertAtRank(
  order: string[],
  key: string,
  serverKeys: string[],
): string[] {
  const rest = order.filter((k) => k !== key);
  const before = serverKeys.slice(0, serverKeys.indexOf(key)).reverse();
  const anchor = before.find((k) => rest.includes(k));
  const at = anchor === undefined ? 0 : rest.indexOf(anchor) + 1;
  return [...rest.slice(0, at), key, ...rest.slice(at)];
}

/** `repo#issue` of every ticket whose row is out of the list while its command runs. */
export function useInFlight(
  snapshot: Snapshot,
  entries: ReadonlyMap<string, NeedsEntry>,
) {
  const local = useMutationState({
    filters: { mutationKey: SEND_KEY },
    select: (m) => ({
      vars: m.state.variables as { repo: string; c: CommandInput } | undefined,
      id: (m.state.data as { id: string } | undefined)?.id ?? null,
      status: m.state.status,
      at: m.state.submittedAt,
    }),
  });

  // The newest ticket-moving command per ticket.
  const latest = new Map<string, Sent>();
  const offer = (key: string, sent: Sent) => {
    const old = latest.get(key);
    if (!old || sent.at > old.at) latest.set(key, sent);
  };
  const localIds = new Set<string>();
  for (const m of local) {
    const payload = m.vars?.c.payload as
      | { issue?: number; action?: string }
      | undefined;
    if (!m.vars || !MOVING.has(m.vars.c.kind) || payload?.issue === undefined) {
      continue;
    }
    if (m.id !== null) localIds.add(m.id);
    offer(`${m.vars.repo}#${payload.issue}`, {
      token: `local:${m.at}`,
      id: m.id,
      repo: m.vars.repo,
      kind: m.vars.c.kind,
      action: payload.action ?? null,
      at: m.at,
      sending: m.status === "pending",
      failed: m.status === "error",
    });
  }
  const records = new Map<string, CommandRecord>();
  for (const [repo, list] of Object.entries(snapshot.commands ?? {})) {
    for (const r of list) {
      records.set(r.id, r);
      if (localIds.has(r.id) || !MOVING.has(r.kind) || r.issue == null) {
        continue;
      }
      offer(`${repo}#${r.issue}`, {
        token: r.id,
        id: r.id,
        repo,
        kind: r.kind,
        action: r.action ?? null,
        at: Date.parse(r.submitted_at),
        sending: false,
        failed: false,
      });
    }
  }

  // Re-render when a row's poll of its command changes: it is read from the cache below.
  const qc = useQueryClient();
  const [, setPolled] = useState(0);
  useEffect(
    () =>
      qc.getQueryCache().subscribe((event) => {
        if (
          event.type === "updated" &&
          event.query.queryKey[0] === COMMAND_KEY
        ) {
          setPolled((n) => n + 1);
        }
      }),
    [qc],
  );

  const sentFor = useRef<Map<string, Signature>>(new Map());
  const flights = new Map<string, Flight>();
  const changed = new Set<string>();
  const time = Date.now();
  for (const [key, sent] of latest) {
    const entry = entries.get(key);
    if (!entry) continue;
    const now = signature(entry);
    const was = sentFor.current.get(sent.token) ?? now;
    sentFor.current.set(sent.token, was);
    if (isDifferent(was, now)) changed.add(key);
    const polled =
      sent.id === null
        ? undefined
        : qc.getQueryData<CommandRecord | null>(qk.command(sent.repo, sent.id));
    const listedRecord = sent.id === null ? undefined : records.get(sent.id);
    const record =
      polled && isTerminal(polled)
        ? polled
        : (listedRecord ?? polled ?? undefined);
    const state = stateOf(sent, record, was, now, time);
    if (state === null) continue;
    const what =
      sent.kind === "merge"
        ? (MERGE_WHAT[sent.action ?? ""] ?? "decision")
        : sent.kind.includes("resume")
          ? "resume"
          : "reply";
    flights.set(key, { what, state });
  }

  // The time limits above must be re-judged even when the snapshot does not change.
  const [, setTick] = useState(0);
  const busy = flights.size > 0;
  useEffect(() => {
    if (!busy) return;
    const timer = setInterval(() => setTick((n) => n + 1), 5000);
    return () => clearInterval(timer);
  }, [busy]);

  return Object.assign(flights, {
    /** True when the entry differs from the one the latest command was sent for. */
    changed: (key: string) => changed.has(key),
  });
}
