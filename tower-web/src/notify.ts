import { ticketTitleText } from "./components/TicketTitle";
import { hasOpenSteps, needKey, stepsOfFlow } from "./needsRule";
import { PRIORITY_DEFAULT } from "./priority";
import { ticketIndex, ticketKey } from "./ticketRef";
import { needsYouKind } from "./ticketStatus";
import {
  isReadable,
  type NeedsKind,
  type Priority,
  type Snapshot,
  type TicketRow,
} from "./types";

/** One thing waiting on the human, from a ticket row's needs_you, needs.top, or a flow row. */
export interface NeedItem {
  repo: string;
  issue: number;
  kind: NeedsKind | "information";
  priority: Priority;
  title: string;
}

// Same preference as scripts/tower/needs.py when one issue has several needs; information last.
const KIND_RANK: Record<NeedItem["kind"], number> = {
  merge_gate: 0,
  question: 1,
  human_steps: 1,
  stop: 2,
  information: 3,
};

function keyOf(e: { repo: string; issue: number; kind: string }): string {
  return `${e.repo}#${e.issue}:${e.kind}`;
}

function isLive(t: TicketRow): boolean {
  return (t.registry_state ?? t.state) !== "removed";
}

/**
 * The full needs set, hidden repos included. A live ticket row with a boolean needs_you decides for its issue
 * alone. Other issues take needs.top plus every flow waiting on the human. One item per repo#issue, preferring
 * merge_gate > question > stop > information. Hidden repos are kept here only so that showing a repo again does
 * not announce what was already waiting; they are never notified or counted (isNotifiable).
 */
export function allNeeds(snapshot: Snapshot): NeedItem[] {
  const byIssue = new Map<string, NeedItem>();
  const put = (item: NeedItem) => {
    const id = `${item.repo}#${item.issue}`;
    const have = byIssue.get(id);
    if (!have || KIND_RANK[item.kind] < KIND_RANK[have.kind]) {
      byIssue.set(id, item);
    }
  };

  const decided = new Set<string>();
  for (const [repo, rows] of Object.entries(snapshot.tickets ?? {})) {
    for (const t of rows) {
      if (!isLive(t) || typeof t.needs_you !== "boolean") continue;
      decided.add(ticketKey(repo, t.issue));
      const kind = needsYouKind(t);
      if (kind === null) continue;
      put({
        repo,
        issue: t.issue,
        kind: needKey(kind),
        priority: t.priority,
        title: t.title,
      });
    }
  }

  for (const e of snapshot.needs.top) {
    if (decided.has(`${e.repo}#${e.issue}`)) continue;
    put({
      repo: e.repo,
      issue: e.issue,
      kind: e.kind,
      priority: e.priority,
      title: e.title,
    });
  }
  // A ticket whose waiting is its human steps keeps the kind human_steps, so saving a step is no new need.
  const stepIssues = new Set(
    (snapshot.needs.entries ?? snapshot.needs.top)
      .filter((e) => e.kind === "human_steps")
      .map((e) => `${e.repo}#${e.issue}`),
  );
  const index = ticketIndex(snapshot);
  for (const [repo, rows] of Object.entries(snapshot.flows)) {
    for (const r of rows) {
      if (!isReadable(r)) continue;
      const ticket = index.get(ticketKey(repo, r.issue));
      // Open human steps wait on the person even when the row says nothing is needed, as the board pins them
      // (needsRule.ts); a hold covering the flow means it waits on the hold.
      if (
        hasOpenSteps({
          steps: stepsOfFlow(snapshot, repo, r.issue, r.name),
          held: (r.held_by?.length ?? 0) > 0,
        })
      ) {
        put({
          repo,
          issue: r.issue,
          kind: "human_steps",
          priority: ticket?.priority ?? r.priority ?? PRIORITY_DEFAULT,
          title: r.title,
        });
      }
      if (decided.has(ticketKey(repo, r.issue))) continue;
      const kind = needsYouKind(undefined, r);
      if (!kind) continue;
      const stepsWait =
        r.status === "waiting_human" &&
        (ticket?.needs_you_kind === "your_steps" ||
          stepIssues.has(`${repo}#${r.issue}`));
      put({
        repo,
        issue: r.issue,
        kind: stepsWait ? "human_steps" : needKey(kind),
        priority: ticket?.priority ?? r.priority ?? PRIORITY_DEFAULT,
        title: r.title,
      });
    }
  }
  return [...byIssue.values()];
}

