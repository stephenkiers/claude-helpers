/**
 * Pure search functionality for Tower. No React imports or hooks.
 * Parsing rules: trim, lowercase, split on whitespace.
 * - `#` followed by digits or all digits → number token (bare `#` dropped)
 * - `requires:N` / `required-by:N` (`#N` too) → link token, exact number
 * - `key:value` where key is in PREFIX_KEYS and value is non-empty → field token
 * - Everything else → text token
 * Matching rules:
 * - Number token matches if String(issue) starts with the digits
 * - Field token matches if the field is non-null/non-undefined and contains the value (normalized)
 * - Text token matches if any present plain-text field contains it
 * - Normalisation: lowercase + replace `_` with space
 * - Every token must match (AND)
 */

export interface SearchFields {
  issue: number;
  title: string;
  stage: string;
  repo: string;
  status?: string | null;
  epic?: string | null;
  kind?: string | null;
  reason?: string | null;
  requires?: number[];
  required_by?: number[];
  /** A not_fit stop: its status reads "not for flow3", not "stopped". */
  not_fit?: boolean;
}

/** The status text a card or search sees: a not_fit ticket is "not for flow3", not "stopped". */
export function statusText(fields: SearchFields): string | null | undefined {
  return fields.not_fit ? "not for flow3" : fields.status;
}

const LINK_KEYS = {
  requires: "requires",
  "required-by": "required_by",
} as const;
type LinkKey = (typeof LINK_KEYS)[keyof typeof LINK_KEYS];

export const PREFIX_KEYS = ["status", "stage", "repo", "epic", "kind"] as const;
export type PrefixKey = (typeof PREFIX_KEYS)[number];

// Compile-time check that PrefixKey extends keyof SearchFields
type PrefixKeyCheck = PrefixKey extends keyof SearchFields ? true : never;
// eslint-disable-next-line @typescript-eslint/no-unused-vars
const _check: PrefixKeyCheck = true;

export type Token =
  | { t: "number"; prefix: string }
  | { t: "field"; key: PrefixKey; value: string }
  | { t: "link"; key: LinkKey; issue: number }
  | { t: "text"; value: string };

function normalize(s: string): string {
  return s.toLowerCase().replace(/_/g, " ");
}

export function parseQuery(q: string): readonly Token[] {
  const tokens: Token[] = [];
  const trimmed = q.trim().toLowerCase();
  if (trimmed === "") return tokens;

  const parts = trimmed.split(/\s+/);
  for (const part of parts) {
    if (part === "") continue;

    // Check for `#` followed by digits, or all digits
    if (part.startsWith("#")) {
      const digits = part.slice(1);
      if (/^\d+$/.test(digits)) {
        tokens.push({ t: "number", prefix: digits });
      } else if (digits === "") {
      } else {
        // `#12abc` or similar: treat as text
        tokens.push({ t: "text", value: part });
      }
    } else if (/^\d+$/.test(part)) {
      // All digits
      tokens.push({ t: "number", prefix: part });
    } else if (part.includes(":")) {
      // Check for `key:value` format
      const colonIdx = part.indexOf(":");
      const key = part.slice(0, colonIdx);
      const value = part.slice(colonIdx + 1);

      if (key === "requires" || key === "required-by") {
        if (value === "") continue;
        const m = /^#?(\d+)$/.exec(value);
        tokens.push(
          m
            ? { t: "link", key: LINK_KEYS[key], issue: Number(m[1]) }
            : { t: "text", value: part },
        );
      } else if ((PREFIX_KEYS as readonly string[]).includes(key)) {
        if (value === "") {
          // Known key with empty value: drop (Q3)
          continue;
        }
        tokens.push({ t: "field", key: key as PrefixKey, value });
      } else {
        // Unknown key (e.g., `title:foo`, `http://x`): treat as text
        tokens.push({ t: "text", value: part });
      }
    } else {
      // Plain text token
      tokens.push({ t: "text", value: part });
    }
  }

  return tokens;
}

export function matchesTokens(
  fields: SearchFields,
  tokens: readonly Token[],
): boolean {
  if (tokens.length === 0) return true;

  for (const token of tokens) {
    switch (token.t) {
      case "number": {
        const issueStr = String(fields.issue);
        if (!issueStr.startsWith(token.prefix)) return false;
        break;
      }
      case "field": {
        const fieldValue =
          token.key === "status" ? statusText(fields) : fields[token.key];
        if (fieldValue === null || fieldValue === undefined) return false;
        const normalized = normalize(String(fieldValue));
        const normalizedToken = normalize(token.value);
        if (!normalized.includes(normalizedToken)) return false;
        break;
      }
      case "link": {
        if (!fields[token.key]?.includes(token.issue)) return false;
        break;
      }
      case "text": {
        // Match against any present plain-text field: title, stage, status, repo, epic, kind, reason.
        // Priority is a number and is not searched (#1129); the Board filters it by band.
        const textFields = [
          fields.title,
          fields.stage,
          statusText(fields),
          fields.repo,
          fields.epic,
          fields.kind,
          fields.reason,
        ];

        const normalizedToken = normalize(token.value);
        const matched = textFields.some((f) => {
          if (f === null || f === undefined) return false;
          return normalize(String(f)).includes(normalizedToken);
        });

        if (!matched) return false;
        break;
      }
      default: {
        const _exhaustive: never = token;
        return _exhaustive;
      }
    }
  }

  return true;
}

export function matchesQuery(fields: SearchFields, q: string): boolean {
  const tokens = parseQuery(q);
  return matchesTokens(fields, tokens);
}
