import type { NeedsEntry, Snapshot } from "./types";

function keyOf(e: NeedsEntry): string {
  return `${e.repo}#${e.issue}:${e.kind}`;
}

export function needsKeys(snapshot: Snapshot): Set<string> {
  return new Set(snapshot.needs.top.map(keyOf));
}

export function isNotifiable(snapshot: Snapshot, entry: NeedsEntry): boolean {
  return (
    snapshot.view.repos[entry.repo]?.shown !== false ||
    entry.priority === "urgent"
  );
}

export function newNeedsKeys(
  prev: Set<string> | null,
  snapshot: Snapshot,
): string[] {
  if (prev === null) return [];
  const out: string[] = [];
  for (const e of snapshot.needs.top) {
    const k = keyOf(e);
    if (isNotifiable(snapshot, e) && !prev.has(k) && !out.includes(k)) {
      out.push(k);
    }
  }
  return out;
}

export function needsCount(snapshot: Snapshot): number {
  return snapshot.needs.top.filter((e) => isNotifiable(snapshot, e)).length;
}

export function createNotifier(): { update(snapshot: Snapshot): void } {
  let prev: Set<string> | null = null;
  let asked = false;
  return {
    update(snapshot: Snapshot): void {
      const count = needsCount(snapshot);
      document.title = count === 0 ? "Tower" : `(${count}) Tower`;
      const supported = typeof Notification !== "undefined";
      if (supported && Notification.permission === "default" && !asked) {
        asked = true;
        void Promise.resolve(Notification.requestPermission()).catch(
          () => undefined,
        );
      }
      if (supported && Notification.permission === "granted") {
        for (const k of newNeedsKeys(prev, snapshot)) {
          const e = snapshot.needs.top.find((x) => keyOf(x) === k);
          new Notification(`Tower: ${e?.title ?? k}`, {
            tag: k,
            body: `${e?.repo ?? ""} #${e?.issue ?? ""} needs you`,
          });
        }
      }
      prev = needsKeys(snapshot);
    },
  };
}
