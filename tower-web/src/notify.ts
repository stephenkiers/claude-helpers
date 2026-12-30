import { ticketTitleText } from "./components/TicketTitle";
import { hasOpenSteps, needKey, stepsOfFlow } from "./needsRule";
import { PRIORITY_DEFAULT } from "./priority";
import { ticketIndex, ticketKey } from "./ticketRef";
import { needsYouKind } from "./ticketStatus";
import {
  isReadable,
  type NeedsKind,
  needsEntries,
  type Priority,
  type Snapshot,
} from "./types";

/** A need from a hidden repo is never notified or counted, whatever its priority or kind (#1130). */
export function isNotifiable(
  snapshot: Snapshot,
  entry: { repo: string; priority: Priority },
): boolean {
  return snapshot.view.repos[entry.repo]?.shown !== false;
}

/**
 * The number shown in the tab title: notifiable entries (hidden repos are never counted). When the server
 * sends the full entries list, that is the count; otherwise the notifiable top plus the rest counts of shown repos.
 */
export function needsCount(snapshot: Snapshot): number {
  if (snapshot.needs.entries !== undefined) {
    return snapshot.needs.entries.filter((e) => isNotifiable(snapshot, e))
      .length;
  }
  const top = snapshot.needs.top.filter((e) =>
    isNotifiable(snapshot, e),
  ).length;
  let rest = 0;
  for (const [repo, kinds] of Object.entries(snapshot.needs.rest)) {
    if (snapshot.view.repos[repo]?.shown === false) continue;
    for (const n of Object.values(kinds)) rest += n;
  }
  return top + rest;
}

/**
 * Sets the tab title: "Tower", with "(N)" before it when something needs you. Before "Tower" stands the saved
 * filter's name when one is given, else the repo when only one is shown.
 */
export function updateTitle(snapshot: Snapshot, filterName?: string): void {
  const count = needsCount(snapshot);
  const shown = snapshot.repos.filter(
    (repo) => snapshot.view.repos[repo]?.shown !== false,
  );
  const what = filterName ?? (shown.length === 1 ? shown[0] : undefined);
  const name = what === undefined ? "Tower" : `${what} · Tower`;
  document.title = count === 0 ? name : `(${count}) ${name}`;
}

/** One thing a browser notification is about, from a ticket row's needs_you, a needs entry, or a flow row. */
interface NeedItem {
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

function keyOf(e: NeedItem): string {
  return `${e.repo}#${e.issue}:${e.kind}`;
}

/**
 * The full needs set, hidden repos included. A live ticket row with a boolean needs_you decides for its issue
 * alone. Other issues take the server's needs entries; flow rows waiting on the human count only when the
 * server sends no entry list. One item per repo#issue.
 */
function allNeeds(snapshot: Snapshot): NeedItem[] {
  const byIssue = new Map<string, NeedItem>();
  const put = (item: NeedItem) => {
    const id = ticketKey(item.repo, item.issue);
    const have = byIssue.get(id);
    if (!have || KIND_RANK[item.kind] < KIND_RANK[have.kind]) {
      byIssue.set(id, item);
    }
  };

  const decided = new Set<string>();
  for (const [repo, rows] of Object.entries(snapshot.tickets ?? {})) {
    for (const t of rows) {
      const live = (t.registry_state ?? t.state) !== "removed";
      if (!live || typeof t.needs_you !== "boolean") continue;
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

  for (const e of needsEntries(snapshot)) {
    if (decided.has(ticketKey(e.repo, e.issue))) continue;
    put({
      repo: e.repo,
      issue: e.issue,
      kind: needKey(e.kind),
      priority: e.priority,
      title: e.title,
    });
  }
  // A ticket whose waiting is its human steps keeps the kind human_steps, so saving a step is no new need.
  const stepIssues = new Set(
    needsEntries(snapshot)
      .filter((e) => e.kind === "your_steps")
      .map((e) => ticketKey(e.repo, e.issue)),
  );
  const index = ticketIndex(snapshot);
  for (const [repo, rows] of Object.entries(snapshot.flows)) {
    for (const r of rows) {
      if (!isReadable(r)) continue;
      const id = ticketKey(repo, r.issue);
      const ticket = index.get(id);
      const item = {
        repo,
        issue: r.issue,
        priority: ticket?.priority ?? r.priority ?? PRIORITY_DEFAULT,
        title: r.title,
      };
      // Open human steps wait on the person even when the row says nothing is needed, as the board shows them
      // (needsRule.ts); a hold covering the flow means it waits on the hold.
      if (
        hasOpenSteps({
          steps: stepsOfFlow(snapshot, repo, r.issue, r.name),
          held: (r.held_by?.length ?? 0) > 0,
        })
      ) {
        put({ ...item, kind: "human_steps" });
      }
      if (snapshot.needs.entries !== undefined || decided.has(id)) continue;
      const kind = needsYouKind(undefined, r);
      if (!kind) continue;
      const stepsWait =
        r.status === "waiting_human" &&
        (ticket?.needs_you_kind === "your_steps" || stepIssues.has(id));
      put({ ...item, kind: stepsWait ? "human_steps" : needKey(kind) });
    }
  }
  return [...byIssue.values()];
}

/**
 * Needs of shown repos that were not in `prev` (null on first load: nothing is new). `prev` holds hidden needs
 * too, so showing a hidden repo again does not announce what was already waiting.
 */
function newNeeds(prev: Set<string> | null, needs: NeedItem[], snap: Snapshot) {
  if (prev === null) return [];
  return needs.filter((e) => isNotifiable(snap, e) && !prev.has(keyOf(e)));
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
      updateTitle(snapshot);
      const needs = allNeeds(snapshot);
      if (notificationPermission() === "granted") {
        for (const e of newNeeds(prev, needs, snapshot)) {
          const text = ticketTitleText(e);
          const note = new Notification(`Tower: ${text.title}`, {
            tag: keyOf(e),
            body: `${text.label} needs you`,
          });
          if (onOpen) {
            note.onclick = () => {
              window.focus();
              onOpen(e.repo, e.issue);
              note.close();
            };
          }
        }
      }
      prev = new Set(needs.map(keyOf));
    },
  };
}
