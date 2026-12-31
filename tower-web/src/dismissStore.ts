import { hashKey, type QueryCache, type QueryKey } from "@tanstack/react-query";
import { useSyncExternalStore } from "react";
import {
  embeddedErrors,
  embeddedSource,
  unknownSources,
} from "./embeddedErrors";

/**
 * Errors the person has dismissed, as source id -> messages. In memory only: a reload shows them again.
 *
 * A dismissal ends only when the server shows that the error went away. A message that is briefly missing proves
 * nothing, because a query that never loaded drops its error while it tries again.
 */
let dismissed: ReadonlyMap<string, ReadonlySet<string>> = new Map();
const listeners = new Set<() => void>();

function replace(next: ReadonlyMap<string, ReadonlySet<string>>): void {
  dismissed = next;
  for (const listener of listeners) listener();
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

export function isDismissed(id: string, message: string): boolean {
  return dismissed.get(id)?.has(message) === true;
}

export function dismissError(id: string, message: string): void {
  if (isDismissed(id, message)) return;
  const messages = new Set(dismissed.get(id)).add(message);
  replace(new Map(dismissed).set(id, messages));
}

/** Forget every dismissal; tests call it between cases. */
export function resetDismissed(): void {
  replace(new Map());
}

/** Whether this error is dismissed. A null id or message is never dismissed. */
export function useDismissed(
  id: string | null,
  message: string | null | undefined,
): boolean {
  return useSyncExternalStore(
    subscribe,
    () => id !== null && message != null && isDismissed(id, message),
  );
}

/** The source id of a query's own error. */
export function queryErrorId(queryKey: QueryKey): string {
  return `query:${hashKey(queryKey)}`;
}

/**
 * A query answered: its own error is over, and so is any error it used to carry and no longer does. Errors of a
 * repo that the snapshot could not read are left alone.
 */
export function clearAfterSuccess(queryKey: QueryKey, data: unknown): void {
  if (dismissed.size === 0) return;
  const source = embeddedSource(queryKey);
  const live = new Set(
    embeddedErrors(queryKey, data).map((e) =>
      JSON.stringify([e.id, e.message]),
    ),
  );
  const unknown = unknownSources(queryKey, data);
  const own = queryErrorId(queryKey);
  const next = new Map<string, ReadonlySet<string>>();
  let changed = false;
  for (const [id, messages] of dismissed) {
    const kept = [...messages].filter(
      (message) =>
        id !== own &&
        (!id.startsWith(source) ||
          unknown.some((start) => id.startsWith(start)) ||
          live.has(JSON.stringify([id, message]))),
    );
    if (kept.length !== messages.size) changed = true;
    if (kept.length > 0) next.set(id, new Set(kept));
  }
  if (changed) replace(next);
}

/** End dismissals as queries succeed, on any page. Returns the unsubscribe function. */
export function watchQuerySuccess(cache: QueryCache): () => void {
  return cache.subscribe((event) => {
    if (event.type === "updated" && event.action.type === "success")
      clearAfterSuccess(event.query.queryKey, event.query.state.data);
  });
}
