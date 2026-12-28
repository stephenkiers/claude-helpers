// The Board's column rules: which cards exist, which column each is in, and their order.
import type { BoardItem } from "../../components/TicketCard";
import { stepsOfFlow, waitsOnHuman as waitsOnHumanRule } from "../../needsRule";
import { toPriority } from "../../priority";
import type { SearchFields } from "../../search";
import { ticketIndex, ticketKey } from "../../ticketRef";
import { needsYouKind } from "../../ticketStatus";
import {
  isNotFit,
  isReadable,
  type ReadableFlowRow,
  type Snapshot,
  type TicketRow,
  type UnreadableFlowRow,
} from "../../types";

export const COLUMNS = [
  "needs_action",
  "queued",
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
export const COLUMN_LABEL: Record<string, string> = {
  needs_action: "Needs action",
};
/** Whether the ticket waits on the human ("Needs me only"): the one rule in needsRule.ts. */
export const waitsOnHuman = (i: BoardItem) =>
  waitsOnHumanRule({
    needsYou: i.needsYou,
    steps: i.steps,
    held: (i.held?.length ?? 0) > 0,
  });

/** The pinned column: every ticket waiting on the human (question, merge gate, steps or stop). */
export const columnOf = (i: BoardItem) =>
  waitsOnHuman(i) ? "needs_action" : i.stage === "merge_repair" ? "merge" : i.stage;

/** The epic issue an epic label names ("#100 Walls"), or null when it names none. */
export function epicNumber(label: string): number | null {
  const m = /^#(\d+)\b/.exec(label);
  return m ? Number(m[1]) : null;
}

/**
 * For each issue whose row says needs_you, the one flow card that owns the waiting item, as a card key
 * (`repo/flow`). The server's needs_you is per issue, so only this card takes the kind.
 */
export function needsOwners(
  snap: Snapshot,
  index: ReadonlyMap<string, TicketRow>,
): Map<string, string> {
  const groups = new Map<
    string,
    { repo: string; issue: number; flows: ReadableFlowRow[] }
  >();
  for (const [repo, rows] of Object.entries(snap.flows)) {
    for (const r of rows) {
      if (!isReadable(r)) continue;
      if (r.split_into && r.split_into.length > 0) continue;
      if (r.status === "done") continue;
      const rrepo = r.repo || repo;
      const k = ticketKey(rrepo, r.issue);
      const g = groups.get(k) ?? { repo: rrepo, issue: r.issue, flows: [] };
      g.flows.push(r);
      groups.set(k, g);
    }
  }
  const newest = (a: ReadableFlowRow, b: ReadableFlowRow) => {
    const ca = typeof a.created === "string" ? a.created : "";
    const cb = typeof b.created === "string" ? b.created : "";
    if (ca !== cb) return ca < cb ? 1 : -1;
    return a.name < b.name ? 1 : a.name > b.name ? -1 : 0;
  };
  const owners = new Map<string, string>();
  for (const [k, g] of groups) {
    const row = index.get(k);
    if (row?.needs_you !== true) continue;
    const sorted = [...g.flows].sort(newest);
    const named = (snap.needs?.entries ?? []).find(
      (e) =>
        e.repo === g.repo &&
        e.issue === g.issue &&
        g.flows.some((f) => f.name === e.flow),
    );
    const owner =
      sorted.find((f) => f.name === named?.flow) ??
      sorted.find(
        (f) => needsYouKind(undefined, f) === (row.needs_you_kind ?? null),
      ) ??
      sorted[0];
    if (!owner) continue;
    owners.set(k, `${g.repo}/${owner.name}`);
  }
  return owners;
}

export function buildItems(snap: Snapshot): BoardItem[] {
  const items: BoardItem[] = [];
  const running = new Set<string>();
  // Links come from the ticket rows; a flow card borrows its ticket's.
  const index = ticketIndex(snap);
  const owners = needsOwners(snap, index);
  const links = (repo: string, issue: number) => {
    const rows = snap.tickets?.[repo] ?? [];
    const own = index.get(ticketKey(repo, issue));
    return {
      requires: own?.requires ?? [],
      requiredBy:
        own?.required_by ??
        rows
          .filter(
            (t) =>
              t.state !== "removed" &&
              t.requires?.some((r) => r.issue === issue),
          )
          .map((t) => t.issue),
    };
  };
  // The live ticket row for an issue (the index skips removed rows).
  const liveRow = (repo: string, issue: number) =>
    index.get(ticketKey(repo, issue));
  for (const [repo, rows] of Object.entries(snap.flows)) {
    for (const r of rows) {
      if (!isReadable(r)) continue;
      const rrepo = r.repo || repo;
      running.add(`${rrepo}-${r.issue}`);
      // A split flow is finished: its sub-tickets carry the work, so it is no card on the board.
      if (r.split_into && r.split_into.length > 0) continue;
      const stopCls = (r as { stop_cls?: string }).stop_cls;
      items.push({
        // One issue can have several flow dirs (a redo, a relaunch): key on the flow name.
        key: `${rrepo}/${r.name}`,
        repo: rrepo,
        issue: r.issue,
        title: r.title,
        epic: r.epic ?? null,
        priority: toPriority(r.priority),
        priorityReason: liveRow(rrepo, r.issue)?.priority_reason,
        created: typeof r.created === "string" ? r.created : "",
        status: r.status,
        stage: r.stage,
        flow: r.name,
        stale: r.stale === true,
        baseSecs: r.in_state_secs ?? 0,
        held: r.held_by ?? [],
        shutdownSkip: r.shutdown_skip,
        stopCls,
        suitability: r.suitability ?? null,
        steps: stepsOfFlow(snap, rrepo, r.issue, r.name),
        // Only the owner card of an issue the row flags takes the row's kind; its sibling flows do not.
        needsYou:
          owners.has(ticketKey(rrepo, r.issue)) &&
          owners.get(ticketKey(rrepo, r.issue)) !== `${rrepo}/${r.name}`
            ? null
            : needsYouKind(liveRow(rrepo, r.issue), {
                status: r.status,
                held_by: r.held_by,
                shutdown_skip: r.shutdown_skip,
                stop_cls: stopCls,
              }),
        ...links(rrepo, r.issue),
      });
    }
  }
  for (const [repo, rows] of Object.entries(snap.tickets ?? {})) {
    for (const t of rows) {
      const ready = t.kind === "epic" && t.state === "ready_to_close";
      const notRunning = !running.has(`${repo}-${t.issue}`);
      const queued = t.state === "queued" && notRunning;
      // A ticket the server says needs a human, with no flow in `running` (a launch failure), also gets a card.
      const needsCard = t.needs_you === true && notRunning;
      if (!ready && !queued && !needsCard) continue;
      items.push({
        key: `${repo}-queued-${t.issue}`,
        repo,
        issue: t.issue,
        title: t.title,
        epic: t.epic,
        priority: toPriority(t.priority),
        priorityReason: t.priority_reason,
        created: t.added,
        status: ready
          ? "ready_to_close"
          : queued
            ? null
            : (t.registry_state ?? null),
        isEpic: t.kind === "epic",
        stage: "queued",
        flow: null,
        stale: false,
        baseSecs: null,
        requires: t.requires ?? [],
        requiredBy: t.required_by ?? [],
        held: t.held_by ?? [],
        shutdownSkip: t.shutdown_skip,
        needsYou: needsYouKind(t),
      });
    }
  }
  return items;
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

export function sortItems(items: BoardItem[], order: string): BoardItem[] {
  return [...items].sort((a, b) => {
    // Higher priority first.
    if (order === "priority" && a.priority !== b.priority) {
      return b.priority - a.priority;
    }
    return a.created < b.created ? -1 : a.created > b.created ? 1 : 0;
  });
}

export function boardFields(i: BoardItem): SearchFields {
  return {
    issue: i.issue,
    title: i.title,
    stage: i.stage,
    repo: i.repo,
    status: i.status,
    epic: i.epic,
    requires: i.requires?.map((r) => r.issue),
    required_by: i.requiredBy,
    not_fit: isNotFit(i),
  };
}
