// Tests for repoColors.ts: palette validation (tests 16-17 from plan)
//
// REPO_COLORS: 8 color names as const
// PALETTE: light and dark bg/fg hex pairs with WCAG contrast ratio >= 4.5
import { expect, test } from "vitest";
import { PALETTE, REPO_COLORS } from "./repoColors";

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
      c <= 0.03928 ? c / 12.92 : Math.pow((c + 0.055) / 1.055, 2.4);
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

test("light mode contrast ratios are >= 4.5", () => {
  REPO_COLORS.forEach((color) => {
    const colorPalette = PALETTE[color as keyof typeof PALETTE];
    const ratio = getContrastRatio(
      colorPalette.light.bg,
      colorPalette.light.fg,
    );
    expect(ratio).toBeGreaterThanOrEqual(4.5);
  });
});

test("dark mode contrast ratios are >= 4.5", () => {
  REPO_COLORS.forEach((color) => {
    const colorPalette = PALETTE[color as keyof typeof PALETTE];
    const ratio = getContrastRatio(
      colorPalette.dark.bg,
      colorPalette.dark.fg,
    );
    expect(ratio).toBeGreaterThanOrEqual(4.5);
  });
});
