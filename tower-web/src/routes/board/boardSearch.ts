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
