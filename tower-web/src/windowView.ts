// What this browser window shows: the saved filter its address names, with the address's own changes on top.
// The one place that turns the address into repos, Board filters and Needs you filters. Components read
// `snapshot.view.repos[r].shown` (through the hooks in queries.ts) and never parse the address.
// queries.ts imports this module, so it must not import queries.ts.
import {
  defaultParseSearch,
  defaultStringifySearch,
  useRouter,
} from "@tanstack/react-router";
import { createContext, useContext } from "react";
import {
  BOARD_DEFAULTS,
  type BoardSearch,
  parseBoardOverrides,
  present,
  readFlag,
  readText,
} from "./routes/board/boardSearch";
import type { NeedsSearch, SavedFilter, Snapshot } from "./types";

export const DEFAULT_ID = "default";

/** Default as it is when nothing was ever saved, and while the saved filters cannot be loaded. */
export const PLAIN_DEFAULT: SavedFilter = {
  id: DEFAULT_ID,
  name: "Default",
  repos: null,
  board: BOARD_DEFAULTS,
  needs: { q: "", byEpic: false },
};

/** What the address says about this window; a key that is missing or not understood is left out. */
export type WindowAddress = Partial<BoardSearch> & {
  /** The chosen filter's id. */
  view?: string;
  repos?: string;
  /** The Needs you page's search. */
  nq?: string;
  byEpic?: boolean;
};

// A record and not a list, so a key added to WindowAddress and forgotten here does not compile.
const IS_ADDRESS_KEY: Record<keyof WindowAddress, true> = {
  view: true,
  repos: true,
  q: true,
  minPriority: true,
  needsMe: true,
  blocked: true,
  blocking: true,
  epic: true,
  nq: true,
  byEpic: true,
};

/** Every key every page's address keeps. */
export const ADDRESS_KEYS = Object.keys(
  IS_ADDRESS_KEY,
) as (keyof WindowAddress)[];

/** The router JSON-parses search values, so a repo named 2048 arrives as a number. */
export function parseWindowAddress(
  raw: Record<string, unknown>,
): WindowAddress {
  return {
    ...present<WindowAddress>({
      view: readText(raw.view),
      repos: readText(raw.repos),
      nq: readText(raw.nq),
      byEpic: readFlag(raw.byEpic),
    }),
    ...parseBoardOverrides(raw),
  };
}

/** The search that chooses a filter with nothing changed on top of it. */
export function filterAddress(
  id: string,
): Record<keyof WindowAddress, string | undefined> {
  const cleared = Object.fromEntries(
    ADDRESS_KEYS.map((key) => [key, undefined]),
  ) as Record<keyof WindowAddress, undefined>;
  return { ...cleared, view: id === DEFAULT_ID ? undefined : id };
}

/** What this window shows: the chosen filter with the address's changes on top. */
export interface WindowView {
  address: WindowAddress;
  filter: SavedFilter;
  /** The address names a filter that is not among the loaded ones; `filter` is then Default. */
  isUnknown: boolean;
  /** The `repos` value in effect; undefined shows every repo. */
  param: string | undefined;
  board: BoardSearch;
  needs: NeedsSearch;
  /** A Board or Needs you value is not the filter's. Repos need the known ones: see useWindowView. */
  valuesDiffer: boolean;
  /** Changes whenever a filter is picked, the current one included. */
  resetKey: string;
}

export function resolveWindowView(
  filters: readonly SavedFilter[],
  address: WindowAddress,
  picks = 0,
): WindowView {
  const id = address.view ?? DEFAULT_ID;
  const chosen = filters.find((f) => f.id === id);
  const filter =
    chosen ?? filters.find((f) => f.id === DEFAULT_ID) ?? PLAIN_DEFAULT;
  const board = { ...filter.board, ...parseBoardOverrides(address) };
  const needs = {
    q: address.nq ?? filter.needs.q,
    byEpic: address.byEpic ?? filter.needs.byEpic,
  };
  const saved = filter.repos?.map(escapeName).join(",");
  const param = address.repos ?? saved;
  return {
    address,
    filter,
    isUnknown: chosen === undefined && id !== DEFAULT_ID,
    param: param === ALL_REPOS ? undefined : param,
    board,
    needs,
    valuesDiffer:
      needs.q !== filter.needs.q ||
      needs.byEpic !== filter.needs.byEpic ||
      (Object.keys(BOARD_DEFAULTS) as (keyof BoardSearch)[]).some(
        (key) => board[key] !== filter.board[key],
      ),
    resetKey: `${filter.id} ${picks}`,
  };
}

