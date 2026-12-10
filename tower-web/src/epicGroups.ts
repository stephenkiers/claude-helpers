/** The heading Needs you shows over entries that no epic ticket requires. */
export const NO_EPIC = "No epic";

/**
 * Group items under their epic label (the server's `epic` string, "#N title, ..."), keeping each item's order.
 * Groups appear in the order their first item does; the "No epic" group always comes last.
 */
export function groupByEpic<T>(
  items: readonly T[],
  epicOf: (item: T) => string | null | undefined,
): { label: string; items: T[] }[] {
  const groups = new Map<string, T[]>();
  const none: T[] = [];
  for (const item of items) {
    const label = (epicOf(item) ?? "").trim();
    if (label === "") {
      none.push(item);
      continue;
    }
    const list = groups.get(label);
    if (list) list.push(item);
    else groups.set(label, [item]);
  }
  const out = [...groups].map(([label, list]) => ({ label, items: list }));
  if (none.length > 0) out.push({ label: NO_EPIC, items: none });
  return out;
}
