// The Board's column rules: one card per ticket, which column each is in, and their order.
import type { BoardItem, SetAside } from "../../components/TicketCard";
import { stepsOfFlow, stepsOnCard } from "../../needsRule";
import { boardNeedsYou } from "../../needsYouView";
import { effectivePriority, toPriority } from "../../priority";
import type { SearchFields } from "../../search";
import { ticketIndex, ticketKey } from "../../ticketRef";
import {
  isLaunchFailed,
  type Marker,
  markerOf,
  needsYouKind,
  ticketStateOf,
} from "../../ticketStatus";
import {
  isNotFit,
  isReadable,
  type NeedsEntry,
  type ReadableFlowRow,
  type Snapshot,
  type TicketRow,
  type UnreadableFlowRow,
} from "../../types";

export const COLUMNS = [
  "not_started",
  "error",
  "worktree",
  "plan",
  "spec_tests",
  "implement",
  "review",
  "fix",
  "ship",
  "merge_gate",
  "merge",
  "done",
] as const;
export type ColumnKey = (typeof COLUMNS)[number];

const COLUMN_LABEL: Partial<Record<ColumnKey, string>> = {
  not_started: "Not started",
  error: "Error",
};

export function columnLabel(col: ColumnKey): string {
  return COLUMN_LABEL[col] ?? col.replace("_", " ");
}

/** A column's testid. Not started keeps the name it had as the queued column. */
export function columnTestId(col: ColumnKey): string {
  return col === "not_started" ? "column-queued" : `column-${col}`;
}

/** The columns a flow's own stage can put it in; not_started and error are never a stage. */
function stageColumn(stage: string): ColumnKey {
  // The repair before a merge is part of the merge, and has no column of its own.
  const shown = stage === "merge_repair" ? "merge" : stage;
  const col = COLUMNS.find((c) => c === shown);
  return col === undefined || col === "not_started" || col === "error"
    ? "worktree"
    : col;
}

function isReadyEpic(row: TicketRow | undefined): boolean {
  return row?.kind === "epic" && ticketStateOf(row) === "ready_to_close";
}

/** What decides a card's column. */
export interface ColumnFacts {
  row?: TicketRow;
  /** The card's flow (see currentFlow). */
  flow?: ReadableFlowRow;
  /** The ticket is finished. */
  done: boolean;
  /** Some readable flow of the ticket is unfinished, whether or not it is the card's. */
  hasLiveFlow: boolean;
}

/**
 * The column a ticket's card is in; the first match wins. Only a failed launch and a ticket flow3 should not
 * run go to Error. Any other stop stays in the column of the stage it stopped in and carries the Problem
 * marker, so the reader sees how far the run got. An unknown stage falls back to worktree: no card is dropped.
 */
export function columnOf({
  row,
  flow,
  done,
  hasLiveFlow,
}: ColumnFacts): ColumnKey {
  if (isReadyEpic(row)) return "merge_gate";
  const liveFlow = flow !== undefined && flow.status !== "done";
  if (flow ? liveFlow && isNotFit(flow) : !done && isNotFit(row)) {
    return "error";
  }
  if (row && isLaunchFailed(row) && !done && !hasLiveFlow) return "error";
  if (flow && liveFlow) return stageColumn(flow.stage);
  if (done || flow) return "done";
  if (row && ticketStateOf(row) === "not_started") return "not_started";
  return "worktree";
}

/** The epic issue an epic label names ("#100 Walls"), or null when it names none. */
export function epicNumber(label: string): number | null {
  const m = /^#(\d+)\b/.exec(label);
  return m ? Number(m[1]) : null;
}

const createdOf = (f: ReadableFlowRow) =>
  typeof f.created === "string" ? f.created : "";

function newestFirst(a: ReadableFlowRow, b: ReadableFlowRow): number {
  const ca = createdOf(a);
  const cb = createdOf(b);
  if (ca !== cb) return ca < cb ? 1 : -1;
  return a.name < b.name ? 1 : a.name > b.name ? -1 : 0;
}

/** Whether the ticket is finished: the server's word, else (no row, or an old server) a finished flow. */
function isDone(row: TicketRow | undefined, flows: ReadableFlowRow[]): boolean {
  if (row && ticketStateOf(row) === "done") return true;
  if (row?.ticket_state !== undefined) return false;
  const queued = (row?.registry_state ?? row?.state) === "queued";
  return !queued && flows.some((f) => f.status === "done");
}