/** One key per need, hidden repos included (so showing a repo again announces nothing old): `${repo}#${issue}:${kind}`. */
export function needsKeys(snapshot: Snapshot): Set<string> {
  return new Set(allNeeds(snapshot).map(keyOf));
}

/** A need from a hidden repo is never notified or counted, whatever its priority or kind (#1130). */
export function isNotifiable(
  snapshot: Snapshot,
  entry: { repo: string; priority: Priority },
): boolean {
  return snapshot.view.repos[entry.repo]?.shown !== false;
}

/**
 * Keys of notifiable needs that were not in `prev` (null on first load: nothing is new). Hidden repos are never
 * notified. `prev` holds hidden needs too, so showing a hidden repo again does not announce what was already waiting.
 */
export function newNeedsKeys(
  prev: Set<string> | null,
  snapshot: Snapshot,
): string[] {
  if (prev === null) return [];
  const out: string[] = [];
  for (const e of allNeeds(snapshot)) {
    const k = keyOf(e);
    if (isNotifiable(snapshot, e) && !prev.has(k) && !out.includes(k)) {
      out.push(k);
    }
  }
  return out;
}

/** Notifiable needs (hidden repos are never counted), never fewer than the server's top plus its counts beyond the top. */
export function needsCount(snapshot: Snapshot): number {
  const full = allNeeds(snapshot).filter((e) =>
    isNotifiable(snapshot, e),
  ).length;
  const top = snapshot.needs.top.filter((e) =>
    isNotifiable(snapshot, e),
  ).length;
  let rest = 0;
  for (const kinds of Object.values(snapshot.needs.rest)) {
    for (const n of Object.values(kinds)) rest += n;
  }
  return Math.max(full, top + rest);
}

/** The browser's notification permission, or "unsupported" without the Notification API. */
export function notificationPermission():
  | NotificationPermission
  | "unsupported" {
  return typeof Notification === "undefined"
    ? "unsupported"
    : Notification.permission;
}

/** Ask for notification permission. Call it from a user gesture (a button), never from a timer. */
export async function requestNotificationPermission(): Promise<
  NotificationPermission | "unsupported"
> {
  if (typeof Notification === "undefined") return "unsupported";
  try {
    return await Notification.requestPermission();
  } catch {
    return Notification.permission;
  }
}

/** `onOpen` is called with the ticket when its notification is clicked. */
export function createNotifier(
  onOpen?: (repo: string, issue: number) => void,
): { update(snapshot: Snapshot): void } {
  let prev: Set<string> | null = null;
  return {
    update(snapshot: Snapshot): void {
      const count = needsCount(snapshot);
      document.title = count === 0 ? "Tower" : `(${count}) Tower`;
      if (notificationPermission() === "granted") {
        const items = allNeeds(snapshot);
        for (const k of newNeedsKeys(prev, snapshot)) {
          const e = items.find((x) => keyOf(x) === k);
          const text = e ? ticketTitleText(e) : { title: k, label: " #" };
          const note = new Notification(`Tower: ${text.title}`, {
            tag: k,
            body: `${text.label} needs you`,
          });
          if (e && onOpen) {
            note.onclick = () => {
              window.focus();
              onOpen(e.repo, e.issue);
              note.close();
            };
          }
        }
      }
      prev = needsKeys(snapshot);
    },
  };
}
