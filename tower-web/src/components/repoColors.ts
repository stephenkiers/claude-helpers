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
