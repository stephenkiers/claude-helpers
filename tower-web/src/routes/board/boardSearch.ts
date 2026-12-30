// The Board's filters as they appear in the URL: /board?q=walls&needsMe=true.

export interface BoardSearch {
  q: string;
  /** Lowest priority shown, 0-100; 0 is no minimum. */
  minPriority: number;
  needsMe: boolean;
  /** Only blocked tickets. */
  blocked: boolean;
  /** Only tickets that block another. */
  blocking: boolean;
  epic: string;
}

export const BOARD_DEFAULTS: Readonly<BoardSearch> = {
  q: "",
  minPriority: 0,
  needsMe: false,
  blocked: false,
  blocking: false,
  epic: "",
};

// The router parses `q=12` as a number and `needsMe=true` as a boolean, so each reader takes any of the three.
function text(v: unknown): string {
  if (typeof v === "string") return v;
  if (typeof v === "boolean" || Number.isFinite(v)) return String(v);
  return "";
}

function flag(v: unknown): boolean {
  return ["true", "1"].includes(text(v));
}

function priorityNumber(v: unknown): number {
  const s = text(v).trim();
  const n = /^\d+$/.test(s) ? Number(s) : BOARD_DEFAULTS.minPriority;
  return n <= 100 ? n : BOARD_DEFAULTS.minPriority;
}

/** A flag that is really there: undefined for anything that is neither true nor false. */
export function readFlag(v: unknown): boolean | undefined {
  if (["true", "1"].includes(text(v))) return true;
  return ["false", "0"].includes(text(v)) ? false : undefined;
}

/** A text that is really there; "" counts. */
export function readText(v: unknown): string | undefined {
  return typeof v === "string" || typeof v === "boolean" || Number.isFinite(v)
    ? String(v)
    : undefined;
}

function readPriority(v: unknown): number | undefined {
  const s = text(v).trim();
  return /^\d+$/.test(s) && Number(s) <= 100 ? Number(s) : undefined;
}

/** `values` without the keys that are undefined. */
export function present<T extends object>(
  values: {
    [K in keyof T]: T[K] | undefined;
  },
): Partial<T> {
  return Object.fromEntries(
    Object.entries(values).filter(([, value]) => value !== undefined),
  ) as Partial<T>;
}

/**
 * Only the filters that are in the raw URL params and understood, so `needsMe=false`, `q=` and `minPriority=0`
 * can each override a saved filter.
 */
export function parseBoardOverrides(
  raw: Record<string, unknown>,
): Partial<BoardSearch> {
  return present<BoardSearch>({
    q: readText(raw.q),
    minPriority: readPriority(raw.minPriority),
    needsMe: readFlag(raw.needsMe),
    blocked: readFlag(raw.blocked),
    blocking: readFlag(raw.blocking),
    epic: readText(raw.epic),
  });
}

/**
 * Every key of `next`, undefined where it equals `base`. The router puts back a key that is merely left out, so
 * a value to remove from the address has to be named.
 */
export function overridesOf<T extends object>(
  next: T,
  base: T,
): { [K in keyof T]: T[K] | undefined } {
  const out = { ...next } as { [K in keyof T]: T[K] | undefined };
  for (const key of Object.keys(next) as (keyof T)[]) {
    if (next[key] === base[key]) out[key] = undefined;
  }
  return out;
}

/** The filters in raw URL params. Anything missing or not understood becomes that filter's default. */
export function parseBoardSearch(raw: unknown): BoardSearch {
  const r = (typeof raw === "object" && raw !== null ? raw : {}) as Record<
    string,
    unknown
  >;
  return {
    q: text(r.q),
    minPriority: priorityNumber(r.minPriority),
    needsMe: flag(r.needsMe),
    blocked: flag(r.blocked),
    blocking: flag(r.blocking),
    epic: text(r.epic),
  };
}

/** The params to put in the URL: only the filters that are not at their default. */
export function toBoardParams(search: BoardSearch): Partial<BoardSearch> {
  return Object.fromEntries(
    Object.entries(search).filter(
      ([key, value]) => value !== BOARD_DEFAULTS[key as keyof BoardSearch],
    ),
  );
}

/** Each filter that is set, in words. */
export function activeFilters(search: BoardSearch): string[] {
  const out: string[] = [];
  if (search.q.trim() !== "") out.push(`search "${search.q.trim()}"`);
  if (search.epic !== "") out.push(`epic "${search.epic}"`);
  if (search.minPriority > 0)
    out.push(`minimum priority ${search.minPriority}`);
  if (search.needsMe) out.push("Needs me only");
  if (search.blocking) out.push("Blocking");
  if (search.blocked) out.push("Blocked");
  return out;
}

/** Why a pair of set filters can never match anything. */
export function impossibleFilters(search: BoardSearch): string[] {
  const out: string[] = [];
  if (search.blocked && search.needsMe) {
    out.push(
      "A blocked ticket cannot move until its blocker is done, so it is not listed as needing you.",
    );
  }
  if (search.blocked && search.blocking) {
    out.push("A blocked ticket is never listed as blocking.");
  }
  return out;
}
