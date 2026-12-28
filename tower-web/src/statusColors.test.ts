// @vitest-environment node
// The --st-* marker colours in index.css are readable in light and dark.
import { describe, expect, test } from "vitest";

// Vitest stubs CSS imports, so read the file; the specifier is a variable because tsconfig has no node types.
const fsModule = "node:fs";
const { readFileSync } = (await import(/* @vite-ignore */ fsModule)) as {
  readFileSync: (path: URL, encoding: "utf8") => string;
};
const css = readFileSync(new URL("./index.css", import.meta.url), "utf8");

const darkAt = css.indexOf("@media (prefers-color-scheme: dark)");

function tokens(part: string): Map<string, string> {
  return new Map(
    [...part.matchAll(/--(st-[a-z-]+):\s*([^;]+);/g)].map((m) => [
      m[1] ?? "",
      m[2] ?? "",
    ]),
  );
}

function luminance(hex: string): number {
  if (!/^#[0-9a-f]{6}$/.test(hex)) throw new Error(`not a hex colour: ${hex}`);
  const [r = 0, g = 0, b = 0] = [1, 3, 5].map((i) => {
    const c = parseInt(hex.slice(i, i + 2), 16) / 255;
    return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
  });
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

function contrast(a = "missing", b = "missing"): number {
  const [x, y] = [luminance(a), luminance(b)];
  return (Math.max(x, y) + 0.05) / (Math.min(x, y) + 0.05);
}

const NEEDS = ["problem", "decision", "merge", "information"];

describe.each([
  { theme: "light", part: css.slice(0, darkAt), page: "#ffffff" },
  { theme: "dark", part: css.slice(darkAt), page: "#111111" },
])("$theme", ({ part, page }) => {
  const st = tokens(part);

  test.each([...NEEDS, "blocked"])("%s chip text meets 4.5:1", (kind) => {
    expect(
      contrast(st.get(`st-${kind}-fg`), st.get(`st-${kind}-bg`)),
    ).toBeGreaterThanOrEqual(4.5);
  });

  test.each(NEEDS)("%s bar meets 3:1 against the page", (kind) => {
    expect(contrast(st.get(`st-${kind}-bar`), page)).toBeGreaterThanOrEqual(3);
  });

  test("blocked has no bar", () => {
    expect(st.get("st-blocked-bar")).toBe("transparent");
  });
});
