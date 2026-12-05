// @vitest-environment node
// Tests for repoColors.ts: palette validation (tests 16-17 from plan)
//
// REPO_COLORS: 8 color names as const. Parity with scripts/tower/colors.py VIEW_COLORS (same names, same
// order) is checked on the Python side, in tests/test_tower_colors.py.
// PALETTE: light and dark bg/fg hex pairs with WCAG contrast ratio >= 4.5
import { expect, test } from "vitest";
import { PALETTE, REPO_COLORS } from "./repoColors";

// index.css as written on disk. Vitest stubs CSS imports (even `?raw`) to "", so read the file with
// node:fs; the specifier is a variable because tsconfig carries no node types.
const fsModule = "node:fs";
const { readFileSync } = (await import(/* @vite-ignore */ fsModule)) as {
  readFileSync: (path: URL, encoding: "utf8") => string;
};
const INDEX_CSS = readFileSync(
  new URL("../index.css", import.meta.url),
  "utf8",
);

// Test 16: Palette has 8 colors including yellow
test("REPO_COLORS has 8 names", () => {
  expect(REPO_COLORS).toHaveLength(8);
});

test("REPO_COLORS includes yellow", () => {
  expect(REPO_COLORS).toContain("yellow");
});

test("REPO_COLORS are all strings", () => {
  REPO_COLORS.forEach((color) => {
    expect(typeof color).toBe("string");
  });
});

test("REPO_COLORS are unique", () => {
  const unique = new Set(REPO_COLORS);
  expect(unique.size).toBe(REPO_COLORS.length);
});

// Test 17: Contrast ratio >= 4.5 for all colors
// WCAG AA standard requires 4.5:1 for normal text
function getContrastRatio(rgb1: string, rgb2: string): number {
  const getLuminance = (rgb: string): number => {
    // Parse hex color like #rrggbb
    const r = parseInt(rgb.slice(1, 3), 16) / 255;
    const g = parseInt(rgb.slice(3, 5), 16) / 255;
    const b = parseInt(rgb.slice(5, 7), 16) / 255;

    const toLinear = (c: number) =>
      c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
    const lum =
      0.2126 * toLinear(r) + 0.7152 * toLinear(g) + 0.0722 * toLinear(b);
    return lum;
  };

  const lum1 = getLuminance(rgb1);
  const lum2 = getLuminance(rgb2);
  const lighter = Math.max(lum1, lum2);
  const darker = Math.min(lum1, lum2);
  return (lighter + 0.05) / (darker + 0.05);
}

test("every color in PALETTE has light and dark bg/fg pairs", () => {
  REPO_COLORS.forEach((color) => {
    expect(PALETTE).toHaveProperty(color);
    expect(PALETTE[color as keyof typeof PALETTE]).toHaveProperty("light");
    expect(PALETTE[color as keyof typeof PALETTE]).toHaveProperty("dark");
    const colorPalette = PALETTE[color as keyof typeof PALETTE];
    expect(colorPalette.light).toHaveProperty("bg");
    expect(colorPalette.light).toHaveProperty("fg");
    expect(colorPalette.dark).toHaveProperty("bg");
    expect(colorPalette.dark).toHaveProperty("fg");
  });
});

// The pill renders through `var(--repo-<c>-bg/fg)` from index.css, so the contrast checks run on
// PALETTE only because this test pins index.css to it. `slate` is the fallback every uncoloured repo shows.
const RENDERED_COLORS = [...REPO_COLORS, "slate"] as const;

test("light mode contrast ratios are >= 4.5", () => {
  RENDERED_COLORS.forEach((color) => {
    const colorPalette = PALETTE[color];
    const ratio = getContrastRatio(
      colorPalette.light.bg,
      colorPalette.light.fg,
    );
    expect(ratio).toBeGreaterThanOrEqual(4.5);
  });
});

test("dark mode contrast ratios are >= 4.5", () => {
  RENDERED_COLORS.forEach((color) => {
    const colorPalette = PALETTE[color];
    const ratio = getContrastRatio(colorPalette.dark.bg, colorPalette.dark.fg);
    expect(ratio).toBeGreaterThanOrEqual(4.5);
  });
});

function repoVars(css: string): Record<string, string> {
  const vars: Record<string, string> = {};
  for (const m of css.matchAll(
    /--repo-([a-z]+)-(bg|fg):\s*(#[0-9a-fA-F]{6})\s*;/g,
  )) {
    vars[`${m[1]}-${m[2]}`] = (m[3] ?? "").toLowerCase();
  }
  return vars;
}

test("index.css repo colour variables equal PALETTE in light and dark mode", () => {
  const [lightCss, darkCss] = INDEX_CSS.split(
    "@media (prefers-color-scheme: dark)",
  );
  expect(darkCss).toBeDefined();
  const light = repoVars(lightCss ?? "");
  const dark = repoVars(darkCss ?? "");
  RENDERED_COLORS.forEach((color) => {
    expect(light[`${color}-bg`]).toBe(PALETTE[color].light.bg);
    expect(light[`${color}-fg`]).toBe(PALETTE[color].light.fg);
    expect(dark[`${color}-bg`]).toBe(PALETTE[color].dark.bg);
    expect(dark[`${color}-fg`]).toBe(PALETTE[color].dark.fg);
  });
});
