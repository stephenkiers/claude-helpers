import type { Priority, Snapshot } from "./types";

/** A need from a hidden repo is never notified or counted, whatever its priority or kind (#1130). */
export function isNotifiable(
  snapshot: Snapshot,
  entry: { repo: string; priority: Priority },
): boolean {
  return snapshot.view.repos[entry.repo]?.shown !== false;
}

/**
 * The number shown in the tab title: notifiable entries (hidden repos are never counted). When the server
 * sends the full entries list, that is the count; otherwise the notifiable top plus every rest count.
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
  for (const kinds of Object.values(snapshot.needs.rest)) {
    for (const n of Object.values(kinds)) rest += n;
  }
  return top + rest;
}

/** Sets the tab title: "Tower" when nothing needs you, else "(N) Tower". */
export function updateTitle(snapshot: Snapshot): void {
  const count = needsCount(snapshot);
  document.title = count === 0 ? "Tower" : `(${count}) Tower`;
}
