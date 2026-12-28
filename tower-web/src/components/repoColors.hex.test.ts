// @vitest-environment node
// Custom hex repo colours: input parsing, readable text colour and pill style.
import { expect, test } from "vitest";
import {
  colorStyle,
  type HexColor,
  isHexColor,
  parseHexInput,
  readableText,
} from "./repoColors";

test.each([
  ["#1A2B3C", "#1a2b3c"],
  ["1a2b3c", "#1a2b3c"],
  [" #1a2b3c ", "#1a2b3c"],
  ["#abc", "#aabbcc"],
  ["", null],
  ["#", null],
  ["#12345", null],
  ["#1234567", null],
  ["#gggggg", null],
  ["red", null],
])("parseHexInput(%j) is %j", (input, expected) => {
  expect(parseHexInput(input)).toBe(expected);
});

test.each([
  ["#1a2b3c", true],
  ["#1A2B3C", false],
  ["1a2b3c", false],
  ["#abc", false],
  [" #1a2b3c ", false],
  ["#1a2b3c4", false],
  ["#gggggg", false],
  ["red", false],
  [null, false],
  [undefined, false],
  [123456, false],
])("isHexColor(%j) is %j", (input, expected) => {
  expect(isHexColor(input)).toBe(expected);
});

test.each([
  ["#ffffff", "#000000"],
  ["#767676", "#000000"],
  ["#000000", "#ffffff"],
  ["#757575", "#ffffff"],
] as const)("readableText(%s) is %s", (background, expected) => {
  expect(readableText(background)).toBe(expected);
});

function luminance(hex: string): number {
  const [r = 0, g = 0, b = 0] = [1, 3, 5].map((i) => {
    const c = parseInt(hex.slice(i, i + 2), 16) / 255;
    return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
  });
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

function contrast(a: string, b: string): number {
  const [lighter = 0, darker = 0] = [luminance(a), luminance(b)].sort(
    (x, y) => y - x,
  );
  return (lighter + 0.05) / (darker + 0.05);
}

test("readableText picks the higher contrast, at least 4.5, across the RGB grid", () => {
  const steps = Array.from({ length: 16 }, (_, i) =>
    (i * 17).toString(16).padStart(2, "0"),
  );
  const failures: string[] = [];
  for (const r of steps) {
    for (const g of steps) {
      for (const b of steps) {
        const background: HexColor = `#${r}${g}${b}`;
        const chosen = readableText(background);
        const other = chosen === "#000000" ? "#ffffff" : "#000000";
        const ratio = contrast(background, chosen);
        if (
          !["#000000", "#ffffff"].includes(chosen) ||
          ratio < 4.5 ||
          ratio < contrast(background, other)
        ) {
          failures.push(`${background} -> ${chosen}`);
        }
      }
    }
  }
  expect(failures).toEqual([]);
});

function styleOf(background: string, text: string) {
  return {
    backgroundColor: background,
    color: text,
    border: `1px solid ${text}`,
  };
}

const SLATE = styleOf("var(--repo-slate-bg)", "var(--repo-slate-fg)");

test.each([
  ["red", styleOf("var(--repo-red-bg)", "var(--repo-red-fg)")],
  ["teal", styleOf("var(--repo-teal-bg)", "var(--repo-teal-fg)")],
  ["#ffffff", styleOf("#ffffff", "#000000")],
  ["#1a2b3c", styleOf("#1a2b3c", "#ffffff")],
])("colorStyle(%j) styles the colour", (input, expected) => {
  expect(colorStyle(input)).toEqual(expected);
});

test.each([null, undefined, "mauve", "#fff", "red;background:url(x)"])(
  "colorStyle(%j) falls back to slate without echoing the input",
  (input) => {
    const style = colorStyle(input);
    expect(style).toEqual(SLATE);
    if (input) {
      expect(JSON.stringify(style)).not.toContain(input);
    }
  },
);