/** null (no provider, as in isolated component tests) leaves the snapshot as the server sent it. */
export const WindowViewContext = createContext<WindowView | null>(null);

/** The `repos` value for every repo, later ones included, when the chosen filter lists fewer. */
const ALL_REPOS = "*";

/** Comma separates names and `*` alone means all, and a repo name may hold either, so names are escaped. */
function escapeName(name: string): string {
  return name
    .replaceAll("%", "%25")
    .replaceAll(",", "%2C")
    .replaceAll("*", "%2A");
}

function unescapeName(name: string): string {
  return name
    .replaceAll("%2C", ",")
    .replaceAll("%2A", "*")
    .replaceAll("%25", "%");
}

/** The repos a raw `repos` search value lists; null means every repo. The router may parse `2048` to a number. */
export function parseReposParam(raw: unknown): string[] | null {
  if (raw === undefined || raw === ALL_REPOS) return null;
  return String(raw)
    .split(",")
    .filter((name) => name !== "")
    .map(unescapeName);
}

/** The `repos` value that shows `list` on top of a filter's `saved` repos: undefined when that is the same set. */
export function formatReposParam(
  list: string[],
  known: string[],
  saved: string[] | null,
): string | undefined {
  const listed = new Set(list);
  if (known.every((repo) => listed.has(repo) === covers(saved, repo)))
    return undefined;
  if (known.every((repo) => listed.has(repo))) return ALL_REPOS;
  return list.map(escapeName).join(",");
}

/** Whether a filter's repos include `repo`. */
export function covers(saved: string[] | null, repo: string): boolean {
  return saved === null || saved.includes(repo);
}

/** The repos to save, from what this window shows. A repo Tower does not know now stays in the filter. */
export function reposToSave(
  snapshot: Snapshot,
  keepUnknownOf: SavedFilter | null,
): string[] | null {
  const known = snapshot.repos;
  const shown = known.filter((r) => snapshot.view.repos[r]?.shown !== false);
  if (shown.length === known.length) return null;
  const unknown = (keepUnknownOf?.repos ?? []).filter(
    (r) => !known.includes(r),
  );
  return [...shown, ...unknown];
}

/** The known repos that a filter covers with `before` and no longer covers with `after`. */
export function reposLeftOut(
  known: string[],
  before: string[] | null,
  after: string[] | null,
): string[] {
  return known.filter((r) => covers(before, r) && !covers(after, r));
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
 * An in-app href with this window's filter and changes, for plain anchors and `history.push`, which the router's
 * search middleware does not see. Old ones in the href (a saved Board address) are replaced or removed.
 */
export function withRepos(href: string, context: WindowView | null): string {
  if (context === null || !isInApp(href)) return href;
  const [, path = "", query = "", hash = ""] =
    /^([^?#]*)(\?[^#]*)?(#.*)?$/s.exec(href) ?? [];
  const search: Record<string, unknown> = defaultParseSearch(query);
  if (
    ADDRESS_KEYS.every(
      (key) => context.address[key] === undefined && search[key] === undefined,
    )
  )
    return href;
  for (const key of ADDRESS_KEYS) {
    const value = context.address[key];
    if (value === undefined) delete search[key];
    else search[key] = value;
  }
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
  const context = useWindowViewContext();
  const saved = context?.filter.repos ?? null;
  const known = snapshot?.repos ?? [];
  const isShown = (repo: string) => snapshot?.view.repos[repo]?.shown !== false;

  function show(want: (repo: string) => boolean) {
    if (known.every((repo) => want(repo) === isShown(repo))) return;
    const repos = formatReposParam(known.filter(want), known, saved);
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
    /** Whether this window shows anything else than its filter does. */
    differs:
      context !== null &&
      (context.valuesDiffer ||
        known.some((repo) => isShown(repo) !== covers(saved, repo))),
    setShown: (repo: string, shown: boolean) =>
      show((r) => (r === repo ? shown : isShown(r))),
    only: (repo: string) => show((r) => r === repo),
    showAll: () => show(() => true),
  };
}

/** This window's view, or null outside the app. */
export function useWindowViewContext(): WindowView | null {
  return useContext(WindowViewContext);
}
