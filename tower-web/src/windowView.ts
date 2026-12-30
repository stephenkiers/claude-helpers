// Which repos this browser window shows: the `repos` parameter in the page address, applied to the snapshot.
// The one place that turns the address into a list of repos. Components read `snapshot.view.repos[r].shown`
// (through the hooks in queries.ts) and never parse the address, so a saved filter only has to change what
// resolves to "the list for this window" here.
// queries.ts imports this module, so it must not import queries.ts.
import {
  defaultParseSearch,
  defaultStringifySearch,
  useRouter,
} from "@tanstack/react-router";
import { createContext, useContext } from "react";
import type { Snapshot } from "./types";

/** This window's `repos` value; undefined when the address has none, which means every repo is shown. */
export interface WindowView {
  param: string | undefined;
}

/** null (no provider, as in isolated component tests) leaves the snapshot as the server sent it. */
export const WindowViewContext = createContext<WindowView | null>(null);

/** Comma separates names, and a repo name may itself hold a comma, so names are escaped. */
function escapeName(name: string): string {
  return name.replaceAll("%", "%25").replaceAll(",", "%2C");
}

function unescapeName(name: string): string {
  return name.replaceAll("%2C", ",").replaceAll("%25", "%");
}

/** The repos a raw `repos` search value lists; null means no filter. The router may parse `2048` to a number. */
export function parseReposParam(raw: unknown): string[] | null {
  if (raw === undefined) return null;
  return String(raw)
    .split(",")
    .filter((name) => name !== "")
    .map(unescapeName);
}

/** The `repos` value that shows `list`: undefined when it covers every known repo, "" when it is empty. */
export function formatReposParam(
  list: string[],
  known: string[],
): string | undefined {
  const listed = new Set(list);
  if (known.every((repo) => listed.has(repo))) return undefined;
  return list.map(escapeName).join(",");
}

const applied = new WeakMap<Snapshot, Map<string | undefined, Snapshot>>();
const results = new WeakSet<object>();

/**
 * The snapshot with `view.repos[r].shown` set for every known repo from this window's `repos` value. The stored
 * `shown` (view.json) is not used. Every caller gets the same object for the same snapshot and value.
 */
export function applyWindowView(
  snapshot: Snapshot,
  param: string | undefined,
): Snapshot {
  let byParam = applied.get(snapshot);
  if (!byParam) {
    byParam = new Map();
    applied.set(snapshot, byParam);
  }
  const have = byParam.get(param);
  if (have) return have;
  const list = parseReposParam(param);
  const listed = list && new Set(list);
  const repos = { ...snapshot.view.repos };
  for (const repo of snapshot.repos) {
    repos[repo] = { ...repos[repo], shown: listed?.has(repo) ?? true };
  }
  const out = { ...snapshot, view: { ...snapshot.view, repos } };
  byParam.set(param, out);
  results.add(out);
  return out;
}

/** Whether `value` came from applyWindowView, so every observer must get that object and not a copy. */
export function isWindowed(value: unknown): boolean {
  return typeof value === "object" && value !== null && results.has(value);
}

/** A path inside Tower. `//host` is another site. */
export function isInApp(href: string): boolean {
  return href.startsWith("/") && !href.startsWith("//");
}

/**
 * An in-app href with this window's `repos`, for plain anchors and `history.push`, which the router's search
 * middleware does not see. An old `repos` in the href (a saved Board address) is replaced or removed.
 */
export function withRepos(href: string, context: WindowView | null): string {
  if (context === null || !isInApp(href)) return href;
  const [, path = "", query = "", hash = ""] =
    /^([^?#]*)(\?[^#]*)?(#.*)?$/s.exec(href) ?? [];
  const search: Record<string, unknown> = defaultParseSearch(query);
  if (context.param === undefined && search.repos === undefined) return href;
  if (context.param === undefined) delete search.repos;
  else search.repos = context.param;
  return path + defaultStringifySearch(search) + hash;
}

/**
 * The controls that change which repos this window shows. Each one is a new history entry, so Back undoes it;
 * a control that would change nothing does nothing.
 */
export function useWindowView(snapshot: Snapshot | undefined) {
  // Typed as always set, but undefined or null outside a RouterProvider (many component tests).
  const router = useRouter({ warn: false }) as
    | ReturnType<typeof useRouter>
    | null
    | undefined;
  const known = snapshot?.repos ?? [];
  const isShown = (repo: string) => snapshot?.view.repos[repo]?.shown !== false;

  function show(want: (repo: string) => boolean) {
    if (known.every((repo) => want(repo) === isShown(repo))) return;
    const repos = formatReposParam(known.filter(want), known);
    void router?.navigate({
      to: ".",
      // Set even when undefined: a missing key is put back by the root route's retainSearchParams.
      search: (prev: Record<string, unknown>) => ({ ...prev, repos }),
      hash: true,
      resetScroll: false,
      hashScrollIntoView: false,
    });
  }

  return {
    setShown: (repo: string, shown: boolean) =>
      show((r) => (r === repo ? shown : isShown(r))),
    only: (repo: string) => show((r) => r === repo),
    showAll: () => show(() => true),
  };
}

/** For anchors: this window's view, or null outside the app. */
export function useWindowViewContext(): WindowView | null {
  return useContext(WindowViewContext);
}