/**
 * The flow a card shows, from the ticket's flows newest first: the newest unfinished one, unless the ticket is
 * finished and a finished flow is newer; else the newest finished one. A ticket that has not started has no
 * current flow, so an old finished run gives it no stage or time.
 */
function currentFlow(
  row: TicketRow | undefined,
  flows: ReadableFlowRow[],
  done: boolean,
): ReadableFlowRow | undefined {
  const live = flows.find((f) => f.status !== "done");
  if (live && (!done || flows[0] === live)) return live;
  if (!done && row && ticketStateOf(row) === "not_started") return undefined;
  return flows.find((f) => f.status === "done");
}

interface Ticket {
  repo: string;
  issue: number;
  row?: TicketRow;
  /** Readable flows, newest first, without split parents. */
  flows: ReadableFlowRow[];
  /** A run of this ticket was split: its sub-tickets carry the work. */
  split: boolean;
}

/** Every ticket of the shown repos: the live rows, plus the flows whose ticket has no live row. */
function ticketsOf(
  snap: Snapshot,
  index: ReadonlyMap<string, TicketRow>,
): Ticket[] {
  const found = new Map<string, Ticket>();
  const at = (repo: string, issue: number) => {
    const key = ticketKey(repo, issue);
    let t = found.get(key);
    if (!t) {
      t = { repo, issue, row: index.get(key), flows: [], split: false };
      found.set(key, t);
    }
    return t;
  };
  for (const [repo, rows] of Object.entries(snap.flows)) {
    for (const r of rows) {
      if (!isReadable(r)) continue;
      const t = at(r.repo || repo, r.issue);
      if (r.split_into && r.split_into.length > 0) t.split = true;
      else t.flows.push(r);
    }
  }
  for (const [repo, rows] of Object.entries(snap.tickets ?? {})) {
    for (const r of rows) {
      if (index.has(ticketKey(repo, r.issue))) at(repo, r.issue);
    }
  }
  for (const t of found.values()) t.flows.sort(newestFirst);
  return [...found.values()].filter(
    (t) => snap.view?.repos?.[t.repo]?.shown !== false,
  );
}

/** Whether a ticket gets a card. An epic runs no flow, so it shows only when it can be closed. */
function hasCard(t: Ticket): boolean {
  if (t.row?.kind === "epic") return isReadyEpic(t.row);
  return t.flows.length > 0 || !t.split;
}

const entryKey = (e: NeedsEntry) => ticketKey(e.repo, e.issue);

/** The tickets whose stop needs nobody, by ticket key, with the flow that stopped. */
function setAsideOf(
  snap: Snapshot,
): Map<string, { flow: string | null; note: SetAside }> {
  const out = new Map<string, { flow: string | null; note: SetAside }>();
  for (const e of snap.needs?.finished ?? []) {
    out.set(entryKey(e), { flow: e.flow, note: { kind: "finished" } });
  }
  for (const e of snap.needs?.waiting ?? []) {
    out.set(entryKey(e), {
      flow: e.flow,
      note: { kind: "waiting", on: e.waiting_on ?? null },
    });
  }
  for (const e of snap.needs?.entries ?? []) out.delete(entryKey(e));
  return out;
}

