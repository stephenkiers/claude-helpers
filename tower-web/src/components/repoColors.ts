export const REPO_COLORS = [
  "red",
  "orange",
  "yellow",
  "green",
  "teal",
  "blue",
  "purple",
  "pink",
] as const;
export type RepoColor = (typeof REPO_COLORS)[number];

export function isRepoColor(x: unknown): x is RepoColor {
  return (
    typeof x === "string" && (REPO_COLORS as readonly string[]).includes(x)
  );
}

/**
 * The hex pairs behind index.css's `--repo-<c>-bg/fg` variables, which is what RepoPill renders.
 * Nothing reads PALETTE at runtime; repoColors.test.ts pins index.css to it and checks its contrast.
 */
export const PALETTE: Record<
  RepoColor | "slate",
  { light: { bg: string; fg: string }; dark: { bg: string; fg: string } }
> = {
  red: {
    light: { bg: "#fee2e2", fg: "#991b1b" },
    dark: { bg: "#7f1d1d", fg: "#fee2e2" },
  },
  orange: {
    light: { bg: "#ffedd5", fg: "#9a3412" },
    dark: { bg: "#7c2d12", fg: "#ffedd5" },
  },
  yellow: {
    light: { bg: "#fef9c3", fg: "#854d0e" },
    dark: { bg: "#713f12", fg: "#fef9c3" },
  },
  green: {
    light: { bg: "#dcfce7", fg: "#166534" },
    dark: { bg: "#14532d", fg: "#dcfce7" },
  },
  teal: {
    light: { bg: "#ccfbf1", fg: "#115e59" },
    dark: { bg: "#134e4a", fg: "#ccfbf1" },
  },
  blue: {
    light: { bg: "#dbeafe", fg: "#1e40af" },
    dark: { bg: "#1e3a8a", fg: "#dbeafe" },
  },
  purple: {
    light: { bg: "#f3e8ff", fg: "#6b21a8" },
    dark: { bg: "#581c87", fg: "#f3e8ff" },
  },
  pink: {
    light: { bg: "#fce7f3", fg: "#9d174d" },
    dark: { bg: "#831843", fg: "#fce7f3" },
  },
  slate: {
    light: { bg: "#f1f5f9", fg: "#334155" },
    dark: { bg: "#1e293b", fg: "#e2e8f0" },
  },
};

/** A custom colour: lowercase `#rrggbb`, as the server stores it. */
export type HexColor = `#${string}`;

/** A colour as stored or posted: a preset name or a custom hex colour. */
export type StoredColor = RepoColor | HexColor;

/** True only for canonical lowercase `#rrggbb`. */
export function isHexColor(x: unknown): x is HexColor {
  return typeof x === "string" && /^#[0-9a-f]{6}$/.test(x);
}

/**
 * Parses typed input: trims, makes a leading `#` optional, accepts 6 hex digits (any case) or 3 digits
 * each doubled, and returns lowercase `#rrggbb`. Anything else is null.
 */
export function parseHexInput(text: string): HexColor | null {
  const t = text.trim().replace(/^#/, "");
  if (/^[0-9a-fA-F]{6}$/.test(t)) return `#${t.toLowerCase()}`;
  if (/^[0-9a-fA-F]{3}$/.test(t)) {
    const d = t.toLowerCase();
    return `#${d[0]}${d[0]}${d[1]}${d[1]}${d[2]}${d[2]}`;
  }
  return null;
}

function channelLinear(c: number): number {
  const s = c / 255;
  return s <= 0.03928 ? s / 12.92 : Math.pow((s + 0.055) / 1.055, 2.4);
}

function relativeLuminance(hex: HexColor): number {
  const r = channelLinear(parseInt(hex.slice(1, 3), 16));
  const g = channelLinear(parseInt(hex.slice(3, 5), 16));
  const b = channelLinear(parseInt(hex.slice(5, 7), 16));
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

/**
 * The text colour, pure black or pure white, with the higher WCAG contrast against `hex`. Black on a tie.
 */
export function readableText(hex: HexColor): "#000000" | "#ffffff" {
  const l = relativeLuminance(hex);
  const contrastBlack = (l + 0.05) / 0.05;
  const contrastWhite = 1.05 / (l + 0.05);
  return contrastWhite > contrastBlack ? "#ffffff" : "#000000";
}

/**
 * Inline style for a repo pill. Presets use the CSS variables; a valid hex uses itself with readableText;
 * anything else falls back to the slate variables. Only validated values reach the style string.
 */
export function colorStyle(color: string | null | undefined): {
  backgroundColor: string;
  color: string;
  border: string;
} {
  if (isRepoColor(color)) {
    return {
      backgroundColor: `var(--repo-${color}-bg)`,
      color: `var(--repo-${color}-fg)`,
      border: `1px solid var(--repo-${color}-fg)`,
    };
  }
  if (isHexColor(color)) {
    const text = readableText(color);
    return {
      backgroundColor: color,
      color: text,
      border: `1px solid ${text}`,
    };
  }
  return {
    backgroundColor: "var(--repo-slate-bg)",
    color: "var(--repo-slate-fg)",
    border: "1px solid var(--repo-slate-fg)",
  };
}
