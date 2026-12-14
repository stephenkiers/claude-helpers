import type { RepoColor } from "./repoColors";

// Fixed colour per reviewer (names as in reviewers/index.yaml), so a face is learned once.
const COLORS: Record<string, RepoColor | "slate"> = {
  "North Star Nick": "blue",
  "Scope Creep Steve": "orange",
  "Uncle Bob": "green",
  "Vera Verifier": "purple",
  Rachel: "red",
  "Sam System": "teal",
  Ariadne: "pink",
  "Contrarian Carl": "yellow",
  "Contract Chris": "pink",
  "Penny Pincher": "slate",
};
const FALLBACK: RepoColor[] = [
  "blue",
  "orange",
  "green",
  "purple",
  "red",
  "teal",
  "pink",
  "yellow",
];

export function colorFor(who: string): RepoColor | "slate" {
  const known = COLORS[who];
  if (known) return known;
  let hash = 0;
  for (const ch of who) hash = (hash * 31 + ch.charCodeAt(0)) % 9973;
  return FALLBACK[hash % FALLBACK.length] ?? "blue";
}

/** "North Star Nick" -> "NSN"; a one-word name keeps two letters ("Rachel" -> "Ra"). */
export function initials(who: string): string {
  const words = who.split(/[\s-]+/).filter(Boolean);
  if (words.length === 1) return (words[0] ?? "").slice(0, 2);
  return words
    .slice(0, 3)
    .map((w) => w.charAt(0).toUpperCase())
    .join("");
}

/** Decorative: the name is always written beside it or in the control's accessible name. */
export function Avatar(props: { who: string }) {
  const color = colorFor(props.who);
  return (
    <span
      aria-hidden="true"
      title={props.who}
      data-color={color}
      className="inline-flex size-8 shrink-0 items-center justify-center rounded-full text-[10px] font-bold"
      style={{
        background: `var(--repo-${color}-bg)`,
        color: `var(--repo-${color}-fg)`,
      }}
    >
      {initials(props.who)}
    </span>
  );
}