/** The Board's cards: one per ticket (`repo#issue`) of the shown repos. */
export function boardCards(snap: Snapshot): BoardItem[] {
  const index = ticketIndex(snap);
  const aside = setAsideOf(snap);
  // With the server's entries the Needs you page's list decides. A snapshot without them has only the cards.
  const listed =
    snap.needs?.entries === undefined
      ? null
      : new Set(boardNeedsYou(snap).map((t) => ticketKey(t.repo, t.issue)));
  return ticketsOf(snap, index)
    .filter(hasCard)
    .map((t) => {
      const { repo, issue, row } = t;
      const key = ticketKey(repo, issue);
      const ready = isReadyEpic(row);
      const done = !ready && isDone(row, t.flows);
      const flow = ready ? undefined : currentFlow(row, t.flows, done);
      const column = columnOf({
        row,
        flow,
        done,
        hasLiveFlow: t.flows.some((f) => f.status !== "done"),
      });
      // A note about an older run says nothing about the newer one the card shows.
      const stop = aside.get(key);
      const setAside =
        stop && (done || !flow || flow.name === stop.flow)
          ? stop.note
          : undefined;
      const held = (flow ? flow.held_by : row?.held_by) ?? [];
      const steps = stepsOnCard({
        needsYou: needsYouKind(row, flow),
        steps: flow ? stepsOfFlow(snap, repo, issue, flow.name) : null,
        held: held.length > 0,
      });
      const marker = cardMarker(row, flow, {
        finished: column === "done",
        setAside: setAside !== undefined,
        openSteps: steps !== null,
      });
      const own = toPriority(flow?.priority ?? row?.priority);
      return {
        key,
        repo,
        issue,
        title: flow?.title ?? row?.title ?? "",
        epic: flow?.epic ?? row?.epic ?? null,
        ownPriority: own,
        priority: effectivePriority(row, own),
        priorityReason: row?.priority_reason,
        created: (flow && createdOf(flow)) || row?.added || "",
        column,
        status: flow?.status ?? statusWithoutFlow(row),
        flow: flow?.name ?? null,
        stale: flow?.stale === true,
        baseSecs: flow ? (flow.in_state_secs ?? 0) : null,
        isEpic: row?.kind === "epic",
        requires: row?.requires ?? [],
        requiredBy: row?.required_by ?? requiredByRows(snap, repo, issue),
        held,
        shutdownSkip: flow ? flow.shutdown_skip : row?.shutdown_skip,
        suitability:
          column === "done"
            ? null
            : ((flow ? flow.suitability : row?.suitability) ?? null),
        steps,
        marker,
        launchFailed:
          column === "error" && row !== undefined && isLaunchFailed(row),
        needsYou: listed ? listed.has(key) : marker.tag === "needs",
        blocked: row?.blocked === true,
        blocking: row?.blocking === true,
        blocks: row?.blocks ?? [],
        setAside,
      };
    });
}

/** The card's one marker. Open human steps wait on the person even when the server gives no kind. */
function cardMarker(
  row: TicketRow | undefined,
  flow: ReadableFlowRow | undefined,
  on: { finished: boolean; setAside: boolean; openSteps: boolean },
): Marker {
  // A finished ticket needs nobody, unless the server says it does (a stop its last run left behind).
  const asks = on.finished && row?.needs_you === true;
  const marker = markerOf(
    row,
    asks ? undefined : flow,
    on.setAside || (on.finished && !asks),
  );
  return marker.tag === "none" && on.openSteps && !on.setAside && !on.finished
    ? { tag: "needs", kind: "your_steps" }
    : marker;
}

/** A ticket with no current flow: its registry word, or null when it simply has not started. */
function statusWithoutFlow(row: TicketRow | undefined): string | null {
  const state = row?.registry_state ?? row?.state ?? null;
  return state === "queued" ? null : state;
}

/** The issues whose rows require this one, for a ticket with no row of its own. */
function requiredByRows(snap: Snapshot, repo: string, issue: number): number[] {
  return (snap.tickets?.[repo] ?? [])
    .filter(
      (t) =>
        t.state !== "removed" && t.requires?.some((r) => r.issue === issue),
    )
    .map((t) => t.issue);
}

/** Shown repos whose ticket rows all lack `needs_you`: the server could not work out who needs the human. */
export function reposWithoutReadModel(snap: Snapshot): string[] {
  return Object.entries(snap.tickets ?? {})
    .filter(([repo, rows]) => {
      const live = rows.filter(
        (t) => (t.registry_state ?? t.state) !== "removed",
      );
      return (
        snap.view?.repos?.[repo]?.shown !== false &&
        live.length > 0 &&
        !live.some((t) => typeof t.needs_you === "boolean")
      );
    })
    .map(([repo]) => repo);
}

export function unreadableRows(snap: Snapshot): UnreadableFlowRow[] {
  const out: UnreadableFlowRow[] = [];
  for (const [repo, rows] of Object.entries(snap.flows)) {
    for (const r of rows) {
      if (!isReadable(r)) out.push({ ...r, repo: r.repo || repo });
    }
  }
  return out;
}

/** Highest effective priority first, as the launcher picks them; ties oldest first. */
export function sortItems(items: BoardItem[]): BoardItem[] {
  return [...items].sort((a, b) => {
    if (a.priority !== b.priority) return b.priority - a.priority;
    return a.created < b.created ? -1 : a.created > b.created ? 1 : 0;
  });
}

export function boardFields(i: BoardItem): SearchFields {
  return {
    issue: i.issue,
    title: i.title,
    // `stage:queued` is the older name of Not started, and still works.
    stage: i.column === "not_started" ? "queued not_started" : i.column,
    repo: i.repo,
    status: i.status,
    epic: i.epic,
    requires: i.requires?.map((r) => r.issue),
    required_by: i.requiredBy,
    not_fit: isNotFit(i),
  };
}
