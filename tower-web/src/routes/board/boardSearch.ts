// The Board's filters as they appear in the URL: /board?q=walls&needsMe=true.
import { BANDS } from "../../priority";

export interface BoardSearch {
  q: string;
  /** Lowest priority shown, 0-100. Read and kept in the URL; no filter uses it yet. */
  minPriority: number;
  needsMe: boolean;
  /** Read and kept in the URL; no filter uses it yet. */
  blocked: boolean;
  /** Read and kept in the URL; no filter uses it yet. */
  blocking: boolean;
  epic: string;
  /** A band label from BANDS, or "" for all. */
  priority: string;
  order: string;
}

export const ORDERS = ["priority", "arrival"] as const;

export const BOARD_DEFAULTS: Readonly<BoardSearch> = {
  q: "",
  minPriority: 0,
  needsMe: false,
  blocked: false,
  blocking: false,
  epic: "",
  priority: "",
  order: "priority",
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

function oneOf(v: unknown, allowed: readonly string[], other: string): string {
  const s = text(v);
  return allowed.includes(s) ? s : other;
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
    priority: oneOf(r.priority, BANDS, BOARD_DEFAULTS.priority),
    order: oneOf(r.order, ORDERS, BOARD_DEFAULTS.order),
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
